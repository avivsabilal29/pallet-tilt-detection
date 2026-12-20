# Pallet Tilt Detection

Industrial camera pipeline for pallet stack alignment and tilt checks: Basler
`acA1920-40gc` GigE camera, Pylon/GigE Vision acquisition, OpenCV geometry, and
a FastAPI HMI served over HTTP. The runtime image contains the C++ `rt-core`
plus the Python HMI, and runs with host networking so the camera and LAN share
the host network namespace.

## Prerequisites (target PC)

- Ubuntu 24.04 LTS amd64 (validated target) with Docker Engine and Compose v2
- `curl` and `git`
- Camera on a dedicated Gigabit Ethernet port, static camera address
  `172.16.2.51/24` (host alias `172.16.2.10/24`)
- Wi-Fi or another NIC for the LAN/HMI; do not put the camera stream and LAN
  traffic on the same bridge
- For the NUC11PAH: camera NIC `enp88s0`, MAC `88:ae:dd:02:d1:a8`

Install Docker Engine on Ubuntu 24.04 (Docker Desktop is not used on Linux):

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"
sudo systemctl enable --now docker
```

Log out and back in after adding the user to the `docker` group.

## Run from source (development host)

```bash
git clone https://github.com/avivsabilal29/pallet-tilt-detection.git
cd pallet-tilt-detection
```

Create a local `.env` next to `docker-compose.yml` on the target (ignored by git)
so plain `docker compose up -d` uses the right NIC:

```dotenv
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8
APP_PORT=8080
```

Then:

```bash
scripts/build.sh          # docker compose build (runtime target)
scripts/run.sh            # docker compose up -d + wait for /health
```

On a clean target without `.env`, set `CAMERA_IFACE_MAC` in the environment
before running Compose; the laptop development dongle MAC
`00:e0:4c:68:12:97` is only the fallback default.

Open `http://127.0.0.1:8080/` for the HMI. Useful endpoints:

- `/health` returns 200 when the RT process is alive and a fresh frame is available
- `/status` returns the current tilt, offset, verdict, fps, latency counters
- `/ws` WebSocket pull stream of latest preview frames
- `/mjpeg` MJPEG fallback stream

Probe the camera without starting the service (stop the service first if the
camera is already held by `rt-core`):

```bash
docker compose stop pallet-tilt
docker compose run --rm pallet-tilt /app/bin/probe --quick
docker compose run --rm pallet-tilt python -m pallet_tilt.probe
docker compose start pallet-tilt
```

The Python probe with no `--quick` grabs one 1920x1200 frame and prints its
dtype and mean intensity.

## Portable move to a clean PC (offline tar)

On the machine that already has the built runtime image:

```bash
scripts/build.sh
scripts/export_image.sh            # writes pallet-tilt-1.0.0.tar.gz
```

The measured archive from the R3 runtime image (`rtcore.binary=/app/bin/rt-core`,
`pylon.version=7.5.0.15658`) is **379 MB** with
sha256 `3ff4fb33f2a7ddf4bf8cfea1e2a5c73482e83ca4ed01ebc4f26de57512f3b261`.

Copy the repository folder (without `.venv`, `data/`, `spikes/`, or local
`*.tar.gz`) and `pallet-tilt-1.0.0.tar.gz` to the target PC. On a clean target:

```bash
cat > .env <<'ENV'
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8
APP_PORT=8080
ENV
scripts/load_image.sh ./pallet-tilt-1.0.0.tar.gz
scripts/run.sh
```

`docker load` must be followed by `docker compose up -d` without a rebuild; the
loaded `pallet-tilt:1.0.0` image satisfies the Compose `image:` entry. The
target does not need a registry or internet access for the runtime image.
Measured on the clean NUC11PAH target: `docker load` 18 s, `scripts/run.sh`
(including Docker health) 6 s, total 24 s from the tar.

## Host networking and camera subnet

The container uses `network_mode: host`. `docker/entrypoint.sh` finds the NIC
by `CAMERA_IFACE_MAC` (colon, dash, and uppercase input are normalized) and
adds `CAMERA_SUBNET_IP=172.16.2.10/24` only when the interface has no IPv4
address in that subnet yet. It is idempotent and never blocks startup when the
NIC is missing or `NET_ADMIN` is unavailable.

Useful switches:

```bash
# skip all host network changes
CAMERA_AUTO_NET=0 docker compose up -d

# restore the default camera subnet address explicitly
CAMERA_IFACE_MAC=88:ae:dd:02:d1:a8 docker compose up -d
```

Remove the alias added by the container when it is no longer needed:

```bash
sudo ip addr del 172.16.2.10/24 dev enp88s0
```

If the entrypoint reports that no interface matches the MAC, it prints all
interfaces with their MAC and operstate. Compare that list to
`ip -br link` and update `CAMERA_IFACE_MAC` (the laptop development dongle is
`00:e0:4c:68:12:97`, not the NUC).

## NUC11PAH host settings (Ubuntu)

- Dedicated camera NIC: Intel i225-V (`enp88s0`), 1000/2500 Mb/s link; Wi-Fi
  (`wlo1`) carries LAN/HMI/SSH traffic.
- Core assignment: HMI on cores `0-1`, RT capture/geometry on physical cores
  `2-3` (`RT_CPU_CAPTURE=2`, `RT_CPU_GEOMETRY=3`), verify distinct physical
  cores with `lscpu -e` and
  `cat /sys/devices/system/cpu/cpu*/topology/thread_siblings_list`.
- Host link tuning (Run from the repo root, as root):

  ```bash
  sudo bash scripts/host_net_tuning.sh --iface enp88s0 --apply
  sudo bash scripts/host_net_tuning.sh --iface enp88s0 --check
  ```

  The tuning script sets MTU 9014, RX ring 4096, coalescing `rx-usecs=62`,
  `net.core.rmem_max=4096000`, and the `performance` CPU governor where the
  driver supports each knob. Unsupported knobs are reported as `SKIP`.
- For packet size 8984 the camera and NIC must both use MTU 9014; if jumbo
  frames are not configured end to end, keep the camera packet size at 1500.
  See `scripts/cam_jitter.py --seconds 1800 --packet-size 8984 --gate` for the
  R0 jitter gate.
- Kernel isolation (optional for R4, after the functional gate): add
  `isolcpus=managed_irq,2,3 nohz_full=2,3 rcu_nocbs=2,3 irqaffinity=0,1` to
  `GRUB_CMDLINE_LINUX_DEFAULT`, run `sudo update-grub`, disable `irqbalance`,
  and verify `/proc/cmdline` and
  `/sys/devices/system/cpu/isolated` after reboot. Keep the camera IRQ and
  housekeeping work on cores 0-1.
- `chrony`/PTP: camera timestamps use the host clock; run `ptp4l`/`phc2sys`
  on the host if hardware timestamping is required.

## Commissioning values and config

`configs/default.yaml` records the commissioning result from the development
camera: auto target `110`, exposure range `200..38000 us`, gain limit `360`,
profile `GainMinimum`; runtime locks are exposure `38000 us`, gain `238`, white
balance `Off`. The geometry thresholds (`max_tilt_deg: 1.0`,
`max_offset_px: 20.0`) are provisional until real pallet data calibration (S5).
Keep runtime calibration values in `configs/` so a deployment moves without a
rebuild.

## Target OS

Ubuntu 24.04 LTS native is the only supported target. Windows 11 with Docker
Desktop/WSL2 (mirrored networking) is not a target (decision 2026-12-21); no
Windows validation or host-networking notes apply.

## Troubleshooting

- Camera not enumerated: check `ip -br addr` for `172.16.2.10/24` on the camera
  NIC, `ethtool enp88s0` for `Link detected: yes`, camera power, and that the
  container has `network_mode: host`. Bridge networking cannot see GVCP
  broadcasts.
- `CAMERA_IFACE_MAC` mismatch: inspect the interface list printed by the
  entrypoint and update the environment; the i225 MAC on this NUC is
  `88:ae:dd:02:d1:a8`.
- Port 8080 already in use: set `APP_PORT=8088` (or another free port) for both
  the container environment and the URL you open.
- Archive verification: `gzip -t pallet-tilt-1.0.0.tar.gz`, then `docker load -i`.
- Remove a stale alias: `sudo ip addr del 172.16.2.10/24 dev enp88s0`.
- Stop and remove containers: `docker compose down` (data in `data/` stays on
  the bind mount).
