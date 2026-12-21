"""Penulisan log JSONL per deteksi, snapshot NG, dan capture foto untuk dataset."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np


class DetectionLogger:
    def __init__(
        self,
        data_dir,
        log_file: str = "logs/detections.jsonl",
        snapshot_dir: str = "snapshots",
        capture_dir: str = "captures",
    ):
        self.data_dir = Path(data_dir)
        self.log_path = self.data_dir / log_file
        self.snapshot_dir = self.data_dir / snapshot_dir
        self.capture_dir = self.data_dir / capture_dir

    def log(self, record: dict) -> Path:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return self.log_path

    def save_snapshot(self, frame: np.ndarray, seq: int, stamp: str | None = None) -> Path:
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        safe_stamp = (stamp or time.strftime("%Y%m%d_%H%M%S")).replace(":", "").replace("-", "")
        path = self.snapshot_dir / f"ng_{int(seq):06d}_{safe_stamp}.png"
        if not cv2.imwrite(str(path), frame):
            raise RuntimeError(f"gagal menulis snapshot: {path}")
        return path

    def save_capture(self, frame: np.ndarray, stamp: str | None = None) -> Path:
        """Simpan foto full-resolution bersih dengan nama capture_<timestamp>.png."""
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        if stamp is None:
            now = datetime.now(timezone.utc)
            stamp = now.strftime("%Y%m%d_%H%M%S_") + f"{now.microsecond // 1000:03d}Z"
        safe_stamp = stamp.replace(":", "").replace("-", "")
        path = self.capture_dir / f"capture_{safe_stamp}.png"
        suffix = 1
        while path.exists():
            path = self.capture_dir / f"capture_{safe_stamp}_{suffix:03d}.png"
            suffix += 1
        ok, buffer = cv2.imencode(".png", frame)
        if not ok:
            raise RuntimeError(f"gagal encode PNG capture: {path}")
        tmp_path = path.with_name(path.name + ".tmp")
        tmp_path.write_bytes(buffer.tobytes())
        tmp_path.replace(path)
        return path
