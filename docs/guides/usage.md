# Usage Guide

This guide covers installing and operating the stack on the supported target,
probing the camera, changing configuration, tuning the reference NUC host,
moving the image offline, running checks, and troubleshooting. Design
background is in [../architecture/README.md](../architecture/README.md); the
runtime sequence is in [../flows/runtime.md](../flows/runtime.md).

## Supported target and prerequisites

- Ubuntu 24.04 LTS amd64 is the only supported target. Windows 11 with Docker
  Desktop or WSL2 is not supported; that target was dropped on 2026-12-21.
- Docker Engine and Compose v2 are required. Docker Desktop is not used on
  Linux.
- `git`, `curl`, and a user in the `docker` group.
- A Basler `acA1920-40gc` camera on a dedicated Gigabit Ethernet port, with
  static camera address `172.16.2.51/24`. The host side uses a camera-subnet
  alias `172.16.2.10/24`.
- A separate LAN interface for HMI, SSH, and other traffic. On the reference
  NUC, the camera NIC is `enp88s0` (MAC `88:ae:dd:02:d1:a8`) and the LAN NIC is
  Wi-Fi `wlo1` at `192.168.1.8/24`. Do not put camera traffic and LAN traffic on
  the same bridge or the same NIC.

Install Docker Engine on Ubuntu 24.04:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"
sudo systemctl enable --now docker
```

Log out and back in after adding the user to the `docker` group.

## Get the repository and configure `.env`

```bash
git clone https://github.com/avivsabilal29/pallet-tilt-detection.git
cd pallet-tilt-detection
```

Create a local `.env` next to `docker-compose.yml`. The file is ignored by
git. Values in angle brackets are site-specific; the values shown for the
reference NUC are examples, not automatic discovery.

```dotenv
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8
APP_PORT=8080
PALLET_CAM_PACKET_SIZE=4096
```

Meaning of the Compose environment variables:

| Variable | Default | Effect |
|---|---|---|
| `CAMERA_IFACE_MAC` | laptop dongle MAC `00:e0:4c:68:12:97` in the repository default | Selects the camera NIC by MAC and adds the subnet alias |
| `APP_PORT` | `8080` | HMI uvicorn port and health-check port; also affects the URL |
| `PALLET_CAM_PACKET_SIZE` | `1476` | `GevSCPSPacketSize` requested by the C++ camera path; set `4096` on the reference NUC |
| `CAMERA_AUTO_NET` | `1` | Set `0` to skip all host network setup in the entrypoint |
| `CAMERA_SUBNET_IP` | `172.16.2.10/24` | Host alias added to the camera NIC when missing |
| `CPUSET` | `0-3` | Compose CPU set for the container |
| `RT_CPU_CAPTURE` | `2` | Capture thread CPU for `rt-core` and Python reference |
| `RT_CPU_GEOMETRY` | `3` | Geometry thread CPU for `rt-core` and Python reference |
| `HMI_CPU` | `0-1` | CPU set used for the uvicorn process |
| `APP_CONFIG` | `/app/configs/default.yaml` | Runtime YAML configuration path |
| `RT_FAULT_CONTROL_FILE` | empty | Optional fault-control JSON path passed to `rt-core` |
| `PALLET_SHM_RESULT` | `/dev/shm/pallet_tilt_result` | Shared result file path; must match between RT and HMI |
| `PALLET_SHM_PREVIEW` | `/dev/shm/pallet_tilt_preview` | Shared preview file path; must match between RT and HMI |
| `PALLET_SHM_CAPTURE` | `/dev/shm/pallet_tilt_capture` | Shared capture request/ack path; must match between RT and HMI |

The fallback values in the repository are for development; always set
`CAMERA_IFACE_MAC` and the packet size appropriate for the target NIC.

## Build, run, and inspect

```bash
scripts/build.sh          # docker compose build of the runtime target
scripts/run.sh            # docker compose up -d and wait for /health + Docker health
```

`scripts/run.sh` polls `http://127.0.0.1:${APP_PORT}/health` and the Docker
health status for up to 60 seconds, then prints `docker compose ps` and the
health JSON. On failure it exits non-zero and prints the command to inspect
logs.

Useful commands:

```bash
docker compose ps
docker compose logs -f --tail=100 pallet-tilt
docker inspect --format '{{.State.Health.Status}}' pallet-tilt
curl -fsS "http://127.0.0.1:${APP_PORT:-8080}/health"
curl -fsS "http://127.0.0.1:${APP_PORT:-8080}/status"
docker compose down          # stops and removes the container; data/ remains
```

Compose reads `.env`, but `scripts/run.sh` uses its own shell environment for
the poll URL. If `.env` sets a non-default `APP_PORT`, pass the same value to
both commands:

```bash
APP_PORT=8088 scripts/run.sh
```

### Development mode

Use the dev override when changing Python or native code:

```bash
APP_PORT=8088 docker compose \
  -f docker-compose.yml \
  -f docker-compose.dev.yml \
  up --watch
```

The dev overlay bind-mounts `src/`, `tests/`, `docker/`, `scripts/`, `native/`,
`configs/`, and `data/`. `docker/dev.sh` builds the native code into `/app/build`
at startup, runs `uvicorn --reload` for the HMI, and restarts the RT process
after it exits but deliberately does not auto-reload it. `develop.watch`
rebuilds the image when `Dockerfile`, `requirements.lock.txt`, or
`requirements-dev.txt` changes. Restart the dev stack after native edits.
Development mode is for iteration; use the built runtime image for latency
gates because dev mode changes scheduling and reload behavior.

## HMI endpoints

Open `http://<host>:${APP_PORT}/` in a browser. The HMI is a dark local web
application with Dashboard, Logs, Settings, and About pages; assets are served
locally and no frontend build, CDN, or X11 server is required.

| Endpoint | Use |
|---|---|
| `/` | Local HTML shell for Dashboard, Logs, Settings, and About, loading `/assets/app.css` and `/assets/app.js` |
| `/assets/<path>` | Local CSS or JavaScript asset; traversal or non-asset extensions return 404 |
| `/ws` | WebSocket pull stream. The client requests frames; the server returns a 16-byte big-endian `seq` and `ts_ns` prefix plus JPEG bytes |
| `/mjpeg` | MJPEG fallback stream from the latest preview frame |
| `/status` | Current verdict, `tilt_deg`, `offset_px`, `fps`, `latency_ms`, `state`, counters, `seq`, and thresholds |
| `/health` | HTTP 200 when the RT heartbeat is alive and the frame is fresh; HTTP 503 otherwise |
| `/capture` | `POST` request for one full-resolution still image; returns the saved filename and `/captures/<filename>` URL |
| `/captures/<filename>` | Serves a saved capture PNG as an attachment for download |
| `/api/settings` | Schema, actual snapshot values, mode, generation, snapshot sequence, device identity, and active profile pointer; 503 when RT is unavailable |
| `/api/settings/apply` | Validated live/tuning apply through the settings mailbox; 200 on read-back match, 409 busy, 422 validation/rejection, 503 RT unavailable/restart, 504 timeout |
| `/api/settings/mode` | Switch between `live` and `tuning`; profile saving is disabled in `tuning` |
| `/api/profiles` | Saved profile revisions and active pointer |
| `/api/profiles/save` | Save current live read-back values as a profile revision |
| `/api/profiles/load` | Apply a selected revision in 4-entry chunks and move the active pointer after success |
| `/api/profiles/revert` | Restore the `last_good` pointer |
| `/api/events` | Bounded tail of the JSONL log (`limit` up to 500, `max_bytes` up to 1 MiB) |

The dashboard has a **Capture photo** button. A click sends `POST /capture`;
the HMI writes a request ID to `/dev/shm/pallet_tilt_capture`, the RT geometry
thread attaches that request to the next writer job, and the writer thread
encodes and saves a clean, full-resolution 1920x1200 PNG. The file is stored in
`/app/data/captures/` with a UTC timestamp filename such as
`capture_20261221_052102_364Z.png` and has no overlay. The button is disabled
while a request is in flight and re-enables after success, failure, or timeout.
A second concurrent request returns HTTP 409. The HMI never opens the camera.

Examples:

```bash
curl -s "http://192.168.1.8:8080/status" | python3 -m json.tool
curl -fsS "http://192.168.1.8:8080/health"
curl -fsS "http://127.0.0.1:8080/mjpeg" -o /tmp/stream.bin
curl -fsS -X POST "http://192.168.1.8:8080/capture"
curl -fsS -OJ "http://192.168.1.8:8080/captures/<filename>.png"
```

`/status` reports `state` values `RUNNING`, `DEGRADED`, or `NO_DATA`. A
`FAILSAFE` verdict and `DEGRADED` state mean a deadline overrun or stale camera
condition was active; see [../architecture/README.md](../architecture/README.md)
for the failure rules.

### Dashboard and camera Settings

The browser HMI has four sidebar pages:

- **Dashboard** — live camera preview from `/ws`, verdict card, tilt and offset
  values in pixels, thresholds from `/status`, trend chart, recent events from
  `/api/events`, system status, and the **Capture photo** button in the feed
  panel header.
- **Logs** — table of detection records from the bounded event tail.
- **Settings** — sticky live preview on the left and dynamic camera controls on
  the right, rendered from the schema and actual values returned by
  `GET /api/settings`. Default and Advanced tabs separate common image/color
  controls from auto functions, gamma, color matrices, and diagnostic fields.
  Read-only structural fields and tuning-only fields show their state; tuning
  fields are disabled in `live` mode.
- **About** — project and technology summary.

Live-safe default numeric controls debounce in the browser (220 ms), send up to
4 changes per batch to `POST /api/settings/apply`, and show `Applying` until the
RT ack arrives and a preview frame with a newer sequence number is observed.
Advanced or tuning changes require the explicit **Apply perubahan** button.
Validation or timeout errors show the message and a **Resync** button; **Revert
form** reloads the server read-back. When the RT snapshot is unavailable the
controls are read-only and endpoints return 503.

**Mode: Live** is the production mode. **Mode: Tuning** is a separate session
mode with a banner; auto functions become editable, while saving profiles is
disabled. In Tuning, **Auto Calibration** temporarily enables the camera auto
functions (`GainMinimum` profile and continuous auto exposure/gain/white
balance), waits for settling, turns auto off, and freezes the live-safe values
for the session. The UI then asks: "You used Auto Calibration. Do you want to
save this to the default profile?" Yes commits the read-back as a new `default`
revision via `POST /api/profiles/auto-calibrate` with `{"commit": true}`; No
leaves the values temporary for the Tuning session. Restarting `rt-core` or
changing the snapshot generation resets the
HMI to `live`.

The profile card saves current live read-back values under a profile id
(default `production`), loads a selected revision, and restores `last_good`.
Profiles are stored under `data/camera/` with `profiles/<id>/<revision>.yaml`,
`active.json`, and `audit.jsonl`; active profiles take precedence over
`last_good` and the base YAML on camera open and reconnect. `configs/` remains
read-only inside the container. The lens focus, aperture, iris, and zoom are
manual and are not camera nodes in this contract.

## Probe the camera without starting the service

The camera can be held by only one process at a time. Stop the running service
first, then probe with either the compiled binary or the Python probe:

```bash
docker compose stop pallet-tilt
docker compose run --rm pallet-tilt /app/bin/probe --quick
docker compose run --rm pallet-tilt python -m pallet_tilt.probe
docker compose start pallet-tilt
```

The C++ `probe --quick` lists camera model, IP, and serial number. The Python
probe without `--quick` grabs one frame and prints its shape, dtype, and mean
intensity. If no camera is found, check the subnet alias, the NIC link, and
camera power before assuming a driver problem.

## Configuration

The runtime loads `configs/default.yaml` unless `APP_CONFIG` points elsewhere.
The runtime Compose service mounts `./configs:/app/configs:ro`; edit the file on
the host and restart the container (`docker compose restart pallet-tilt`). The
dev service mounts `./configs` writable for iteration. Restart is required for
configuration changes; the HMI reload does not reload the RT process.

Configuration groups in `configs/default.yaml`:

| Group | Keys and current reference values |
|---|---|
| `camera` | `pixel_format: BayerRG8`, `fps_cap: 25`; trigger block (`mode: "Off"` for free-run, `source: Software`, `activation: RisingEdge`, `delay_us: 10`); commissioning block (`auto_target_value: 110`, exposure range `200..38000 us`, `gain_max: 360`, profile `GainMinimum`); runtime locks (`exposure_us: 38000.0`, `gain_raw: 238`, `white_balance: "Off"`) |
| `pipeline` | `roi_top: [0,0,1920,1200]`, `roi_side: [0,0,1920,1200]`, `max_tilt_deg: 1.0`, `max_offset_px: 20.0` |
| `rt` | `ring_depth: 2`, `deadline_ms: 40`, `cpu_capture: 2`, `cpu_geometry: 3`, `writer_queue_depth: 8`, `frame_timeout_ms: 2000` |
| `hmi` | `port: 8080`, `pull_interval_ms: 66`, `preview_size: [960, 600]`, `jpeg_quality: 80` |
| `data` | `dir: /app/data`, `log_file: logs/detections.jsonl`, `snapshot_dir: snapshots`, `capture_dir: captures`, `profile_dir: camera` |

Quote enum values such as `"On"` and `"Off"` in YAML; PyYAML 1.1 reads
unquoted `On`/`Off` as booleans and can fail trigger validation. The thresholds
`max_tilt_deg` and `max_offset_px` are provisional until S5 calibration on real
pallet data. Keep calibration and site-specific values in
`configs/` so a deployment can move without rebuilding. `TriggerMode Off`
currently selects free-run; hardware triggering and Modbus integration belong
to the deferred S7 phase.

## Host networking and camera subnet

Compose uses `network_mode: host`, so the container sees the host interfaces
and publishes the HMI on the host port. `docker/entrypoint.sh`:

1. Reads `CAMERA_IFACE_MAC` (colon, dash, and uppercase formats are normalized).
2. Finds the matching interface under `/sys/class/net`.
3. Adds `CAMERA_SUBNET_IP` when the interface has no IPv4 address in that
   subnet.
4. Leaves an existing subnet address unchanged and prints a diagnostic list of
   interfaces if the MAC is missing or unmatched.
5. Proceeds to the command even when the NIC or alias cannot be configured.

The entrypoint's alias is `172.16.2.10/24`; the camera is `172.16.2.51/24`.
No `NET_ADMIN` in the container or no matching NIC means startup continues
without the alias. Useful controls:

```bash
# skip all host network changes
CAMERA_AUTO_NET=0 docker compose up -d

# explicit restore of the alias
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8 docker compose up -d

# remove an alias added by the container
sudo ip addr del 172.16.2.10/24 dev enp88s0
```

The entrypoint adds the alias but does not persist it in NetworkManager; for a
dedicated camera NIC, a persistent profile or a startup hook is preferable for
unattended production boots. Do not confuse the i225 MAC with the development
dongle MAC (`00:e0:4c:68:12:97`).

## Reference NUC host tuning

The reference host is NUC11PAH with the camera on `enp88s0` (i225-V) and the
LAN on `wlo1`. Verify the camera NIC, link, and CPU topology before tuning:

```bash
ip -br link
ethtool enp88s0
lscpu -e
cat /sys/devices/system/cpu/cpu*/topology/thread_siblings_list
```

On the reference NUC the topology shows physical cores `(0,4)`, `(1,5)`,
`(2,6)`, `(3,7)`; capture and geometry use distinct physical cores 2 and 3,
while housekeeping and HMI use cores 0-1.
The RT frame timestamps use the host monotonic clock after frame retrieval;
PTP or `chrony` are separate host services and do not change that latency
contract.

Apply and verify host network settings:

```bash
sudo bash scripts/host_net_tuning.sh --iface enp88s0 --apply
bash scripts/host_net_tuning.sh --iface enp88s0 --check
```

The target values are MTU 9014, RX ring 4096, coalescing `rx-usecs=62`,
`net.core.rmem_max=4096000`, and the `performance` governor. The script prints
`SKIP` for unsupported knobs and exits non-zero on a failed check. This
configuration was measured on the NUC. Reapply it after a reboot: the alias,
governor, MTU, ring, and coalescing values have been observed to reset on boot;
the tuning script is the intended repeatable step.

### Packet size on the NUC i225

The Compose default is `1476`, suitable for a 1500-byte path. On the reference
NUC, the validated value is `4096` because the camera/frame path uses MTU 9014.
The R0 investigation found that jumbo `8984` failed on this i225 port: frame
rate dropped to roughly 6-7 fps with many `failed_grabs` and timeouts, and p99
reached hundreds of milliseconds; `8192`, `8960`, and `8972` also failed.
`4096` passed the 1800 s gate at 25 fps with zero host drops. Keep `4096` in
`.env` for the NUC until a new R0 measurement and a decision say otherwise.
Never set a packet size above the path MTU minus 28 bytes; a jumbo setting needs
every link and the camera to agree.

### Optional kernel isolation for the reference NUC

The standard NUC validation used this command-line addition:

```text
isolcpus=domain,managed_irq,2,3,6,7 nohz_full=2,3,6,7 rcu_nocbs=2,3,6,7 irqaffinity=0,1
```

Apply it in `/etc/default/grub` as part of `GRUB_CMDLINE_LINUX_DEFAULT`, run
`sudo update-grub`, reboot, and verify:

```bash
cat /proc/cmdline
cat /sys/devices/system/cpu/isolated
cat /sys/devices/system/cpu/nohz_full
```

On the NUC this showed isolated CPUs `2-3,6-7` and left cores 0-1 for
housekeeping. Disable `irqbalance` if it is installed so it does not move
interrupts back onto the isolated cores. The optional RT kernel and
`cyclictest` gate are R4 work; they are not required for the current runtime to
start, and a kernel change should be followed by the latency gate again.

## Data, logs, and shared memory

The Compose runtime service bind-mounts `./data:/app/data`. Paths inside the
container and default host locations:

| Item | Path |
|---|---|
| Detection JSONL | `/app/data/logs/detections.jsonl` |
| Full-resolution snapshots | `/app/data/snapshots/ng_<seq>_<UTC timestamp>.png` for NG and FAILSAFE |
| Full-resolution captures | `/app/data/captures/capture_<UTC timestamp>.png` from the HMI button or `POST /capture` |
| Preview JPEG shared memory | `/dev/shm/pallet_tilt_preview` (1 MiB payload slot) |
| Result and health shared memory | `/dev/shm/pallet_tilt_result` (176 bytes) |
| Capture request/ack shared memory | `/dev/shm/pallet_tilt_capture` (288 bytes) |
| Settings request/ack/snapshot shared memory | `/dev/shm/pallet_tilt_settings` (16384 bytes) |
| Camera profiles, active pointer, audit | `/app/data/camera/profiles/`, `/app/data/camera/active.json`, `/app/data/camera/audit.jsonl` |
| Configuration | `/app/configs/default.yaml` (read-only in the container) |

The C++ JSONL record includes timestamp, version, seq, capture/decision
timestamps, tilt, offsets, verdict, reason, reason text, latency, state,
exposure, gain, ROI, and snapshot path. The writer writes snapshots only for
NG and FAILSAFE verdicts; OK frames update the preview and JSONL. Do not use
the NG snapshot directory as a complete training dataset. Captures are
separate: they are clean full-frame PNGs for dataset work and are written only
when requested from the HMI.

## Tests and check tools

The runtime image contains no test dependencies. The dev image includes pytest
and httpx. Run the Python test suite in the dev service:

```bash
CAMERA_AUTO_NET=0 docker compose \
  -f docker-compose.yml \
  -f docker-compose.dev.yml \
  run --rm --no-deps pallet-tilt \
  python -m pytest tests
```

Tests that need the camera are skipped when none is present. The native
GoogleTest suite is built and executed with ASan and UBSan inside the
`cpp-build` stage of `scripts/build.sh`; the build fails if that sanitizer gate
fails. `native/CMakeLists.txt` also defines `native_tests`, `rt_core`, and
`probe` targets for development builds.

### Camera link jitter check

R0 gate command, with the camera available and the runtime container stopped
or running from a separate control container as appropriate:

```bash
docker compose run --rm --no-deps pallet-tilt \
  python scripts/cam_jitter.py \
  --seconds 1800 --warmup 6 \
  --packet-size 4096 --fps 25 --iface enp88s0 --gate
```

The gate expects at least 24.0 fps, interval p99 at most 60 ms, zero timeouts,
zero failed grabs, zero frame gaps, and zero host drops. Set the packet size to
the value validated for the target NIC; do not copy 8984 from the original
assumption.

### Soak and fault injection

`scripts/soak_test.py` monitors a live container and injects faults through the
JSON control file. It is a reliability tool for development and gate runs, not
part of normal production operation. Use a dedicated data directory and small
tmpfs for `disk_fill`; a large host volume makes the disk-full scenario
inconclusive.

```bash
docker exec -it pallet-tilt python -u scripts/soak_test.py \
  --config /app/data/r2-soak-config.yaml \
  --data-dir /app/data/r2-soak \
  --report-dir /app/data/r2-soak/reports \
  --hmi-url http://127.0.0.1:8080 \
  --faults cpu_stress,slow_hmi,camera_loss,camera_timeout,writer_stall,ml_dead \
  --fault-start-s 60 --fault-window-s 20 \
  --control-file /app/data/rt_fault.json \
  --rt-process-match rt-core \
  --duration-s 86400
```

Set `RT_FAULT_CONTROL_FILE=/app/data/rt_fault.json` in the container environment
and make sure the file exists before starting fault scenarios. Use
`--rt-process-match rt-core` for the C++ binary; the Python run matches
`pallet_tilt.rt_app`. `disk_fill` is usually run separately in a small tmpfs.
`ml_dead` is reported as `skipped_na` until the S8 sidecar exists. Read the
generated JSON and Markdown reports rather than treating console output as the
gate result.

For the dashboard/settings gate, enable periodic live-safe settings apply during
the soak. The runner fetches `GET /api/settings` once, alternates the selected
live-safe numeric fields within their schema min/max and increment, and posts
`POST /api/settings/apply` on the interval. The report includes a
**Settings apply berkala** section and a `settings_apply_ok` gate criterion
(applied > 0, zero rejected/failed/timeouts/catalog errors). Example 30-minute
gate command:

```bash
docker exec pallet-tilt sh -c 'python -u scripts/soak_test.py \
  --config /app/configs/default.yaml \
  --data-dir /app/data \
  --log-file /app/data/logs/detections.jsonl \
  --report-dir /app/data/f6-reports \
  --samples-jsonl /app/data/f6-reports/samples.jsonl \
  --hmi-url http://127.0.0.1:8080 \
  --duration-s 1800 \
  --sample-interval-s 5 \
  --faults ml_dead \
  --rt-process-match rt-core \
  --apply-interval-s 2 \
  --apply-start-s 5 \
  --apply-fields exposure_us,gain_raw'
```

The 24-hour duration criterion remains open until a full production soak is
run; a 30-minute run checks latency, counters, memory, and apply behavior in the
measured window while recording `duration_24h` as false. The 2026-12-21
30-minute NUC run did **not** pass the targeted latency/writer criteria:
p99.9 27.011 ms, max 30.264 ms, 74 `writer_dropped`, and 74 sequence gaps.
Apply was 880/880 successful and memory grew 7.875 MB, but live exposure/gain
changes on the empty scene created 1,832 NG snapshot records and roughly 2,355
new snapshot PNGs (~9 GB), saturating the writer. Treat it as a diagnostic run
and keep F6 open until a clean soak passes.

## Portable move to a clean PC

On a machine that already has the built runtime image:

```bash
scripts/build.sh
scripts/export_image.sh
```

The default export is `pallet-tilt-1.0.0.tar.gz` from `pallet-tilt:1.0.0`.
The S6 measurement on the clean NUC was **379 MB** with SHA-256
`3ff4fb33f2a7ddf4bf8cfea1e2a5c73482e83ca4ed01ebc4f26de57512f3b261`.
After the F4/F5 dashboard and settings work, the rebuilt image exported on
2026-12-21 measured **380 MB** with SHA-256
`b51175449f0453bb12d3acd08b60538f73dfb2bc3030119bed0293af4e71fe3b`; the NUC
container was recreated from that loaded image. A rebuilt image will have a
different hash; verify the archive before moving:

```bash
gzip -t pallet-tilt-1.0.0.tar.gz
sha256sum pallet-tilt-1.0.0.tar.gz
```

Copy the repository folder without `.venv`, `data/`, `spikes/`, and local
`*.tar.gz` artifacts, plus the image tar, to the target PC. On the clean target:

```bash
cat > .env <<'ENV'
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8
APP_PORT=8080
PALLET_CAM_PACKET_SIZE=4096
ENV
mkdir -p data
scripts/load_image.sh ./pallet-tilt-1.0.0.tar.gz
scripts/run.sh --no-build
```

The loaded `pallet-tilt:1.0.0` image satisfies the Compose `image:` entry and
`scripts/run.sh --no-build` starts it without a registry or internet access.
Create `data/` on the target before startup; carry calibration or model files
there when S5/S8 exist. Measured on the clean NUC: `docker load` 18 s,
`scripts/run.sh` including Docker health 6 s, total 24 s from the tar. The
target still needs the camera subnet alias, correct `CAMERA_IFACE_MAC`, and the
camera physically connected; the offline tar only supplies the software image.

## Optional remote access at the host level

Remote access is a host configuration, not part of the application image. If
the deployment needs SSH from outside its LAN, install Tailscale on the Ubuntu
host with its official package and keep `tailscaled.service` enabled. A
systemd drop-in can make the daemon restart after a crash:

```ini
# /etc/systemd/system/tailscaled.service.d/10-auto-restart.conf
[Unit]
StartLimitIntervalSec=0

[Service]
Restart=always
RestartSec=3
```

Then reload systemd, call `tailscale up --hostname <node-name>`, and complete
browser authentication. Tailscale should use the LAN/Wi-Fi interface, not the
dedicated camera NIC. Do not install or restart network daemons during a
latency soak or a gate run; schedule remote-access changes outside those
measurements.

## Troubleshooting

| Symptom | Checks and action |
|---|---|
| Camera not enumerated | Check `ip -br addr` for `172.16.2.10/24` on the camera NIC, `ethtool enp88s0` for `Link detected: yes`, camera power, and that the service uses `network_mode: host`. Bridge networking cannot discover GVCP; `PALLET_CAM_PACKET_SIZE` must fit the path MTU |
| Entrypoint reports no matching MAC | Compare the printed interface list with `ip -br link`, update `CAMERA_IFACE_MAC`, and retry. The NUC value is `88:ae:dd:02:d1:a8`; the laptop dongle is different |
| Port 8080 already in use | Set `APP_PORT=8088` (or another free port) in `.env` and use the same port in the URL and health check |
| `/health` returns 503 | Read `docker compose logs --tail=100 pallet-tilt`. Check that the RT process is alive, the frame is fresh, the camera is enumerated, and the packet size is valid. `/status` may show `DEGRADED` or `NO_DATA` |
| Health check fails after start | Confirm Docker health and HTTP endpoint; `scripts/run.sh` reports the last health status and points to logs |
| Stale camera subnet alias | Remove with `sudo ip addr del 172.16.2.10/24 dev enp88s0`; restarting the service adds it again when `CAMERA_AUTO_NET=1` |
| Host tuning resets after reboot | Re-run `scripts/host_net_tuning.sh --iface enp88s0 --apply`; verify with `--check`. Kernel isolation in GRUB persists separately |
| Archive fails to load | Run `gzip -t` on the tar, then `docker load -i`; confirm the image tag matches the Compose `image:` entry and that `docker compose up -d` does not attempt a rebuild |
| Need to stop or clean up | `docker compose down` stops and removes the container; bind-mounted `data/` remains on the host. Do not delete the archive or data directory until the evidence is saved |
| Remote access unavailable | Check `systemctl status tailscaled` and `tailscale status` on both nodes; this is host configuration and does not affect the camera container |
