# Tech Stack

This folder lists the hardware, runtime, libraries, and development tools used
by the project, with the version source for each entry. Versions pinned in the
repository are the target for a reproducible image; host versions are measured
on the reference NUC11PAH deployment.

## Hardware and operating system

| Item | Value | Source or notes |
|---|---|---|
| Camera | Basler `acA1920-40gc` | GigE Vision; 1920x1200 BayerRG8; camera IP `172.16.2.51` in the reference setup |
| Host | NUC11PAH, Core i7, 16 GB RAM | Reference deployment; host OS is Ubuntu only |
| Camera NIC | Intel i225-V, `enp88s0` | Dedicated camera link; MAC `88:ae:dd:02:d1:a8` on the NUC |
| LAN NIC | Wi-Fi `wlo1` | HMI, LAN, SSH; keeps camera traffic separate |
| Host OS | Ubuntu 24.04 LTS amd64 | Only supported target; Windows 11 plus Docker Desktop was dropped on 2026-12-21 |
| Container engine | Docker Engine 29.10.2, Compose v5.8.1 | Measured on the NUC; Docker Desktop is not used |
| Kernel | 6.11.0-17-generic on the validation NUC | Standard kernel; optional RT kernel belongs to R4 |
| Host kernel settings | `isolcpus=domain,managed_irq,2,3,6,7`, `nohz_full=2,3,6,7`, `rcu_nocbs=2,3,6,7`, `irqaffinity=0,1` | Applied through GRUB on the validation NUC; `/sys/devices/system/cpu/isolated` showed `2-3,6-7` |

The host tuning script targets MTU 9014, RX ring 4096, coalescing
`rx-usecs=62`, `net.core.rmem_max=4096000`, and the `performance` CPU governor.
These settings were verified on the NUC; reapply them after a reboot with
`scripts/host_net_tuning.sh --apply` because they are not all persistent.

## Container build stages

`Dockerfile` uses four stages:

| Stage | Base | Purpose |
|---|---|---|
| `base` | `python:3.11-slim` | Runtime Python base; installs `iproute2` and `ethtool`; installs `requirements.lock.txt` |
| `cpp-build` | `base` | Installs build-essential, CMake, Ninja, pkg-config, curl, OpenCV dev, yaml-cpp, gtest, nlohmann-json, and pylon SDK 7.5.0.15658; runs sanitizer gtest; builds release `rt_core` and `probe`; prepares minimal pylon runtime |
| `dev` | `cpp-build` | Adds pytest/httpx, Python source, tests, scripts, Docker scripts, native source; used by Compose dev mode |
| `runtime` | `base` | Minimal runtime: OpenCV runtime libraries, yaml-cpp, libusb, libxml2, pylon runtime, `/app/bin/rt-core`, `/app/bin/probe`, Python source, configs, scripts, Docker scripts |

The runtime image labels record `pylon.version="7.5.0.15658"`,
`opencv.version="4.10.0+dfsg-5"`, and `rtcore.binary="/app/bin/rt-core"`.
The exported portable archive was measured at 379 MB in the S6 check; see
[guides/usage.md](../guides/usage.md#portable-move-to-a-clean-pc).

## Python stack

Versions come from `requirements.lock.txt` and `requirements-dev.txt`:

| Package | Version | Role |
|---|---|---|
| Python | 3.11 (container base) | Runtime for the reference RT process, CLI, and HMI |
| `pypylon` | 26.10 | Python camera access and probe |
| `numpy` | 2.4.6 | Array and geometry math |
| `opencv-python-headless` | 5.1.0.95 | Image processing in the Python reference path |
| `PyYAML` | 6.0.5 | Configuration loader |
| `fastapi` | 0.133.1 | HMI API and static page |
| `uvicorn` | 0.54.0 | ASGI server for the HMI |
| `pydantic` | 2.14.1 | FastAPI dependency and model support |
| `websockets` | 15.0.1 | WebSocket stack for the HMI pull stream |
| `pytest` | 9.2.0 | Test runner (dev image only) |
| `httpx` | 0.28.1 | HTTP test client (dev image only) |

The Python reference uses the OpenCV Python build `5.1.0.95`; the C++ runtime
links the Ubuntu OpenCV 4.10 libraries. Geometry golden tests compare the
classification behavior on synthetic cases, and the shared `FrameResult v1`
contract keeps the two paths interoperable.

## C++ stack

| Item | Value | Role |
|---|---|---|
| Language | C++17 | `rt-core`, `probe`, native tests |
| Build | CMake >= 3.20, Ninja | `native/CMakeLists.txt` |
| OpenCV | Ubuntu dev package, runtime label `4.10.0+dfsg-5` | Core, imgproc, imgcodecs in `pallet_core` and `rt_core` |
| yaml-cpp | Ubuntu `libyaml-cpp-dev` / runtime `libyaml-cpp0.8` | YAML configuration |
| nlohmann-json | `nlohmann-json3-dev` | JSONL logging and fault control files |
| GoogleTest | `libgtest-dev` | Native unit tests |
| pylon SDK | Basler pylon 7.5.0.15658 | C++ camera access and GigE transport layer |
| Threads | POSIX threads, `std::thread`, `cv::setNumThreads(1)` | Threaded RT process |

`native/CMakeLists.txt` defines a static `pallet_core` library, the `rt_core`
and `probe` executables when pylon is found, and `native_tests`. The
`cpp-build` stage configures ASan and UBSan for tests and runs `ctest` with
`ASAN_OPTIONS=detect_leaks=1` and `UBSAN_OPTIONS=halt_on_error=1`.

## Runtime and interoperability

| Layer | Choice | Notes |
|---|---|---|
| Camera transport | GigE Vision through pylon | Host networking is required in Docker; bridge networking cannot discover the GVCP camera |
| In-process handoff | Bounded SPSC ring | Frame views point to preallocated capture slots; `ring_depth` default 2 |
| Process handoff | POSIX shared memory | `/dev/shm/pallet_tilt_result` (PTLT), `/dev/shm/pallet_tilt_preview` (PTPV), and `/dev/shm/pallet_tilt_capture` (PTCP) |
| HMI transport | HTTP plus WebSocket pull and MJPEG | FastAPI/uvicorn; pull loop around 15 Hz; no X11 needed |
| Persistence | JSONL plus PNG files | `data/logs/detections.jsonl`, full-resolution snapshots for NG and FAILSAFE, and clean captures in `data/captures/` |
| Fault injection | JSON control file | `RT_FAULT_CONTROL_FILE`; used by `scripts/soak_test.py` |
| Packaging | Docker multi-stage image and gzip tar | `scripts/build.sh`, `scripts/export_image.sh`, `scripts/load_image.sh`, `scripts/run.sh` |
| Host tooling | Bash, ethtool, iproute2, Python scripts | Network tuning, jitter measurement, soak and fault runner |

## Not in the stack yet

- Modbus TCP client and PLC trigger integration (S7, deferred).
- RT kernel and `cyclictest`/`rtla` validation on the production host (R4,
  optional; the current NUC uses standard kernel isolation settings).
- YOLO OBB training and inference dependencies, ONNX Runtime/OpenVINO sidecar,
  and a Compose `--profile yolo` (S8, optional). See
  [guides/training.md](../guides/training.md).
- Real calibration files and final `max_tilt_deg` / `max_offset_px` thresholds
  (S5). The current values (1.0 deg, 20 px) are provisional.
- Central database, authentication, or multi-camera orchestration. Runtime
  state is local files and shared memory; the HMI is a single-worker FastAPI
  process behind the deployment network boundary.

## Why these choices

- Python first gave a testable reference for configuration, geometry, logging,
  and HMI, with short iteration cycles.
- C++ `rt-core` was extracted after latency measurement showed the Python path
  was sensitive to host contention. The contract and golden tests were frozen
  before the port so both implementations could be compared.
- Classical OpenCV geometry was chosen first because no labeled pallet dataset
  existed and the synthetic spike showed the measurement principle. ML remains
  advisory and optional.
- Docker plus host networking keeps camera transport and pylon runtime isolated
  from host installation while preserving GigE discovery and the camera subnet.
- Ubuntu 24.04 LTS is the only supported target, so the documentation and
  validation path follow one operating system.
