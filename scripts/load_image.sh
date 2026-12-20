#!/usr/bin/env bash
# Load a portable image tar on the target PC.
# Usage: scripts/load_image.sh [TARBALL]
set -euo pipefail

TAR="${1:-pallet-tilt-1.0.0.tar.gz}"
if [ ! -f "$TAR" ]; then
  echo "[load] archive not found: $TAR" >&2
  exit 1
fi
if ! gzip -t "$TAR" 2>/dev/null; then
  echo "[load] not a valid gzip archive: $TAR" >&2
  exit 1
fi

echo "[load] docker load -i $TAR"
docker load -i "$TAR"
echo "[load] loaded images:"
docker images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}' | grep 'pallet-tilt' || true
