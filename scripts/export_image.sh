#!/usr/bin/env bash
# Export a locally built image as a gzip-compressed tar for offline transfer.
# Usage: scripts/export_image.sh [IMAGE[:TAG]] [OUTPUT.tar.gz]
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="${1:-pallet-tilt:1.0.0}"
TAG="${IMAGE##*:}"
OUT="${2:-pallet-tilt-${TAG}.tar.gz}"
TMP="${OUT}.tmp"

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "[export] image not found: $IMAGE" >&2
  echo "[export] build it first with scripts/build.sh" >&2
  exit 1
fi

cleanup() { rm -f "$TMP"; }
trap cleanup EXIT

echo "[export] saving $IMAGE -> $OUT"
docker save "$IMAGE" | gzip -c > "$TMP"
gzip -t "$TMP"
mv "$TMP" "$OUT"
trap - EXIT

size=$(du -h "$OUT" | cut -f1)
sha=$(sha256sum "$OUT" | awk '{print $1}')
echo "[export] wrote $OUT ($size)"
echo "[export] sha256 $sha"
