# Architecture

This folder explains how the running system is put together. The core design
separates the deterministic image path from the web interface and disk writing:
one process owns the camera and makes the verdict, while another process reads a
shared-memory contract and serves the browser.

For commands and host preparation, see [guides/usage.md](../guides/usage.md).
For the sequence of measurements that led to this design, see
[flows/development.md](../flows/development.md).

## Components

```mermaid
flowchart LR
    CAM["Basler acA1920-40gc<br/>GigE Vision, 1920x1200 BayerRG8"] --> RT["rt-core process<br/>C++17 real-time path"]
    CFG["configs/default.yaml"] --> RT
    CFG --> HMI["HMI process<br/>FastAPI and uvicorn"]
    RT -->|"FrameResult v1 and health"| SHM["shared memory<br/>/dev/shm/pallet_tilt_result"]
    RT -->|"preview JPEG"| PREV["shared memory<br/>/dev/shm/pallet_tilt_preview"]
    HMI -->|"settings request"| SETSHM["shared memory<br/>/dev/shm/pallet_tilt_settings"]
    SETSHM -->|"ack and snapshot"| HMI
    RT -->|"settings ack and snapshot"| SETSHM
    SETSHM --> RT
    HMI -->|"profile read and pointer"| PROF["data/camera/<br/>profiles, active.json, audit"]
    RT -->|"profile on open and reconnect"| PROF
    RT -->|"async log and snapshots"| DATA["bind-mounted data/<br/>JSONL and PNG"]
    SHM --> HMI
    PREV --> HMI
    HMI --> BROWSER["browser<br/>Dashboard, Logs, Settings, About"]
    START["docker/start.sh supervisor"] -. "spawns on CPU 0-1" .-> HMI
    START -. "spawns and restarts" .-> RT
```

`rt-core` is the preferred runtime path. `docker/start.sh` launches
`/app/bin/rt-core` when it is executable and falls back to the Python reference
process `python -m pallet_tilt.rt_app` when it is absent. Both implementations
share the same configuration format, geometry rules, verdict names, and
`FrameResult v1` layout. The Python reference is kept for tests and for hosts
without the compiled binary; the production image ships `rt-core`.

## Process and thread model

`docker/start.sh` is a supervisor inside the container. It starts the HMI
first, pinned with `taskset -c ${HMI_CPU}` (default `0-1`) and `nice -n 10`, then
starts the RT process pinned with `taskset -c ${RT_CPU_CAPTURE},${RT_CPU_GEOMETRY}`
(default `2,3`). It polls both processes, restarts the RT process after
`RT_RESTART_DELAY` (default 2 s) if it exits, and lets the container exit if the
HMI exits.

The C++ `rt-core` process contains the following threads and components:

| Component | Location | Role | Scheduling and affinity |
|---|---|---|---|
| Capture thread | `native/src/rt_core.cpp` `capture_loop` | Opens the camera, applies runtime locks, grabs frames with `OneByOne`, copies each frame into a preallocated 1920x1200 slot, pushes a `FrameView` to the ring, and handles camera reconnect | `RT_CPU_CAPTURE` (default CPU 2), `SCHED_FIFO` 90 |
| Bounded SPSC ring | `native/include/ring.hpp` in `rt_core.cpp` | Hands frame views from capture to geometry. The configured limit is `rt.ring_depth` (default 2, allowed 1..8); a frame that cannot enter is counted as `ring_dropped` | Shared between capture and geometry threads |
| Geometry thread | `native/src/rt_core.cpp` `geometry_loop` | Pops a frame, crops the configured ROI, converts Bayer to gray, runs `detect_tilt` and `detect_object`, computes offset, evaluates the verdict, checks the deadline, writes `FrameResult v1`, and queues a writer job | `RT_CPU_GEOMETRY` (default CPU 3), `SCHED_FIFO` 80 |
| Watchdog thread | `native/src/watchdog.cpp` and `watchdog_loop` | Checks stale camera frames (default 2000 ms), publishes health fields, and touches the preview heartbeat every 100 ms | CPU 0, `SCHED_OTHER` |
| Optional fault-control thread | `native/src/rt_core.cpp` `fault_control_loop` | Polls `RT_FAULT_CONTROL_FILE` for `camera_loss`, `camera_timeout`, and `writer_stall` requests used by the soak tests | CPU 0, `SCHED_OTHER` |
| Log writer | `native/src/log_writer.cpp` | Separate `LogWriter` thread: converts the frame for overlay, encodes the 960x600 JPEG preview, writes full-resolution snapshots for NG and FAILSAFE, encodes requested full-resolution captures, writes capture acknowledgements, and appends JSONL records | `SCHED_OTHER`; inherits the RT process affinity unless explicitly pinned. It is not a real-time thread |
| HMI | `src/pallet_tilt/hmi.py`, `src/pallet_tilt/web/` | FastAPI app served by `uvicorn --workers 1`: reads shared memory, serves `/`, `/assets/<path>`, `/ws`, `/mjpeg`, `/capture`, `/captures/<filename>`, `/status`, `/health`, `/api/settings`, `/api/settings/apply`, `/api/settings/mode`, `/api/profiles`, `/api/profiles/save`, `/api/profiles/load`, `/api/profiles/revert`, and `/api/events`; the browser UI has Dashboard, Logs, Settings, and About pages | `${HMI_CPU}` (default CPU 0-1), `nice 10` |

The Python reference in `src/pallet_tilt/rt_app.py` follows the same split:
capture thread, geometry thread, watchdog thread, async writer, and optional
fault control. It is the behavioral reference for the C++ port and remains
available as a fallback.

The repository does not pin the C++ `LogWriter` thread to CPU 0 in
`rt_core.cpp`; the Python reference does. Keep this difference in mind when
reviewing CPU isolation or interpreting affinity output. The writer is
`SCHED_OTHER` and never runs with the RT priorities, but its CPU mask comes
from the process affinity.

Two other implementation details matter during review. The C++ SPSC ring
rejects a new frame when it is full and counts `ring_dropped`; the Python
reference ring drops the oldest item, with the same effective depth of 2. The
C++ `Camera::trigger()` path executes `TriggerSoftware` in the capture loop
even when `TriggerMode` is `Off`; the NUC 600-frame and partial soak runs
passed with free-run, but this interaction should be reviewed when S7 changes
the trigger mode.

## Camera and host settings that affect architecture

- Camera: Basler `acA1920-40gc` at `172.16.2.51`, GigE Vision, BayerRG8,
  1920x1200. The host needs a dedicated camera NIC; the reference NUC uses
  `enp88s0` (MAC `88:ae:dd:02:d1:a8`) and Wi-Fi `wlo1` for LAN, HMI, and SSH.
- Host alias: `docker/entrypoint.sh` finds the interface by `CAMERA_IFACE_MAC`
  and adds `CAMERA_SUBNET_IP` (default `172.16.2.10/24`) only if the interface
  has no address in that subnet. It is idempotent and does not stop the
  container when the NIC is missing.
- Runtime lock: `configs/default.yaml` sets exposure `38000 us`, gain `238`,
  and white balance `Off` for production. Commissioning mode uses auto
  exposure and auto gain with target value 110 and gain limit 360.
- Transfer size: the container exposes `PALLET_CAM_PACKET_SIZE` (Compose default
  `1476`; the NUC validation configuration uses `4096`). The 30-minute R0 test
  on the NUC i225 passed with `4096`. Jumbo `8984` failed on that port with
  low frame rate, failed grabs, and timeouts; the decision to keep `4096` is
  documented in [flows/development.md](../flows/development.md).
- Trigger mode: the current config uses `TriggerMode Off` (free-run at 25 fps).
  The camera config still accepts `On` and the software trigger path for the
  earlier reference flow. Hardware trigger through Modbus TCP belongs to the
  deferred S7 phase.
- Host network and CPU: Compose uses `network_mode: host`, with `NET_ADMIN`,
  `SYS_NICE`, and `IPC_LOCK`. The reference NUC isolates RT cores with
  `isolcpus=domain,managed_irq,2,3,6,7`, `nohz_full=2,3,6,7`,
  `rcu_nocbs=2,3,6,7`, and `irqaffinity=0,1`. The host tuning script sets MTU
  9014, RX ring 4096, coalescing 62 us, `rmem_max` 4096000, and the
  `performance` governor. The network settings are reapplied after reboot with
  the script; the kernel command line persists in GRUB.

## FrameResult v1 and shared memory

The contract is defined twice, with compile-time/layout checks in both
languages: `native/include/frame_result_v1.hpp` and
`src/pallet_tilt/shm.py`. Python tests freeze the offsets in
`tests/test_contract.py`.

The result file uses magic `0x50544C54` (`PTLT`), a 64-byte header, and two
56-byte slots in a double-buffer seqlock layout. The active slot and seqlock are
updated around each result. The total result file layout is 176 bytes.

| Field | Type | Offset | Meaning |
|---|---|---:|---|
| `version` | `uint16` | 0 | Contract version, currently 1 |
| `seq` | `uint64` | 8 | Monotonic frame sequence number |
| `ts_capture_ns` | `uint64` | 16 | Monotonic timestamp after frame retrieval |
| `ts_decision_ns` | `uint64` | 24 | Monotonic timestamp after decision |
| `tilt_deg` | `float32` | 32 | Median line angle in degrees; NaN when unavailable |
| `offset_x_px` | `float32` | 36 | Object center minus ROI center X; NaN when unavailable |
| `offset_y_px` | `float32` | 40 | Object center minus ROI center Y; NaN when unavailable |
| `verdict` | `uint8` | 44 | `0=OK`, `1=NG`, `2=NO_DETECTION`, `3=FAILSAFE` |
| `reason` | `uint16` | 46 | Bitmask: tilt 1, offset X 2, offset Y 4, no detection 8, failsafe 16 |
| `latency_ms` | `float32` | 48 | `ts_decision_ns - ts_capture_ns` in milliseconds |

The same file header carries health information:

| Header field | Offset | Meaning |
|---|---:|---|
| `magic`, `version` | 0, 4 | Contract marker and version |
| `active_slot` | 8 | Active result slot, 0 or 1 |
| `seqlock0`, `seqlock1` | 12, 16 | Seqlocks for the two slots |
| `state` | 20 | `0=RUNNING`, `1=DEGRADED` |
| `missed` | 24 | Missed frame counter |
| `deadline_misses` | 32 | Deadline overrun counter |
| `writer_dropped` | 40 | Writer queue drops |
| `ring_depth` | 48 | Current ring depth |
| `writer_queue` | 52 | Current writer queue depth |

The preview file has magic `0x50545056` (`PTPV`), a 64-byte header, and a
1 MiB maximum JPEG payload. Its header carries sequence, timestamp, length,
seqlock, and heartbeat. The capture control file has magic `0x50544350`
(`PTCP`), layout version 1, a 32-byte header, and a 256-byte filename buffer
(288 bytes total). It stores `request_id` at offset 8, `ack_id` at 16,
`ack_state` at 24 (`0` pending, `1` saved, `2` error), `ack_path_len` at 28,
and the filename at 32. The HMI writes `request_id`; the geometry thread reads
it and attaches it to the next writer job; the writer thread saves the PNG and
writes the matching acknowledgement. The defaults are
`/dev/shm/pallet_tilt_result`, `/dev/shm/pallet_tilt_preview`, and
`/dev/shm/pallet_tilt_capture`, overridable with `PALLET_SHM_RESULT`,
`PALLET_SHM_PREVIEW`, and `PALLET_SHM_CAPTURE`.

## Camera settings contract and profile precedence

Settings changes use a separate bounded shared-memory mailbox,
`/dev/shm/pallet_tilt_settings` (16384 bytes, overridable with
`PALLET_SHM_SETTINGS`). It has a 128-byte header, a 16-entry request area
(32-byte entries), a single acknowledgement slot, and a seqlock-protected
snapshot with up to 128 entries and a 256-byte metadata block. The contract
freezes 43 field ids, selector ids, modes (`live`, `tuning`), states (`pending`,
`applied`, `rejected`, `failed`), and error codes in
`native/include/camera_settings_v1.hpp` and `src/pallet_tilt/settings.py`.

- **Single owner.** Only `rt-core` writes camera nodes. The HMI never imports
  `pypylon` and never opens the camera; it validates a request, writes it to the
  mailbox, and waits for a matching `request_id`, `generation`, and ack within
  2500 ms. A generation change means the RT process restarted and the request is
  rejected with HTTP 503; a timeout is HTTP 504.
- **Frame-boundary apply.** `rt-core` consumes at most one request at a frame
  boundary in the capture thread. A batch contains at most 16 entries in the
  protocol, while live/tuning apply is limited to **4 entries**; F0 measured that
  4 entries fit the frame budget and 8 entries exceeded 20 ms. The apply path
  saves old values and selector positions, writes selector before value,
  reads back each node, restores values and selectors on mismatch, and reports
  incomplete rollback explicitly. `GammaSelector`, `GammaValue`, pixel format,
  ROI, frame rate, trigger, and other structural fields are read-only.
- **Allowed changes.** Fields classified `live_safe` may be changed in `live`
  mode with debounce (default UI 220 ms). `tuning_only` auto functions require
  the HMI `tuning` mode and show a banner; profile saving is disabled there.
  RT restart resets the HMI mode to `live`. After a successful apply, the RT
  snapshot is rebuilt and `ResultingFramePeriodAbs` /
  `ResultingFrameRateAbs` are refreshed two frames later.
- **Profile source of truth.** Profiles live under `data/camera/` from
  `data.profile_dir: camera` in `configs/default.yaml`: one YAML file per
  profile revision, `active.json` with the active pointer and `last_good`, and
  `audit.jsonl`. Writes use a writer lock, temporary file, fsync, atomic rename,
  and schema/serial/model validation. `configs/` remains read-only inside the
  container. On camera open and reconnect, `rt-core` selects the active profile,
  falls back to `last_good`, then to the base YAML before `StartGrabbing`; the
  fallback source is logged.
- **HMI API.** `GET /api/settings` returns schema, actual values, mode,
  generation, snapshot sequence, device identity, and active pointer.
  `POST /api/settings/apply` returns 200 on a read-back match, 409 when another
  settings operation is in flight, 422 on validation or RT rejection, 503 when
  the snapshot/camera/RT is unavailable or restarted, and 504 on timeout.
  `POST /api/settings/mode` switches between `live` and `tuning`.
  `GET /api/profiles`, `POST /api/profiles/save`, `POST /api/profiles/load`, and
  `POST /api/profiles/revert` expose profile management; load applies the
  profile in 4-entry chunks before moving the active pointer and rolls back the
  previous profile on failure. `GET /api/events` tails bounded bytes and lines
  from the JSONL log. `GET /assets/<path>` serves local CSS/JS with traversal
  rejection. All settings and profile mutations share a single-flight lock and
  the existing capture lock remains separate.

## Real-time path rules

1. **One camera owner.** The camera is opened only by the RT process. HMI and
   tools read shared memory instead of opening the camera concurrently.
2. **Bounded queues and preallocated buffers.** Capture uses 16 preallocated
   1920x1200 slots. The ring limit is 2 by default. The writer queue has 8 slots
   and recycles the oldest ready slot on overload, counting a drop.
3. **No disk, JPEG, or formatting in the capture and geometry loops.** The
   writer thread performs overlay, JPEG encoding, snapshots, capture PNG
   encoding, and JSONL writes. A capture request adds only a shared-memory
   atomic read and a writer-job flag; the camera path is unchanged.
4. **Deadline and fail-safe.** The geometry thread computes latency from the
   post-retrieval capture timestamp to the decision timestamp. Latency above
   `rt.deadline_ms` (default 40 ms) increments `deadline_misses`, marks the
   state `DEGRADED`, and turns the frame verdict into `FAILSAFE` (reason 16).
   Three consecutive good frames recover the state to `RUNNING`.
5. **Stale camera.** The watchdog marks `DEGRADED` when the time since the last
   captured frame exceeds `rt.frame_timeout_ms` (default 2000 ms). The capture
   thread closes and retries the camera after an error or timeout.
6. **No blocking on clients.** The HMI reads what is present. A slow or absent
   browser does not stall the RT path; the preview slot is overwritten by the
   next writer job.
7. **Memory locking.** `rt-core` calls `mlockall(MCL_CURRENT | MCL_FUTURE)` and
   `cv::setNumThreads(1)` at startup; failure to lock is logged and the process
   continues. `rt_app.py` uses the same policy with Python-level locking.

## Deployment topology

The runtime image is a multi-stage build (`Dockerfile`):

- `base`: `python:3.11-slim` with pinned Python packages and `iproute2`/`ethtool`.
- `cpp-build`: installs build tools, OpenCV development libraries, yaml-cpp,
  nlohmann-json, gtest, and pylon SDK 7.5.0.15658; builds and runs sanitizer
  gtest; builds release `rt_core` and `probe`; collects the minimal pylon runtime.
- `dev`: adds pytest/httpx, Python source, tests, scripts, Docker scripts, and
  native sources; builds native code during `dev.sh`.
- `runtime`: keeps the slim base plus OpenCV runtime libs, yaml-cpp, libusb,
  libxml2, pylon runtime, `/app/bin/rt-core`, `/app/bin/probe`, Python source,
  configs, scripts, and Docker scripts. It exposes port 8080.

Compose runs the service with host networking, the volumes
`./configs:/app/configs:ro` and `./data:/app/data`, `restart: unless-stopped`,
and a health check against `http://127.0.0.1:${APP_PORT}/health` every 5 seconds.
The entrypoint adds the camera subnet alias before `start.sh` starts the HMI and
RT process. In development Compose (`docker-compose.dev.yml`), `src`, `tests`,
`docker`, `native`, `configs`, and `data` are bind-mounted; `dev.sh` rebuilds
native code at startup, runs `uvicorn --reload`, and restarts the RT process
without auto-reloading it.

## Current boundaries

- The default detector is the classical OpenCV pipeline: Hough lines for tilt,
  contour threshold plus minimum-area rectangle for object center, and simple
  offset relative to the ROI center. The configuration thresholds are
  provisional until real pallet calibration (S5).
- The HMI and JSONL logging are implemented. Modbus TCP trigger/PLC output (S7)
  and YOLO OBB inference (S8) are planned but not present in the repository.
- The 600-frame R3 latency gate passed on the NUC. The full 24-hour R2 soak and
  all long-duration fault checks are still open; see
  [flows/development.md](../flows/development.md) for the current status.
- The optional RT kernel and `cyclictest` gate (R4) are not installed in the
  current validation state. The standard kernel isolation settings described
  above were used during the NUC gates.
