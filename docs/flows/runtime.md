# Runtime and End-to-End Flow

This document describes the runtime path implemented in the repository. The
current production path uses the compiled `rt-core` binary; the Python
reference `rt_app.py` mirrors the same stages and is used when the binary is
unavailable and by the test suite.

## Technical flow

```mermaid
flowchart LR
    CAM["Basler acA1920-40gc<br/>GigE Vision, BayerRG8 1920x1200"] --> CAP["Capture thread<br/>CPU 2, SCHED_FIFO 90<br/>OneByOne, frame slots"]
    CAP -->|"FrameView: seq, ts, pixels"| RING["Bounded SPSC ring<br/>ring_depth default 2"]
    RING --> GEO["Geometry thread<br/>CPU 3, SCHED_FIFO 80<br/>ROI, gray, detect, geometry, decision"]
    GEO --> RES["ResultWriter<br/>FrameResult v1 double buffer<br/>and health in shared memory"]
    GEO --> WQ["WriterQueue<br/>depth default 8, drop-oldest"]
    WQ --> LOGW["LogWriter thread<br/>SCHED_OTHER, non-RT"]
    LOGW --> PREV["PreviewWriter<br/>JPEG preview shared memory"]
    LOGW --> DATA["data/logs/detections.jsonl<br/>data/snapshots/ng_*.png<br/>data/captures/capture_*.png"]
    RES --> HMI["HMI process<br/>FastAPI on CPU 0-1, nice 10"]
    PREV --> HMI
    HMI -->|"POST /capture request"| CAPCTL["CaptureControl shared memory<br/>/dev/shm/pallet_tilt_capture"]
    GEO -->|"read request id"| CAPCTL
    LOGW -->|"write ack and filename"| CAPCTL
    HMI -->|"settings request"| SETSHM["Settings mailbox<br/>/dev/shm/pallet_tilt_settings"]
    SETSHM -->|"read at frame boundary"| CAP
    CAP -->|"ack and snapshot"| SETSHM
    SETSHM -->|"wait ack and read"| HMI
    HMI -->|"profile save, load, pointer"| PROF["data/camera/<br/>profiles, active.json, audit"]
    PROF -->|"active, last_good, YAML on open"| CAP
    HMI --> UI["Browser UI<br/>Dashboard, Logs, Settings, About<br/>/ws, /mjpeg, /status, /health, /capture, /api"]
    WATCH["Watchdog thread<br/>CPU 0, SCHED_OTHER"] --> RES
    FAULT["Optional fault-control thread<br/>CPU 0, SCHED_OTHER"] -. "test requests" .-> CAP
    FAULT -. "test requests" .-> LOGW
    START["docker/start.sh supervisor"] -. "spawn, restart RT after 2 s" .-> CAP
    START -. "spawn HMI" .-> HMI
```

## End-to-end frame lifecycle

```mermaid
flowchart TD
    A["Camera frame available<br/>free-run at 25 fps or trigger"] --> B["Capture into preallocated slot<br/>record ts_capture_ns after retrieval"]
    B --> C["ROI crop and BayerRG8 to gray"]
    C --> D["detect_tilt: Gaussian blur, Canny,<br/>HoughLinesP, median normalized angle"]
    C --> E["detect_object: threshold, morphology,<br/>largest contour, minAreaRect center"]
    D --> F["Geometry: offset from ROI center<br/>and optional calibrated px_to_mm"]
    E --> F
    F --> G{"Tilt and offset available?"}
    G -->|"no"| ND["NO_DETECTION<br/>reason bit 8"]
    G -->|"yes"| H{"Tilt or offset above threshold?"}
    H -->|"no"| OK["OK<br/>reason bit 0"]
    H -->|"yes"| NG["NG<br/>reason bits 1, 2, or 4"]
    OK --> M{"Latency above deadline_ms?"}
    NG --> M
    ND --> M
    M -->|"yes"| FS["FAILSAFE, reason bit 16<br/>state DEGRADED, deadline miss count"]
    M -->|"no"| PUB["Publish FrameResult v1 and health<br/>queue async logger job"]
    FS --> PUB
    PUB --> HMI["HMI reads result and preview<br/>WebSocket and MJPEG clients"]
    PUB --> PERSIST["JSONL log and full-res<br/>NG or FAILSAFE snapshot"]
    PUB --> NEXT["Next frame"]
```

The loop is repeated for every frame. The current configuration uses free-run
(`TriggerMode Off`); the deferred S7 phase will connect a Modbus TCP trigger
path. The diagram ends at the HMI and local persistence because PLC output is
not implemented in this repository yet.

## Stage responsibilities

| Stage | Code | Input | Output | Notes |
|---|---|---|---|---|
| Acquisition | `native/src/camera.cpp`, `native/src/rt_core.cpp` | Camera stream | `FrameView` with `seq`, monotonic capture timestamp, pixels | Capture thread owns the camera; reconnect loop on camera errors |
| Handoff | `native/include/ring.hpp` | `FrameView` | Ring item | Bounded by `rt.ring_depth`; overflow increments `ring_dropped` |
| Preprocess | `native/src/preprocess.cpp`, `src/pallet_tilt/preprocess.py` | Raw Bayer frame, ROI | Gray image | Crop ROI, `COLOR_BayerRG2GRAY`; buffers reused |
| Tilt detection | `native/src/detect.cpp`, `src/pallet_tilt/detect.py` | Gray image | Median angle and retained lines | `GaussianBlur`, `Canny`, `HoughLinesP`; angles are folded into `(-90, 90]`; lines above 20 deg from horizontal are ignored |
| Object detection | `native/src/detect.cpp`, `src/pallet_tilt/detect.py` | Gray image | Center, rotated rectangle size, angle | Binary threshold, morphology close/open, largest contour, `minAreaRect` |
| Geometry | `native/src/geometry.cpp`, `src/pallet_tilt/geometry.py` | Detection results, ROI | `tilt_deg`, `offset_x_px`, `offset_y_px` | Offset is object center minus ROI center; optional `px_to_mm` after calibration |
| Decision | `native/src/decision.cpp`, `src/pallet_tilt/decision.py` | Tilt, offset, thresholds | Verdict, reason text, reason bitmask | `OK` when both values exist and are within `max_tilt_deg` and `max_offset_px`; otherwise `NG`; missing geometry is `NO_DETECTION` |
| Fail-safe | `native/src/watchdog.cpp`, `native/src/rt_core.cpp` | Measured latency, watchdog state | `FAILSAFE` verdict, `DEGRADED` state | Deadline overrun is strict `latency_ms > deadline_ms`; three good frames recover to `RUNNING` |
| Publication | `native/src/shm.cpp`, `native/src/log_writer.cpp` | `FrameResultV1`, frame, writer job | Shared memory result, health header, preview slot, capture control, JSONL, snapshot, capture PNG | Result and health go to `/dev/shm/pallet_tilt_result`; preview to `/dev/shm/pallet_tilt_preview`; capture request/ack to `/dev/shm/pallet_tilt_capture`; full-resolution snapshot only for `NG` and `FAILSAFE`; clean full-resolution capture PNG for requested captures |
| Serving | `src/pallet_tilt/hmi.py` | Shared memory result, preview, capture control, settings mailbox, profile store | Browser UI and assets, `/ws`, `/mjpeg`, `/capture`, `/captures/<filename>`, `/status`, `/health`, `/api/settings`, `/api/settings/apply`, `/api/settings/mode`, `/api/profiles`, `/api/profiles/save`, `/api/profiles/load`, `/api/profiles/revert`, `/api/events` | The HMI does not open the camera and does not block the RT process; capture requests are relayed to the writer thread, settings requests are applied by `rt-core` at a frame boundary, and profile writes are atomic in `data/camera/` |

## Timing, queues, and fault behavior

- The latency measured for the gate is the time from the capture timestamp
  taken after `retrieve` to the decision timestamp. It includes ROI
  preprocessing, classical detection, geometry, and decision. It does not
  include waiting for the next frame or time spent in the asynchronous writer.
- Default `rt.deadline_ms` is 40 ms, `rt.ring_depth` is 2, `rt.writer_queue_depth`
  is 8, and `rt.frame_timeout_ms` is 2000 ms.
- When the geometry thread is late, `deadline_misses` increases and the frame is
  published as `FAILSAFE` with NaN tilt/offset values; state becomes `DEGRADED`.
  The HMI reports `DEGRADED` while the condition persists. Three good frames are
  required to return to `RUNNING`.
- When camera retrieval times out or fails, the capture thread logs the error,
  closes the camera, waits `reconnect_delay`, and retries. While no fresh frame
  arrives, the watchdog marks the state `DEGRADED` after the frame timeout.
- Writer overload is bounded: the oldest ready writer slot is recycled and
  counted in `writer_dropped`, matching the Python reference drop-oldest policy.
  Writer exceptions increment the error count and do not stop the RT loop.
- Preview encoding happens in the writer thread. A slow browser cannot stall
  capture or geometry.

## HMI consumption

| Endpoint | Behavior |
|---|---|
| `/` | Local HTML shell for Dashboard, Logs, Settings, and About; loads `/assets/app.css` and `/assets/app.js`. JavaScript opens one `/ws` connection, requests preview frames only for visible Dashboard/Settings pages, draws JPEG frames, polls `/status` and `/api/events`, and implements capture, settings, and profile controls with no external CDN |
| `/assets/<path>` | Local CSS or JavaScript asset from `src/pallet_tilt/web/`; traversal and non-asset extensions return 404 |
| `/ws` | WebSocket pull. The client sends a request byte; the server replies with 16 bytes containing big-endian `seq` and `ts_ns`, followed by JPEG bytes from the preview slot. If no preview exists, it sends 16 zero bytes |
| `/mjpeg` | Multipart JPEG stream from the preview slot at `hmi.pull_interval_ms` (66 ms default) |
| `/status` | JSON with `tilt_deg`, `offset_px`, `result`, `fps`, `timestamp`, `camera_connected`, `state`, `seq`, `latency_ms`, `age_ms`, `rt_alive`, `rt_state`, `missed`, `deadline_misses`, `writer_dropped`, `ring_depth`, `writer_queue`, and `thresholds` |
| `/health` | HTTP 200 when the RT heartbeat is alive and the frame is fresh; otherwise HTTP 503 with `status=degraded` and the same diagnostic fields |
| `/capture` | `POST` asks the RT writer for one full-resolution capture and waits for the shared-memory acknowledgement. Returns `{ok, filename, url}` on success, 409 while another capture is in progress, 503 when RT is not alive, and 504 on timeout |
| `/captures/<filename>` | Serves a saved capture PNG from `data/captures/` as a download; invalid or missing names return 404 |
| `/api/settings` | Returns 200 with schema, actual snapshot values, mode, generation, snapshot sequence, device identity, active profile pointer, and UTF-8 JSON metadata; returns 503 when the RT snapshot is unavailable |
| `/api/settings/apply` | Validates up to 4 live/tuning entries, writes the settings mailbox, waits for ack, and returns 200 on read-back match, 409 while busy, 422 on validation/rejection, 503 on RT unavailable/restart generation mismatch, 504 on timeout |
| `/api/settings/mode` | Switches the HMI between `live` and `tuning`; returns 200, 409 when busy, 422 on invalid mode, 503 without RT snapshot |
| `/api/profiles` | Lists saved revisions and the active pointer |
| `/api/profiles/save` | Saves current live read-back values as a validated profile revision; returns 201, 409 while busy/tuning, 422 invalid data, 503 unavailable |
| `/api/profiles/load` | Applies a selected revision in 4-entry chunks and moves the active pointer only after success; returns 200, 404 missing, 409 busy/tuning, 422 camera/validation mismatch, 503 unavailable, 504 timeout |
| `/api/profiles/revert` | Restores `last_good` pointer; returns 200, 409 busy/tuning, 422 missing fallback, 503 unavailable |
| `/api/events` | Returns a bounded tail of the JSONL log; `limit` (1..500) and `max_bytes` (1..1048576) cap returned rows and bytes read |

The HMI classifies state from the shared heartbeat and result timestamp:
`NO_DATA` when the preview heartbeat is stale, `DEGRADED` when the RT health
state is degraded or the frame is not fresh, otherwise `RUNNING`. The HMI
serves the UI itself; no X11 server or frontend build step is required.

## Settings and profile flow

```mermaid
sequenceDiagram
    participant UI as Browser Settings
    participant HMI as HMI FastAPI
    participant SHM as Settings mailbox
    participant RT as rt-core capture thread
    participant PROF as data/camera
    UI->>HMI: GET /api/settings
    HMI->>SHM: read snapshot and generation
    SHM-->>HMI: schema, values, mode
    HMI-->>UI: 200 JSON
    UI->>HMI: POST /api/settings/apply, up to 4 changes
    HMI->>HMI: validate batch and single-flight lock
    HMI->>SHM: request_id, generation, entries
    RT->>SHM: read request at frame boundary
    RT->>RT: save old selector/value, write, read-back, rollback on mismatch
    RT->>SHM: ack and new snapshot
    HMI->>SHM: wait for ack and generation
    HMI-->>UI: 200 applied or 409/422/503/504
    UI->>UI: wait preview seq greater than apply start seq
    RT->>PROF: on open or reconnect read active, last_good, YAML
    HMI->>PROF: save revision or move atomic pointer after apply
```

The settings mailbox is independent from preview and capture shared memory. The
HMI holds one settings lock across validation, request, and ack wait; a second
request returns 409. A generation change during the wait returns 503 so a stale
request is never reported as applied. Profile saving is disabled in `tuning`
mode; RT restart resets the HMI mode to `live`. On camera open and reconnect,
`rt-core` applies the active profile, falls back to `last_good`, then to
`configs/default.yaml` before `StartGrabbing`.

## End-to-end operational boundary

```mermaid
flowchart LR
    A["Cycle start<br/>free-run now, PLC trigger later"] --> B["Capture and analyze frame"]
    B --> C["Verdict and metrics in shared memory"]
    C --> D["HMI display and operator view"]
    C --> E["JSONL log and snapshot for NG/FAILSAFE"]
    D --> F["Production action<br/>PLC output not yet implemented"]
    E --> G["Post-run review and calibration"]
    G -. "thresholds, ROI, calibration" .-> B
```

The current repository covers the camera-to-verdict path, the browser HMI, and
local logging. A PLC-driven trigger and a line-stop/actuator output remain in
the deferred S7 phase. Geometry calibration (S5) and optional ML advisory
output (S8) have their own guides: [usage](../guides/usage.md) and
[training](../guides/training.md).
