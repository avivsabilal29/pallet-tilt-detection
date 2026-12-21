# Pallet Tilt Detection

Pallet tilt detection is an industrial camera system for checking pallet-stack
alignment and tilt. A Basler `acA1920-40gc` GigE camera captures 1920x1200
frames, a real-time process measures stack tilt and offset with classical
OpenCV geometry, and a browser HMI shows the result, preview stream, state, and
counters. The runtime is packaged as a Docker image for Ubuntu 24.04 LTS so the
same stack can be moved to another PC without rebuilding on arrival.

The detailed documentation lives in [docs/](docs/README.md). Each subfolder
under `docs/` has its own README explaining the files in that folder.

## What is in this project

- **Real-time vision path (`rt-core`)**: C++17 process for camera capture,
  preprocess, Hough-line tilt detection, contour object detection, offset and
  verdict calculation, watchdog, shared-memory publication, and asynchronous
  logging.
- **Python reference and HMI**: FastAPI/uvicorn web process serving a local
  dark dashboard with Dashboard, Logs, Settings, and About pages, WebSocket
  preview pull, MJPEG fallback, a Capture photo button with `/capture` and
  `/captures/<filename>`, `/status`, `/health`, bounded `/api/events`,
  settings/profile APIs, and local `/assets/<path>`; Python geometry and
  `rt_app` remain the behavioral reference and fallback runtime.
- **Camera settings and profiles**: live-safe camera controls are applied by
  `rt-core` at a frame boundary through a bounded shared-memory mailbox with
  read-back, selector restore, rollback, and snapshot; a separate Tuning mode
  gates auto functions. Profiles are stored atomically in `data/camera/` with an
  active pointer, `last_good` fallback, audit log, and automatic recovery on
  camera open and reconnect. Structural fields and gamma selector/value remain
  read-only.
- **Shared-memory contract**: fixed `FrameResult v1` result layout, health
  header, preview JPEG slot, and capture request/ack slot with golden tests in
  Python and C++.
- **Dataset capture**: the HMI button requests a clean full-resolution
  1920x1200 PNG from the RT writer and saves it as
  `data/captures/capture_<UTC timestamp>.png` without overlay; the capture
  request adds no camera work to the RT loops.
- **Portable Docker deployment**: multi-stage image, Compose runtime and dev
  overlays, build/export/load/run scripts, and offline tar transfer to a clean
  Ubuntu host.
- **Host and camera tooling**: camera NIC bootstrap by MAC and subnet alias,
  host network tuning, camera jitter gate, soak and fault-injection runner, and
  camera probes.
- **Test suites**: Python tests for config, geometry, decision, shared-memory
  contract, camera settings, profile store, HMI settings API, HMI UI contract,
  RT behavior, and soak reporting; native GoogleTest for geometry, decision,
  contract, and settings apply/rollback; sanitizer build gate in the image.
- **Optional training path (planned)**: S5 calibration on real pallet data and
  S8 YOLO OBB advisory inference. The repository currently ships the classical
  pipeline only.

## Current status

Status is from 2026-12-21.

- **Supported target:** Ubuntu 24.04 LTS amd64 with Docker Engine and Compose v2.
  Windows 11 plus Docker Desktop was dropped on 2026-12-21.
- **Completed and validated:** S0 Docker skeleton and probe, S1 camera NIC
  bootstrap, R0 camera link gate on the NUC, S2 Python reference pipeline, S3
  HMI and shared-memory contract, R1 Python RT hardening, R3 C++ `rt-core`
  600-frame latency gate, S6 portable image move to the clean NUC, HMI
  full-resolution photo capture with timestamped PNG output under
  `data/captures/`, and the F0–F5 camera settings, profile, HMI API, and
  dashboard/Settings implementation.
- **Partial and open:** R2 soak and fault injection scripts exist; `disk_fill`
  passed in a 12 MB tmpfs. A C++ 24-hour soak ran for 7.88 hours and was paused
  for NUC relocation after 706,329 frames, with 0 missed frames and 0 deadline
  misses in the partial run. The full 24-hour gate is still open. F6 ran a
  30-minute apply soak on the NUC and **did not pass** its targeted latency and
  writer criteria: p99.9 27.011 ms, max 30.264 ms, 74 `writer_dropped`, and 74
  log-sequence gaps; settings apply itself was 880/880 successful and memory
  growth was 7.875 MB. The run produced 1,832 NG snapshot records and about
  2,355 new snapshot PNGs (about 9 GB) because live exposure/gain changes on
  the empty scene created transient NG detections; the writer queue drops and
  latency spikes were tied to that snapshot pressure. F6 remains open until a
  clean soak meets the plan gate.
- **Not started or deferred:** S5 real-data calibration and final thresholds,
  S7 Modbus TCP trigger, S8 optional YOLO OBB advisory inference, and optional
  R4 RT kernel validation.
- **Runtime facts:** the default image runs `/app/bin/rt-core` with Python HMI;
  the Python `rt_app` is a fallback and reference. The current trigger mode is
  free-run `Off` at 25 fps. `max_tilt_deg=1.0` and `max_offset_px=20.0` are
  provisional.
- **Measured latency:** the NUC 600-frame R3 gate measured p99.9 15.257 ms and
  max 15.257 ms at 25.01 fps with 0 drops. The NUC i225 camera link passed the
  1800 s R0 gate with packet size `4096`; packet `8984` failed on this port.
  See [docs/flows/development.md](docs/flows/development.md) for conditions and
  evidence.

## Quick start

Run from the repository root on Ubuntu 24.04 with Docker Engine and Compose v2:

```bash
cat > .env <<'ENV'
CAMERA_IFACE_MAC=<camera-NIC-MAC>
APP_PORT=8080
PALLET_CAM_PACKET_SIZE=4096
ENV
scripts/build.sh
scripts/run.sh
```

Then open `http://127.0.0.1:8080/`. On the reference NUC the camera NIC MAC is
`88:ae:dd:02:d1:a8`; set the value for the actual host. The full install,
configuration, host tuning, probe, offline move, and troubleshooting guide is
[docs/guides/usage.md](docs/guides/usage.md).

## Camera Settings and Profiles

Open **Settings** in the sidebar. The page keeps a sticky live preview on the
left and renders controls on the right from the schema returned by
`GET /api/settings`:

- **Default** groups image/lighting, color, acquisition read-only fields, and
  camera status. Live-safe numeric controls debounce and apply automatically;
  each apply waits for the RT acknowledgement and a newer preview frame.
- **Advanced** exposes auto functions, color matrices, gamma, black level, and
  other advanced fields. Changes require the explicit **Apply perubahan** action;
  read-only and tuning-only fields show their state.
- **Mode: Live** is the production mode. **Mode: Tuning** shows a banner, enables
  tuning-only auto functions, and disables profile saving. Restarting `rt-core`
  resets the mode to `live`. In Tuning, **Auto Calibration** temporarily enables
  `GainMinimum` auto exposure/gain/white balance, waits for the camera to settle,
  freezes the live-safe read-back in Tuning, and offers an English confirmation:
  **You used Auto Calibration. Do you want to save this to the default profile?**
  Yes atomically saves the current read-back as a new `default` revision; No
  keeps the values for the Tuning session only. The flow is exposed by
  `POST /api/profiles/auto-calibrate`; `{"commit": true}` commits a pending
  calibration after confirmation.
- **Simpan Profil** saves the current live read-back as a revision under
  `data/camera/profiles/<id>/<revision>.yaml`; **Muat** applies a selected
  revision and moves `active.json` only after success; **Pulihkan last_good**
  restores the previous pointer; **Default** loads the latest revision of the
  `default` profile, which is the commissioned profile prepared to match the
  reference view. **Revert form** discards local form edits and reloads the
  server read-back; **Resync** is shown after a timeout or validation error.

Profiles are the source of truth for camera settings and survive restart and
camera reconnect with precedence `active -> last_good -> configs/default.yaml`.
`configs/` stays read-only in the container. To reset a bad profile, use
**Pulihkan last_good** or remove/restore files under `data/camera/` while the
container is stopped, then restart. The Capture photo button remains in the
Dashboard feed header and saves clean full-resolution PNGs to `data/captures/`.
See [docs/architecture/README.md](docs/architecture/README.md) for the settings
mailbox and API contract.

## Repository structure

```text
.
├── README.md                    # project overview and documentation entry point
├── configs/
│   └── default.yaml             # camera, pipeline, RT, HMI, and data settings
├── data/                        # runtime data: logs, snapshots, captures, calibration, models (not committed)
├── docker/                      # entrypoint, runtime supervisor, dev supervisor
├── docs/
│   ├── README.md                # documentation index, reading order, sync rules
│   ├── architecture/
│   │   └── README.md            # processes, threads, shared memory, fail-safe, topology
│   ├── tech-stack/
│   │   └── README.md            # hardware, versions, libraries, build stages
│   ├── flows/
│   │   ├── README.md            # flow folder index
│   │   ├── runtime.md           # technical and end-to-end runtime flow with Mermaid
│   │   └── development.md       # Python-to-C++ history, phase gates, current status
│   └── guides/
│       ├── README.md            # guide folder index
│       ├── usage.md             # install, run, configure, tune, move, test, troubleshoot
│       └── training.md          # S5 calibration and optional S8 YOLO OBB workflow
├── docker-compose.yml           # runtime service, host network, volumes, health check
├── docker-compose.dev.yml       # source mounts, watch, dev entrypoint
├── Dockerfile                   # multi-stage base, cpp-build, dev, runtime images
├── native/
│   ├── CMakeLists.txt           # C++17 targets: pallet_core, rt_core, probe, native_tests
│   ├── include/                 # contracts, config, camera, detect, geometry, logging, shared memory
│   ├── src/                     # C++ runtime and library implementation
│   └── tests/                   # native gtest: contract, decision, geometry
├── scripts/
│   ├── build.sh                 # docker compose build
│   ├── export_image.sh          # gzip tar export with checksum
│   ├── load_image.sh            # load portable tar
│   ├── run.sh                   # start stack and wait for health
│   ├── host_net_tuning.sh       # camera NIC and host tuning
│   ├── cam_jitter.py            # camera link jitter and R0 gate
│   └── soak_test.py             # long-run monitor, periodic settings apply, fault injection
├── src/pallet_tilt/             # Python reference: camera, geometry, decision, RT app, HMI, settings, profiles
│   └── web/                     # index.html, app.css, app.js local dashboard and Settings assets
├── tests/                       # Python tests for config, geometry, contract, settings, profiles, HMI, RT, soak
├── tools/                       # camera node probe and developer utilities
├── spikes/                      # exploratory probes and measurements; not part of runtime
└── requirements.lock.txt        # pinned runtime Python dependencies
```

`data/`, `*.tar.gz`, and local `.env` are deployment artifacts and are not
meant to be committed. `spikes/` records exploratory work and does not define
the runtime contract.

## How to read the documentation

Start at [docs/README.md](docs/README.md), then follow the path that matches
your task:

| If you need to... | Read |
|---|---|
| Understand the design, process model, and `FrameResult v1` contract | [docs/architecture/README.md](docs/architecture/README.md) |
| Check versions, libraries, hardware, and image stages | [docs/tech-stack/README.md](docs/tech-stack/README.md) |
| See the runtime data path and end-to-end frame flow | [docs/flows/README.md](docs/flows/README.md) and [docs/flows/runtime.md](docs/flows/runtime.md) |
| See why the RT path moved from Python to C++ and which gates passed | [docs/flows/development.md](docs/flows/development.md) |
| Install, run, probe, tune the host, or move the stack offline | [docs/guides/usage.md](docs/guides/usage.md) |
| Calibrate geometry or prepare data for optional YOLO OBB training | [docs/guides/training.md](docs/guides/training.md) |

Every documentation folder has a README that explains its scope. Commands
belong in the usage guide; the same detailed table is not copied into multiple
files. When behavior, configuration, endpoints, dependencies, phases, or
training rules change, update the canonical document and the root summary
together. The sync table is maintained in [docs/README.md](docs/README.md).
