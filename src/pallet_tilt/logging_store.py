"""Penulisan log JSONL per deteksi dan snapshot NG."""

from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np


class DetectionLogger:
    def __init__(self, data_dir, log_file: str = "logs/detections.jsonl", snapshot_dir: str = "snapshots"):
        self.data_dir = Path(data_dir)
        self.log_path = self.data_dir / log_file
        self.snapshot_dir = self.data_dir / snapshot_dir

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
