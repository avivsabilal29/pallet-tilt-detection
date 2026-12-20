#!/usr/bin/env bash
# R0 host network tuning for the Basler GigE camera link.
#
# Usage:
#   scripts/host_net_tuning.sh --iface <name> --check
#   sudo scripts/host_net_tuning.sh --iface <name> --apply
#   scripts/host_net_tuning.sh --iface-mac 00:e0:4c:68:12:97 --check
#
# Target: MTU 9014, RX ring 4096, coalescing 62 us (uji 0 terpisah),
#         net.core.rmem_max 4096000, CPU governor performance.
#
# The script skips knobs that are unsupported by the NIC/driver (marked SKIP)
# and exits non-zero when any check FAILs.

set -euo pipefail

ACTION="check"
IFACE="${CAMERA_IFACE:-}"
IFACE_MAC="${CAMERA_IFACE_MAC:-}"
TARGET_MTU=9014
TARGET_RX_RING=4096
TARGET_COALESCE=62
TARGET_RMEM_MAX=4096000
TARGET_GOVERNOR="performance"

usage() {
  cat <<'EOF'
Usage: host_net_tuning.sh [options]

Options:
  --check                 tampilkan status sekarang versus target (default)
  --apply                 terapkan target (butuh root)
  --iface NAME            interface kamera (mis. enx00e04c681297, enp86s0)
  --iface-mac MAC         cari interface lewat MAC (atau env CAMERA_IFACE_MAC)
  --mtu N                 target MTU (default 9014)
  --rx-ring N             target RX ring (default 4096)
  --coalesce-usecs N      target rx-usecs (default 62; pakai 0 untuk uji tanpa coalescing)
  --rmem-max N            target net.core.rmem_max (default 4096000)
  --governor NAME         target CPU governor (default performance)
  -h, --help              tampilkan bantuan
EOF
}

log() { echo "[host_net] $*"; }

normalize_mac() { tr -d ':-' | tr '[:upper:]' '[:lower:]'; }

list_ifaces() {
  for d in /sys/class/net/*; do
    n=$(basename "$d")
    [ "$n" = "lo" ] && continue
    m=$(cat "$d/address" 2>/dev/null || echo "?")
    st=$(cat "$d/operstate" 2>/dev/null || echo "?")
    mt=$(cat "$d/mtu" 2>/dev/null || echo "?")
    log "  $n mac=$m state=$st mtu=$mt"
  done
}

while [ $# -gt 0 ]; do
  case "$1" in
    --check) ACTION=check; shift ;;
    --apply) ACTION=apply; shift ;;
    --iface) IFACE="${2:?}"; shift 2 ;;
    --iface-mac) IFACE_MAC="${2:?}"; shift 2 ;;
    --mtu) TARGET_MTU="${2:?}"; shift 2 ;;
    --rx-ring) TARGET_RX_RING="${2:?}"; shift 2 ;;
    --coalesce-usecs) TARGET_COALESCE="${2:?}"; shift 2 ;;
    --rmem-max) TARGET_RMEM_MAX="${2:?}"; shift 2 ;;
    --governor) TARGET_GOVERNOR="${2:?}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "host_net_tuning: argumen tidak dikenal: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# --- resolve interface -------------------------------------------------------
if [ -z "$IFACE" ]; then
  if [ -z "$IFACE_MAC" ]; then
    log "butuh --iface atau --iface-mac (env CAMERA_IFACE_MAC); daftar interface:"
    list_ifaces
    exit 2
  fi
  want=$(printf '%s' "$IFACE_MAC" | normalize_mac)
  for d in /sys/class/net/*; do
    n=$(basename "$d")
    [ "$n" = "lo" ] && continue
    m=$(cat "$d/address" 2>/dev/null || true)
    [ -z "$m" ] && continue
    if [ "$(printf '%s' "$m" | normalize_mac)" = "$want" ]; then
      IFACE="$n"
      break
    fi
  done
  if [ -z "$IFACE" ]; then
    log "tidak ada interface dengan MAC $IFACE_MAC; daftar interface:"
    list_ifaces
    exit 2
  fi
fi

if [ ! -d "/sys/class/net/$IFACE" ]; then
  log "interface '$IFACE' tidak ada; daftar interface:"
  list_ifaces
  exit 2
fi

MAC=$(cat "/sys/class/net/$IFACE/address" 2>/dev/null || echo "?")
log "interface=$IFACE mac=$MAC mode=$ACTION"

if [ "$ACTION" = "apply" ] && [ "$(id -u)" -ne 0 ]; then
  log "mode --apply butuh root (jalankan dengan sudo di host, atau container privileged --network host)"
  exit 1
fi

# --- readers -----------------------------------------------------------------
get_mtu() { cat "/sys/class/net/$IFACE/mtu"; }
get_rmem_max() { cat /proc/sys/net/core/rmem_max; }
get_governor() {
  if [ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor ]; then
    cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
  else
    echo "n/a"
  fi
}
get_rx_ring() {
  if ! command -v ethtool >/dev/null 2>&1; then echo "n/a"; return; fi
  ethtool -g "$IFACE" 2>/dev/null | awk '
    /Current hardware settings:/ { cur=1; next }
    cur && $1 == "RX:" { print $2; exit }
  '
}
get_coalesce() {
  if ! command -v ethtool >/dev/null 2>&1; then echo "n/a"; return; fi
  ethtool -c "$IFACE" 2>/dev/null | awk '$1 == "rx-usecs:" { print $2; exit }'
}

# --- writers -----------------------------------------------------------------
apply_mtu() {
  local cur target
  cur=$(get_mtu); target="$TARGET_MTU"
  if [ "$cur" = "$target" ]; then log "MTU sudah $target"; return; fi
  if ip link set dev "$IFACE" mtu "$target"; then
    log "MTU $cur -> $target"
  else
    log "gagal set MTU ke $target (driver limit?)"
  fi
}

apply_rx_ring() {
  local cur target
  cur=$(get_rx_ring); target="$TARGET_RX_RING"
  if [ "$cur" = "n/a" ] || [ -z "$cur" ]; then
    log "RX ring: SKIP (ethtool/ring tidak tersedia untuk $IFACE)"
    return
  fi
  if [ "$cur" = "$target" ]; then log "RX ring sudah $target"; return; fi
  if ethtool -G "$IFACE" rx "$target" >/dev/null 2>&1; then
    log "RX ring $cur -> $target"
  else
    log "RX ring: gagal set ke $target (tidak didukung driver)"
  fi
}

apply_coalesce() {
  local cur target
  cur=$(get_coalesce); target="$TARGET_COALESCE"
  if [ -z "$cur" ] || [ "$cur" = "n/a" ]; then
    log "rx-usecs: SKIP (coalescing tidak tersedia untuk $IFACE)"
    return
  fi
  if [ "$cur" = "$target" ]; then log "rx-usecs sudah $target"; return; fi
  if ethtool -C "$IFACE" rx-usecs "$target" >/dev/null 2>&1; then
    log "rx-usecs $cur -> $target"
  else
    log "rx-usecs: gagal set ke $target (tidak didukung driver)"
  fi
}

apply_rmem_max() {
  local cur target
  cur=$(get_rmem_max); target="$TARGET_RMEM_MAX"
  if [ "$cur" -ge "$target" ]; then
    log "rmem_max sudah $cur (>= $target)"
    return
  fi
  if command -v sysctl >/dev/null 2>&1; then
    sysctl -w "net.core.rmem_max=$target" >/dev/null 2>&1 || true
  else
    echo "$target" > /proc/sys/net/core/rmem_max || true
  fi
  log "rmem_max $cur -> $(get_rmem_max)"
}

apply_governor() {
  local f avail target applied failed
  target="$TARGET_GOVERNOR"
  applied=0; failed=0
  for f in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
    [ -e "$f" ] || continue
    avail="${f%scaling_governor}scaling_available_governors"
    if [ -r "$avail" ] && ! grep -qw "$target" "$avail"; then
      failed=1; continue
    fi
    if echo "$target" > "$f" 2>/dev/null; then
      applied=$((applied + 1))
    else
      failed=1
    fi
  done
  if [ "$applied" -eq 0 ] && [ "$failed" -eq 0 ]; then
    log "governor: SKIP (cpufreq tidak tersedia)"
  elif [ "$failed" -ne 0 ]; then
    log "governor: gagal set sebagian/semua CPU ke $target"
  else
    log "governor diset $target di $applied CPU"
  fi
}

if [ "$ACTION" = "apply" ]; then
  apply_mtu
  apply_rx_ring
  apply_coalesce
  apply_rmem_max
  apply_governor
fi

# --- report ------------------------------------------------------------------
fail=0

report_row() {
  # item, target, current, status
  printf '%-14s %-14s %-16s %s\n' "$1" "$2" "$3" "$4"
  if [ "$4" = "FAIL" ]; then fail=1; fi
}

row_eq() {
  local item=$1 target=$2 cur=$3
  if [ "$cur" = "n/a" ] || [ -z "$cur" ]; then
    report_row "$item" "$target" "$cur" "SKIP"
  elif [ "$cur" = "$target" ]; then
    report_row "$item" "$target" "$cur" "PASS"
  else
    report_row "$item" "$target" "$cur" "FAIL"
  fi
}

echo
printf '%-14s %-14s %-16s %s\n' "ITEM" "TARGET" "CURRENT" "STATUS"
row_eq "MTU" "$TARGET_MTU" "$(get_mtu)"
row_eq "RX ring" "$TARGET_RX_RING" "$(get_rx_ring)"
row_eq "rx-usecs" "$TARGET_COALESCE" "$(get_coalesce)"
cur_rmem=$(get_rmem_max)
if [ "$cur_rmem" -ge "$TARGET_RMEM_MAX" ]; then
  report_row "rmem_max" "$TARGET_RMEM_MAX" "$cur_rmem" "PASS"
else
  report_row "rmem_max" "$TARGET_RMEM_MAX" "$cur_rmem" "FAIL"
fi
row_eq "governor" "$TARGET_GOVERNOR" "$(get_governor)"
echo

if [ "$fail" -ne 0 ]; then
  log "hasil: ada FAIL (SKIP berarti knob tidak didukung NIC/driver ini)"
  exit 1
fi
log "hasil: semua knob yang didukung sesuai target"
