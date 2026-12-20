#!/usr/bin/env bash
set -euo pipefail

log() { echo "[entrypoint] $*"; }

normalize_mac() {
  # "00:E0:4C:68:12:97" atau "00-E0-4C-68-12-97" -> "00e04c681297"
  tr -d ':-' | tr '[:upper:]' '[:lower:]'
}

list_interfaces() {
  for d in /sys/class/net/*; do
    name=$(basename "$d")
    [ "$name" = "lo" ] && continue
    mac=$(cat "$d/address" 2>/dev/null || echo "?")
    state=$(cat "$d/operstate" 2>/dev/null || echo "?")
    log "  $name mac=$mac state=$state"
  done
}

# Return 0 bila interface sudah punya IPv4 pada subnet yang sama dengan cidr.
has_camera_subnet_address() {
  local iface="$1"
  local cidr="$2"
  python3 - "$iface" "$cidr" <<'PY'
import ipaddress
import subprocess
import sys

iface, cidr = sys.argv[1], sys.argv[2]
try:
    target = ipaddress.ip_interface(cidr).network
except ValueError:
    sys.exit(2)

out = subprocess.run(
    ["ip", "-4", "-o", "addr", "show", "dev", iface],
    capture_output=True,
    text=True,
    check=False,
).stdout
for line in out.splitlines():
    for tok in line.split():
        if "/" not in tok:
            continue
        try:
            addr = ipaddress.ip_interface(tok)
        except ValueError:
            continue
        if addr.version == 4 and addr.network == target:
            sys.exit(0)
sys.exit(1)
PY
}

if [ "${CAMERA_AUTO_NET:-1}" = "0" ]; then
  log "CAMERA_AUTO_NET=0: lewati setup jaringan kamera"
  exec "$@"
fi

CAMERA_SUBNET_IP="${CAMERA_SUBNET_IP:-172.16.2.10/24}"
CAMERA_IFACE_MAC="${CAMERA_IFACE_MAC:-}"

if [ -z "$CAMERA_IFACE_MAC" ]; then
  log "CAMERA_IFACE_MAC kosong; daftar interface:"
  list_interfaces
  log "lewati setup jaringan kamera"
  exec "$@"
fi

WANT_NORM=$(printf '%s' "$CAMERA_IFACE_MAC" | normalize_mac)
IFACE=""
for d in /sys/class/net/*; do
  name=$(basename "$d")
  [ "$name" = "lo" ] && continue
  mac=$(cat "$d/address" 2>/dev/null || true)
  [ -z "$mac" ] && continue
  mac_norm=$(printf '%s' "$mac" | normalize_mac)
  if [ "$mac_norm" = "$WANT_NORM" ]; then
    IFACE="$name"
    break
  fi
done

if [ -z "$IFACE" ]; then
  log "tidak ada interface dengan MAC $CAMERA_IFACE_MAC; daftar interface:"
  list_interfaces
  log "lewati setup jaringan kamera"
  exec "$@"
fi

log "interface kamera: $IFACE (MAC $CAMERA_IFACE_MAC), alamat yang diminta: $CAMERA_SUBNET_IP"
if has_camera_subnet_address "$IFACE" "$CAMERA_SUBNET_IP"; then
  log "alamat subnet kamera sudah ada di $IFACE; tidak diubah"
else
  if ip addr add "$CAMERA_SUBNET_IP" dev "$IFACE"; then
    log "alamat $CAMERA_SUBNET_IP ditambahkan ke $IFACE"
  else
    log "gagal menambahkan $CAMERA_SUBNET_IP ke $IFACE; lanjut tanpa alias"
  fi
fi

exec "$@"
