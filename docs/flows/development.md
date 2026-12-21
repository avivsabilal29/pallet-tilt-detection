# Development Flow

This document traces how the project reached its current state, why the
real-time path was extracted to C++, and which gates have been measured. It
also explains the local development loop. Build and run commands are in
[../guides/usage.md](../guides/usage.md).

## From Python reference to C++ rt-core

```mermaid
flowchart LR
    S0["S0<br/>Docker skeleton and camera probe"] --> S1["S1<br/>Camera NIC bootstrap by MAC"]
    S1 --> R0["R0<br/>Host link tuning and jitter gate"]
    R0 --> S2["S2<br/>Python reference pipeline"]
    S2 --> S3["S3<br/>HMI and FrameResult v1 contract"]
    S3 --> R1["R1<br/>Python RT hardening and watchdog"]
    R1 --> R2{"R2<br/>24-hour soak and fault gate"}
    R2 -->|"pass"| S6["S6<br/>Portable image and NUC move"]
    R2 -->|"fail or latency risk"| R3["R3<br/>C++ rt-core with same contract"]
    R3 --> G2["R2/R3 gate on NUC<br/>600-frame latency and 24-hour soak"]
    G2 --> S6
    S2 -. "real pallet data" .-> S5["S5<br/>Calibration and final thresholds"]
    S5 -.-> S6
    S6 --> R4["R4<br/>Strict OS and RT kernel, optional"]
    S6 --> S7["S7<br/>Modbus TCP trigger, deferred"]
    S6 --> S8["S8<br/>YOLO OBB advisory, optional"]
```

The phases are grouped into setup steps (`S*`) and reliability or gate steps
(`R*`). The sequence is not strictly one-way: calibration (S5) can wait for
real pallet data, and the reliability gates can cause the RT path to move from
Python to C++ while the Python reference stays as the behavioral baseline.

## Phase map and current status

Status is as of 2026-12-21 on commit `8e4c664` plus the F6 documentation and soak-runner updates. The NUC validation results are
measurements from the reference NUC11PAH and its i225-V camera NIC. They are
reported with the condition under which they were measured.

| Phase | Delivered | Status and evidence |
|---|---|---|
| S0 | Docker skeleton, camera probe, Compose dev watch | Complete. Python probe enumerated `acA1920-40gc` and grabbed a 1920x1200 frame; bridge network control returned no devices; dev watch showed live source changes |
| S1 | Entrypoint with MAC-based camera NIC lookup, subnet alias, network switch | Complete. Alias added when missing, left unchanged when present, skipped with `CAMERA_AUTO_NET=0`; wrong MAC lists interfaces; uppercase MAC normalized |
| R0 | Host link tuning and jitter gate | Complete on the NUC with packet size 4096. 1800 s run: 45,000 frames, 25.00 fps, interval p99 40.1 ms, max 43.8 ms, 0 timeouts, 0 failed grabs, 0 frame gaps, 0 host drops; `dmesg` showed no `igc` reset. Packet size 8984 failed on the same NIC; see the deviation note below |
| S2 | Python reference pipeline: config, camera, preprocess, detect, geometry, decision, logging, overlay, CLI | Complete. Synthetic geometry test within 0.3 deg and 1 px; `capture` writes a 1920x1200 PNG and JSONL record; invalid config exits 2; trigger On/Software path tested; class session |
| S3 | FastAPI HMI, shared memory contract, preview slot, browser UI | Complete. `/`, `/ws`, `/mjpeg`, `/status`, `/health` verified; `FrameResult v1` frozen in Python and C++ tests; container healthy in the runtime image |
| R1 | Python RT hardening: capture/geometry/watchdog/writer threads, bounded queues, `mlockall`, GC freeze, CPU affinity | Complete on the NUC with isolated cores. 1000-frame Python gate: seq contiguous, 0 drops, 0 deadline misses, latency p50 9.158, p95 9.242, p99 9.543, p99.9 10.878, max 14.058 ms. Watchdog simulation: 7 frames, delay 60 ms on frame 2, frames 2 and 3 `FAILSAFE`/`DEGRADED`, recovered on frame 6; two deadline misses |
| R2 | `scripts/soak_test.py`, fault injection hooks, soak report format | Partial. `disk_fill` passed in a 12 MB tmpfs: ENOSPC errno 28, 11 MB written, delta missed 0, deadline 0, RT stayed alive. A C++ soak ran for 7.88 h before being paused for NUC relocation: 706,329 frames, 24.89 fps, p99.9 17.089 ms, max 26.716 ms, missed 0, deadline 0, four `DEGRADED` frames; `writer_dropped` reached 2,288 during injected writer stalls. The 24-hour duration gate and the final all-scenario report are **not closed** |
| R3 | C++17 `rt-core`, `probe`, native gtest, multi-stage image, runtime target | Engineering complete; 24-hour gate open. Sanitizer gtest suite passed; 600-frame NUC gate passed: 25.01 fps, p50 9.1, p95 9.379, p99 10.293, p99.9 15.257, max 15.257 ms, 0 drops, 0 deadline misses, all frames `NO_DETECTION` on the empty scene. The C++ path is the default in the runtime image; Python remains a fallback |
| S6 | Portable image scripts, README, tar export, clean NUC move | Complete on Ubuntu 24.04. Export tar measured 379 MB; `docker load` 18 s plus `scripts/run.sh` 6 s on the clean NUC; HMI and both camera probes worked. Windows 11 plus Docker Desktop was dropped as a target on 2026-12-21 |
| S5 | Real-data geometry calibration and final thresholds | Not started. Requires at least 20 real samples with OK/NG variation, camera intrinsics/homography and px-to-mm calibration, confusion results, and Aviv's approval of final thresholds. Current `max_tilt_deg=1.0` and `max_offset_px=20.0` remain provisional |
| R4 | Optional RT kernel, cyclictest/rtla, strict host tuning | Not started as a formal phase. Standard kernel isolation settings (cores 2,3,6,7) were applied for NUC measurements; an RT kernel and the `cyclictest` gate are still open |
| S7 | Modbus TCP hardware trigger with PLC Omron | Deferred. Needs PLC model, IP, unit ID, coil/register map, and wiring details. Current camera trigger is free-run `Off` |
| S8 | Optional YOLO OBB advisory inference | Not started. No labeled dataset, training code, or ONNX/OpenVINO sidecar exists in the repository yet. The plan carries an S8 gate of a default image below 800 MB, while the measured R3 runtime image is 1.15 GB; that conflict needs a decision before S8 acceptance. See [../guides/training.md](../guides/training.md) |

### Why the RT path moved to C++

The Python reference provided the baseline for the geometry, config,
shared-memory contract, HMI, and logging, and made the tests easy to write. Measurements on a shared
development laptop showed latency that depended on host contention: the 600-frame
Python run had p99 26.80 ms and max 214.43 ms, with one outlier that triggered
the watchdog. On the NUC with isolated cores, the Python 1000-frame R1 gate
improved to p99.9 10.878 ms and max 14.058 ms. The project still extracted the
hot path to C++ (`R3`) to reduce runtime dependence on Python GC and
interpreter behavior. Both paths emit the same `FrameResult v1` contract, use
the same `configs/default.yaml` thresholds, and share golden geometry tests.

### Packet-size and trigger deviations

- The original R0 target assumed jumbo `GevSCPSPacketSize=8984` with MTU 9014.
  On the NUC i225-V port, `8984` produced 6-7 fps, many failed grabs, timeouts,
  and p99 in the hundreds of milliseconds; `8192`, `8960`, and `8972` also
  failed. `4096` passed the 30-minute gate and is used for all NUC gate runs.
  The long-term choice between keeping 4096 and investigating 8984 is still a
  decision point; do not silently raise the packet size on a target without a
  fresh R0 gate.
- Trigger mode was changed to `Off` (free-run) so the camera reaches 25 fps
  while exposure is 38 ms and serial trigger readout would otherwise limit the
  stream to about 15-16 fps. The hardware/Modbus trigger path remains S7 work.

### Current open gates

- 24-hour R2 soak and final report. The first 7.88 h were archived on the NUC
  host after the run was paused for relocation; a new full run is needed after
  the move. No claim of a passed 24-hour gate is made here.
- S5 calibration and threshold approval.
- S7 PLC trigger, S8 ML advisory, and optional R4 strict kernel work.

## Dashboard and camera settings phases

The dashboard and camera settings work is tracked as phases F0–F6 in the plan
and is implemented on top of the `rt-core` and HMI stack:

| Phase | Delivered | Status |
|---|---|---|
| F0 | Camera node probe, per-field write/read cost, selector cost, batch gap measurements | Complete. 5 probe runs saved in `data/settings-probe/`; live apply batch limited to 4 entries; Gamma selector/value read-only |
| F1 | Settings shared-memory contract, 43 field schema, Python/C++ validators, golden tests | Complete. Sanitizer gtest and Python contract tests pass |
| F2 | Live-safe apply at frame boundary, read-back, rollback, selector restore, snapshot | Complete. Fake-node tests and NUC 600-frame live gate pass; production Auto `Continuous` rejected |
| F3 | Profile store, active pointer, `last_good`, audit, open/reconnect recovery | Complete. Restart/reconnect/fallback tests pass on the NUC |
| F4 | HMI settings, mode, profile, event APIs and single-flight locks | Complete. `tests/test_hmi.py` and `tests/test_hmi_settings.py` pass every status path |
| F5 | Local Dashboard/Logs/Settings/About assets and dynamic Settings renderer | Implemented and tested locally and on the NUC browser; Aviv visual/operator acceptance is the remaining human gate |
| F6 | NUC image gate, 30-minute apply soak, reconnect/restart profile check, English docs | **Gate not passed.** The rebuilt image, endpoints, browser preview/apply/save, and docs ran on the NUC, but the 30-minute soak failed targeted criteria: p99.9 27.011 ms (target 20), max 30.264 ms (target 30), `writer_dropped` 74, and 74 sequence gaps. Apply was 880/880 successful; memory growth 7.875 MB. The run created 1,832 NG snapshot records and roughly 2,355 new PNGs (~9 GB), which saturated the writer and drove the latency/drop spikes. The full 24-hour R2 gate also remains open |

The 30-minute F6 soak exercises periodic live-safe apply every 2 seconds while
the camera streams at 25 fps; the result is recorded in the vault plan and
[../guides/usage.md](../guides/usage.md). It does not replace the 24-hour R2
duration gate, which stays open until a full production run is completed. The
failed 30-minute run is retained as a finding, not as a pass.

### Settings and HMI tests

Run the Python suites covering the camera settings contract, profile store, and
HMI:

```bash
PYTHONPATH=src python -m pytest tests/test_settings.py tests/test_profiles.py \
  tests/test_hmi.py tests/test_hmi_settings.py tests/test_hmi_ui.py tests/test_soak.py
```

The F0 node probe is `tools/camera_settings_probe.py`. It requires the camera to
be free (stop the runtime service first) and a Python environment with pypylon
installed, for example on the host or dev image:

```bash
docker compose stop pallet-tilt
PYTHONPATH=src python tools/camera_settings_probe.py --help
PYTHONPATH=src python tools/camera_settings_probe.py --output-dir data/settings-probe
docker compose start pallet-tilt
```

Probe output includes per-field write/read/restore timing, selector switching,
batch apply behavior, and read-back results. Never run the probe while the
runtime container owns the camera.

## Development loop

```mermaid
flowchart LR
    A["Edit Python, native, script, or config"] --> B["Local checks<br/>pytest and native gtest"]
    B --> C["Dev stack<br/>docker compose dev + watch"]
    C --> D["Rebuild native<br/>or rebuild image for dependency changes"]
    D --> E["Run functional probe or HMI check"]
    E --> F["Gate script<br/>jitter, 600-frame, or soak"]
    F --> G["Record measured result<br/>and update docs/status"]
    G --> A
```

- **Python changes:** the dev image bind-mounts `src/`, `tests/`, and `scripts/`.
  `docker/dev.sh` runs `uvicorn --reload`, so HMI Python edits reload in place.
  The RT process is deliberately not auto-reloaded; `dev.sh` restarts it after
  exit. Run `docker compose -f docker-compose.yml -f docker-compose.dev.yml up --watch`
  when you need the dev loop; `develop.watch` rebuilds the image when the
  Dockerfile or requirements change.
- **Native changes:** `docker/dev.sh` runs CMake and Ninja on `/app/native` at
  startup and uses the built `rt_core`. Restart the dev stack after changing
  C++ files to rebuild. The production build path is `scripts/build.sh`; it
  compiles inside `cpp-build`, runs sanitizer gtest, and produces the runtime
  image with `/app/bin/rt-core`.
- **Contract discipline:** keep `FrameResult v1` offsets and sizes identical in
  `native/include/frame_result_v1.hpp` and `src/pallet_tilt/shm.py`. The Python
  tests (`tests/test_contract.py`) and C++ `native/tests/contract_test.cpp`
  guard the layout. Add a golden case before changing geometry or decision
  behavior.
- **Functional checks:** use the probes from
  [../guides/usage.md](../guides/usage.md); the camera can be held by only one
  process at a time, so stop the runtime service before probing.
- **Gate runs:** use `scripts/cam_jitter.py --gate` for the link, the 600-frame
  run for short latency checks, and `scripts/soak_test.py` for long runs and
  fault injection. Keep `PALLET_CAM_PACKET_SIZE=4096` on the NUC unless a new
  R0 measurement supports another value. Record actual duration and counters;
  a short run does not satisfy the 24-hour gate.
- **Dev mode is not a latency measurement environment.** It binds source and
  runs with reload enabled; use the built runtime image and isolated host for
  deterministic gates.

## Gate targets

| Gate | Target | Notes |
|---|---|---|
| R0 link | At least 24 fps, interval p99 at most 60 ms, zero timeouts, failed grabs, frame gaps, and host drops for 1800 s | Packet size and host settings must match the measured configuration |
| R1/R2/R3 latency | Grab-to-decision p99.9 at most 20 ms, max at most 30 ms, 0 missed and 0 deadline misses over 24 hours | Start of measure is post-retrieval capture timestamp; end is decision timestamp |
| R2 faults | `cpu_stress`, `slow_hmi`, `camera_loss`, `camera_timeout`, `writer_stall`, `disk_fill`, `ml_dead` produce fail-safe or `DEGRADED` behavior and recover without crash | `disk_fill` must use a small volume or tmpfs; `ml_dead` is `skipped_na` until S8 exists |
| S5 calibration | Real-data tilt error below 0.5 deg and offset error below 2 px on at least 20 varied samples, or the limits Aviv approves; false OK/NG measured; thresholds approved | Current 1.0 deg and 20 px are provisional |
| S8 ML | Default image stays below 800 MB per the plan; inference runs in a separate process without blocking RT; validation accuracy reported; geometric verdict still emitted if inference misses its deadline | Optional and advisory; see [../guides/training.md](../guides/training.md). The 800 MB gate conflicts with the measured 1.15 GB R3 runtime image and must be reconciled before S8 acceptance. |

Measured NUC history for the most recent R0, R1, and R3 checks is summarized in
the phase table above. Keep new measurements dated and tied to the image or
source revision that produced them; do not mix laptop and NUC numbers in one
gate claim.
