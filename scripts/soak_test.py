#!/usr/bin/env python3
"""Soak test dan fault injection R2 untuk pallet-tilt-detection.

Script ini dijalankan di dalam container runtime/dev (lewat `docker exec`) saat
RT `rt_app` dan HMI `uvicorn` sudah jalan. Ia:

- Membaca log JSONL secara inkremental (tanpa memuat seluruh file ke memori) dan
  menghitung histogram latency, percentile, kontinuitas `seq`, verdict/state,
  serta counter drop dari health shared memory lewat `/status`.
- Menyampel RSS proses RT dari `/proc` untuk memeriksa pertumbuhan memori.
- Menjalankan skenario fault injection yang bisa diotomatiskan:
  `cpu_stress` (beban CPU core housekeeping), `slow_hmi` (client WebSocket lambat),
  `camera_loss` (simulasi kamera dicabut lewat control file), `camera_timeout`
  (retrieve timeout tanpa trigger), `writer_stall` (disk lambat -> antrean writer
  penuh dan drop), `disk_fill` (mengisi volume data sampai cap/ENOSPC), dan
  `ml_dead` (dicatat N/A sampai sidecar ML S8 ada).
- Menulis laporan JSON + Markdown dengan status gate R2.

Untuk skenario `camera_loss`, `camera_timeout`, dan `writer_stall`, `rt_app` harus
dijalankan dengan `--fault-control-file <path>` (lewat env
`RT_FAULT_CONTROL_FILE` pada docker-compose/start.sh). Perintah dikirim sebagai
JSON atomik ke file tersebut.
"""

from __future__ import annotations

import argparse
import array
import errno
import json
import math
import os
import signal
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from pallet_tilt.config import Config, load_config

REPORT_SCHEMA = "soak_report_v1"
MIN_PRODUCTION_DURATION_S = 86400.0
MAX_PRODUCTION_DURATION_S = 259200.0
LATENCY_P99_9_LIMIT_MS = 20.0
LATENCY_MAX_LIMIT_MS = 30.0
RSS_GROWTH_LIMIT_MB = 16.0
RSS_END_ABOVE_MIN_LIMIT_MB = 32.0
HISTOGRAM_BOUNDS: list[tuple[float, float | None]] = [
    (0.0, 5.0),
    (5.0, 10.0),
    (10.0, 15.0),
    (15.0, 20.0),
    (20.0, 25.0),
    (25.0, 30.0),
    (30.0, 40.0),
    (40.0, 60.0),
    (60.0, 100.0),
    (100.0, None),
]
ALLOWED_FAULTS = (
    "cpu_stress",
    "slow_hmi",
    "camera_loss",
    "camera_timeout",
    "writer_stall",
    "disk_fill",
    "ml_dead",
)
DEFAULT_FAULTS = ",".join(ALLOWED_FAULTS)
PASS_SCENARIO_STATUSES = ("pass", "skipped_na")


class LogStats:
    """Akumulator streaming untuk record log JSONL dan statistik latency/seq."""

    def __init__(self) -> None:
        self.count = 0
        self.first_seq: int | None = None
        self.last_seq: int | None = None
        self.expected_seq: int | None = None
        self.missing = 0
        self.duplicates = 0
        self.backwards = 0
        self.missing_examples: list[int] = []
        self.parse_errors = 0
        self.results: Counter[str] = Counter()
        self.states: Counter[str] = Counter()
        self.latencies = array.array("d")
        self.over20 = 0
        self.over30 = 0
        self.min_latency = math.inf
        self.max_latency = 0.0
        self.snapshots = 0
        self.invalid_records = 0

    def add_record(self, record: dict) -> None:
        if not isinstance(record, dict):
            self.invalid_records += 1
            return
        seq_raw = record.get("seq")
        lat_raw = record.get("latency_ms")
        if seq_raw is None or lat_raw is None:
            self.invalid_records += 1
            return
        try:
            seq = int(seq_raw)
            latency = float(lat_raw)
        except (TypeError, ValueError):
            self.invalid_records += 1
            return
        self.count += 1
        if self.first_seq is None:
            self.first_seq = seq
            self.expected_seq = seq
        if seq == self.expected_seq:
            self.expected_seq += 1
        elif seq > (self.expected_seq or seq):
            gap = seq - (self.expected_seq or seq)
            self.missing += gap
            if len(self.missing_examples) < 20:
                for missing_seq in range(self.expected_seq or seq, min(seq, (self.expected_seq or seq) + 5)):
                    self.missing_examples.append(missing_seq)
            self.expected_seq = seq + 1
        else:
            self.duplicates += 1
            self.backwards += 1
        self.last_seq = seq
        self.latencies.append(latency)
        if latency < self.min_latency:
            self.min_latency = latency
        if latency > self.max_latency:
            self.max_latency = latency
        if latency > LATENCY_P99_9_LIMIT_MS:
            self.over20 += 1
        if latency > LATENCY_MAX_LIMIT_MS:
            self.over30 += 1
        self.results[str(record.get("result", "UNKNOWN"))] += 1
        self.states[str(record.get("state", "UNKNOWN"))] += 1
        if record.get("snapshot"):
            self.snapshots += 1

    def add_records(self, records: list[dict], parse_errors: int = 0) -> None:
        self.parse_errors += int(parse_errors)
        for record in records:
            self.add_record(record)

    def latency_summary(self) -> dict:
        if self.count == 0:
            return {
                "count": 0,
                "min_ms": None,
                "p50_ms": None,
                "p95_ms": None,
                "p99_ms": None,
                "p99_9_ms": None,
                "max_ms": None,
                "over_20_ms": 0,
                "over_30_ms": 0,
                "histogram": self.histogram(),
            }
        ordered = sorted(self.latencies)

        def pct(q: float) -> float:
            index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
            return round(float(ordered[index]), 3)

        return {
            "count": self.count,
            "min_ms": round(float(self.min_latency), 3),
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
            "p99_9_ms": pct(0.999),
            "max_ms": round(float(self.max_latency), 3),
            "over_20_ms": self.over20,
            "over_30_ms": self.over30,
            "histogram": self.histogram(),
        }

    def histogram(self) -> list[dict]:
        counts = [0] * len(HISTOGRAM_BOUNDS)
        for latency in self.latencies:
            for index, (lower, upper) in enumerate(HISTOGRAM_BOUNDS):
                if latency >= lower and (upper is None or latency < upper):
                    counts[index] += 1
                    break
        result = []
        for (lower, upper), count in zip(HISTOGRAM_BOUNDS, counts):
            label = f"{lower:g}+" if upper is None else f"{lower:g}-{upper:g}"
            result.append({"range_ms": label, "count": count})
        return result

    def sequence_summary(self) -> dict:
        return {
            "count": self.count,
            "first_seq": self.first_seq,
            "last_seq": self.last_seq,
            "missing": self.missing,
            "duplicates": self.duplicates,
            "backwards": self.backwards,
            "missing_examples": self.missing_examples,
            "parse_errors": self.parse_errors,
            "invalid_records": self.invalid_records,
            "contiguous": self.missing == 0 and self.duplicates == 0,
        }


def summarize_records(records: list[dict]) -> dict:
    stats = LogStats()
    stats.add_records(records)
    return stats.latency_summary()


class LogTail:
    """Pembaca inkremental file log JSONL yang aman saat file tumbuh."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._pos = self.path.stat().st_size if self.path.exists() else 0
        self._buffer = b""

    @property
    def offset(self) -> int:
        return self._pos

    def read_new(self) -> tuple[list[dict], int]:
        if not self.path.exists():
            return [], 0
        try:
            size = self.path.stat().st_size
            if size < self._pos:
                self._pos = 0
                self._buffer = b""
            with self.path.open("rb") as handle:
                handle.seek(self._pos)
                data = handle.read()
                self._pos += len(data)
        except OSError:
            return [], 0
        if not data:
            return [], 0
        payload = self._buffer + data
        lines = payload.split(b"\n")
        self._buffer = lines.pop()
        records: list[dict] = []
        errors = 0
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                errors += 1
                continue
            if isinstance(obj, dict):
                records.append(obj)
            else:
                errors += 1
        return records, errors


def atomic_write_json(path: str | Path, payload: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def parse_faults(value: str) -> list[str]:
    if value.strip().lower() in ("", "none"):
        return []
    if value.strip().lower() == "all":
        return list(ALLOWED_FAULTS)
    names = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [name for name in names if name not in ALLOWED_FAULTS]
    if unknown:
        raise ValueError(f"fault tidak dikenal: {', '.join(unknown)}")
    return names


def parse_cpu_list(value: str) -> list[int]:
    cpus: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            cpus.extend(range(int(start_s), int(end_s) + 1))
        else:
            cpus.append(int(part))
    return cpus


def http_get_json(url: str, timeout: float = 2.0) -> tuple[int | None, dict]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read()
            try:
                data = json.loads(body.decode("utf-8"))
            except ValueError:
                data = {"raw": body[:200].decode("utf-8", errors="replace")}
            return response.status, data if isinstance(data, dict) else {"value": data}
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
            try:
                data = json.loads(body.decode("utf-8"))
            except ValueError:
                data = {"raw": body[:200].decode("utf-8", errors="replace")}
            return exc.code, data if isinstance(data, dict) else {"value": data}
        except Exception as inner:
            return exc.code, {"error": f"{type(inner).__name__}: {inner}"}
    except Exception as exc:
        return None, {"error": f"{type(exc).__name__}: {exc}"}


def http_post_json(url: str, payload: dict, timeout: float = 2.0) -> tuple[int | None, dict]:
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                data = {"raw": raw[:200].decode("utf-8", errors="replace")}
            return response.status, data if isinstance(data, dict) else {"value": data}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                data = {"raw": raw[:200].decode("utf-8", errors="replace")}
            return exc.code, data if isinstance(data, dict) else {"value": data}
        except Exception as inner:
            return exc.code, {"error": f"{type(inner).__name__}: {inner}"}
    except Exception as exc:
        return None, {"error": f"{type(exc).__name__}: {exc}"}


def align_numeric_value(spec: dict, raw: float) -> int | float:
    kind = int(spec.get("kind", 1))
    minimum = float(spec.get("min", 0.0))
    maximum = float(spec.get("max", 0.0))
    increment = float(spec.get("increment", 0.0) or 0.0)
    clamped = min(maximum, max(minimum, float(raw)))
    if increment > 0:
        clamped = minimum + round((clamped - minimum) / increment) * increment
        clamped = min(maximum, max(minimum, clamped))
    if kind == 2:
        return int(round(clamped))
    return round(float(clamped), 6)


def choose_alternate_value(spec: dict, base: int | float | None) -> int | float | None:
    kind = int(spec.get("kind", 1))
    if kind not in (1, 2):
        return None
    minimum = float(spec.get("min", 0.0))
    maximum = float(spec.get("max", 0.0))
    if maximum <= minimum:
        return None
    increment = float(spec.get("increment", 0.0) or 0.0)
    if increment <= 0:
        increment = 0.01 if kind == 1 else 1.0
    current = align_numeric_value(spec, spec.get("default", minimum) if base is None else base)
    delta = max(increment, (maximum - minimum) * 0.05)
    candidate = float(current) - delta
    if candidate < minimum + increment * 0.5:
        candidate = float(current) + delta
    alternate = align_numeric_value(spec, candidate)
    if alternate == current:
        candidate = float(current) + (delta if candidate < current else -delta)
        alternate = align_numeric_value(spec, candidate)
    if alternate == current:
        return None
    return alternate


class SettingsApplyDriver:
    """Isu berkala apply live-safe lewat API HMI untuk soak F6/R2."""

    def __init__(
        self,
        hmi_url: str,
        fields: list[str],
        interval_s: float,
        http_timeout_s: float = 2.0,
    ) -> None:
        self.hmi_url = hmi_url.rstrip("/")
        self.fields = [field.strip() for field in fields if field.strip()]
        self.interval_s = max(0.0, float(interval_s))
        self.http_timeout_s = float(http_timeout_s)
        self.catalog_loaded = False
        self.mode: str | None = None
        self.generation: int | None = None
        self.catalog_errors = 0
        self.selected: list[tuple[str, dict, int | float, int | float]] = []
        self.attempts = 0
        self.applied = 0
        self.rejected = 0
        self.failed = 0
        self.timeouts = 0
        self.http_statuses: Counter[str] = Counter()
        self.latencies_ms: list[float] = []
        self.errors: list[dict] = []
        self.last_error: str | None = None
        self.last_changes: list[dict] = []
        self._parity = 0

    def _record_error(self, kind: str, status: int | None, message: object) -> None:
        self.last_error = f"{kind} HTTP {status}: {message}"
        if len(self.errors) < 10:
            self.errors.append({"kind": kind, "status": status, "error": str(message)})

    def _load_catalog(self) -> bool:
        status, data = http_get_json(
            f"{self.hmi_url}/api/settings", timeout=self.http_timeout_s
        )
        if status != 200 or not data.get("ok"):
            self.catalog_errors += 1
            self._record_error("catalog", status, data.get("error", "settings unavailable"))
            return False
        schema = data.get("schema", {})
        values = data.get("values", {})
        self.mode = data.get("mode")
        try:
            self.generation = int(data.get("generation"))
        except (TypeError, ValueError):
            self.generation = None
        selected: list[tuple[str, dict, int | float, int | float]] = []
        if isinstance(schema, dict):
            for key in self.fields:
                spec = schema.get(key)
                if not isinstance(spec, dict):
                    continue
                if spec.get("risk") != "live_safe":
                    continue
                if int(spec.get("kind", 0)) not in (1, 2):
                    continue
                if float(spec.get("max", 0.0)) <= float(spec.get("min", 0.0)):
                    continue
                base_raw = None
                if isinstance(values, dict):
                    bucket = values.get(key)
                    if isinstance(bucket, dict):
                        base_raw = bucket.get("none")
                if base_raw is None:
                    base_raw = spec.get("default")
                base = align_numeric_value(spec, float(base_raw))
                alternate = choose_alternate_value(spec, base)
                if alternate is None:
                    continue
                selected.append((key, spec, base, alternate))
        if not selected:
            self.catalog_errors += 1
            self._record_error("catalog", status, "tidak ada field live-safe numerik yang bisa di-apply")
            return False
        self.selected = selected
        self.catalog_loaded = True
        return True

    def next_changes(self) -> list[dict]:
        changes: list[dict] = []
        for key, _spec, base, alternate in self.selected:
            value = base if self._parity == 0 else alternate
            changes.append({"key": key, "selector": "none", "value": value})
        return changes

    def tick(self) -> dict:
        if not self.catalog_loaded and not self._load_catalog():
            return {"result": "catalog_error"}
        changes = self.next_changes()
        self.last_changes = changes
        self.attempts += 1
        started = time.monotonic()
        status, data = http_post_json(
            f"{self.hmi_url}/api/settings/apply",
            {"changes": changes},
            timeout=self.http_timeout_s,
        )
        self.latencies_ms.append((time.monotonic() - started) * 1000.0)
        status_key = "error" if status is None else str(status)
        self.http_statuses[status_key] += 1
        if status == 200 and data.get("ok") is True:
            self.applied += 1
            self.last_error = None
            self._parity ^= 1
            return {"result": "applied", "status": status}
        message = data.get("error", data.get("state", "apply failed"))
        if status == 422:
            self.rejected += 1
            self._record_error("rejected", status, message)
            return {"result": "rejected", "status": status}
        if status == 504:
            self.timeouts += 1
            self._record_error("timeout", status, message)
            return {"result": "timeout", "status": status}
        self.failed += 1
        self._record_error("failed", status, message)
        return {"result": "failed", "status": status}

    def summary(self) -> dict:
        ordered = sorted(self.latencies_ms)
        latency = {
            "count": len(ordered),
            "min_ms": round(ordered[0], 3) if ordered else None,
            "p50_ms": round(ordered[len(ordered) // 2], 3) if ordered else None,
            "max_ms": round(ordered[-1], 3) if ordered else None,
        }
        return {
            "enabled": True,
            "interval_s": self.interval_s,
            "fields": list(self.fields),
            "mode": self.mode,
            "generation": self.generation,
            "catalog_errors": self.catalog_errors,
            "attempts": self.attempts,
            "applied": self.applied,
            "rejected": self.rejected,
            "failed": self.failed,
            "timeouts": self.timeouts,
            "http_status_counts": dict(self.http_statuses),
            "latency_ms": latency,
            "last_error": self.last_error,
            "errors": list(self.errors),
            "changes_tested": [
                {"key": key, "base": base, "alternate": alternate}
                for key, _spec, base, alternate in self.selected
            ],
        }


def find_pids(match: str) -> list[int]:
    pids: list[int] = []
    proc = Path("/proc")
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        text = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore")
        if match in text:
            pids.append(pid)
    return sorted(pids)


def read_rss_mb(pid: int) -> float | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                return round(int(parts[1]) / 1024.0, 3)
    except (OSError, ValueError, IndexError):
        return None
    return None


def memory_summary(rss_samples: list[tuple[float, float | None]], elapsed_s: float) -> dict:
    values = [(t, mb) for t, mb in rss_samples if mb is not None]
    if not values:
        return {
            "samples": 0,
            "rss_start_mb": None,
            "rss_end_mb": None,
            "rss_min_mb": None,
            "rss_max_mb": None,
            "growth_mb": None,
            "range_mb": None,
            "end_above_min_mb": None,
            "slope_mb_per_h": None,
        }
    start_mb = round(float(values[0][1]), 3)
    end_mb = round(float(values[-1][1]), 3)
    min_mb = round(min(float(mb) for _, mb in values), 3)
    max_mb = round(max(float(mb) for _, mb in values), 3)
    growth = round(end_mb - start_mb, 3)
    span_s = max(1e-6, values[-1][0] - values[0][0])
    slope = round(growth / span_s * 3600.0, 3) if len(values) >= 2 else None
    return {
        "samples": len(values),
        "rss_start_mb": start_mb,
        "rss_end_mb": end_mb,
        "rss_min_mb": min_mb,
        "rss_max_mb": max_mb,
        "growth_mb": growth,
        "range_mb": round(max_mb - min_mb, 3),
        "end_above_min_mb": round(end_mb - min_mb, 3),
        "slope_mb_per_h": slope,
    }


def evaluate_gate(
    actual_duration_s: float,
    latency: dict,
    counters: dict,
    log_sequence: dict,
    memory: dict,
    scenarios: list[dict],
    settings_apply: dict | None = None,
) -> dict:
    duration_ok = actual_duration_s >= MIN_PRODUCTION_DURATION_S
    p99_9 = latency.get("p99_9_ms")
    max_ms = latency.get("max_ms")
    p99_9_ok = p99_9 is not None and p99_9 <= LATENCY_P99_9_LIMIT_MS
    max_ok = max_ms is not None and max_ms <= LATENCY_MAX_LIMIT_MS
    missed_zero = int(counters.get("missed", 0)) == 0
    deadline_zero = int(counters.get("deadline_misses", 0)) == 0
    end_above_min = memory.get("end_above_min_mb", memory.get("range_mb"))
    memory_stable = (
        memory.get("growth_mb") is not None
        and memory["growth_mb"] <= RSS_GROWTH_LIMIT_MB
        and memory.get("samples", 0) >= 2
    )
    scenarios_ok = bool(scenarios) and all(
        item.get("status") in PASS_SCENARIO_STATUSES for item in scenarios
    )
    apply_ok: bool | None = None
    apply_criterion: dict | None = None
    if settings_apply is not None and settings_apply.get("enabled"):
        apply_ok = (
            int(settings_apply.get("applied", 0)) > 0
            and int(settings_apply.get("rejected", 0)) == 0
            and int(settings_apply.get("failed", 0)) == 0
            and int(settings_apply.get("timeouts", 0)) == 0
            and int(settings_apply.get("catalog_errors", 0)) == 0
        )
        apply_criterion = {
            "target": "applied > 0; rejected/failed/timeouts/catalog_errors == 0",
            "actual": {
                "attempts": settings_apply.get("attempts"),
                "applied": settings_apply.get("applied"),
                "rejected": settings_apply.get("rejected"),
                "failed": settings_apply.get("failed"),
                "timeouts": settings_apply.get("timeouts"),
                "catalog_errors": settings_apply.get("catalog_errors"),
            },
            "pass": apply_ok,
        }
    gate = {
        "duration_24h": {
            "target": f">= {MIN_PRODUCTION_DURATION_S:.0f} s",
            "actual": round(actual_duration_s, 3),
            "pass": duration_ok,
        },
        "missed_zero": {
            "target": "== 0",
            "actual": int(counters.get("missed", 0)),
            "pass": missed_zero,
        },
        "deadline_misses_zero": {
            "target": "== 0",
            "actual": int(counters.get("deadline_misses", 0)),
            "pass": deadline_zero,
        },
        "latency_p99_9": {
            "target": f"<= {LATENCY_P99_9_LIMIT_MS:g} ms",
            "actual": p99_9,
            "pass": p99_9_ok,
        },
        "latency_max": {
            "target": f"<= {LATENCY_MAX_LIMIT_MS:g} ms",
            "actual": max_ms,
            "pass": max_ok,
        },
        "memory_stable": {
            "target": f"growth end-start <= {RSS_GROWTH_LIMIT_MB:g} MB",
            "actual": {
                "growth_mb": memory.get("growth_mb"),
                "range_mb": memory.get("range_mb"),
                "end_above_min_mb": memory.get("end_above_min_mb"),
                "rss_start_mb": memory.get("rss_start_mb"),
                "rss_end_mb": memory.get("rss_end_mb"),
            },
            "pass": bool(memory_stable),
        },
        "scenarios_all_ok": {
            "target": "semua skenario pass atau skipped_na (ML)",
            "actual": {item["name"]: item["status"] for item in scenarios},
            "pass": scenarios_ok,
        },
        "log_sequence_contiguous": {
            "target": "informasi; gap log bisa terjadi saat writer drop",
            "actual": {
                "missing": log_sequence.get("missing"),
                "duplicates": log_sequence.get("duplicates"),
                "parse_errors": log_sequence.get("parse_errors"),
            },
            "pass": bool(log_sequence.get("contiguous")),
        },
    }
    if apply_criterion is not None:
        gate["settings_apply_ok"] = apply_criterion
    all_pass = bool(
        duration_ok
        and missed_zero
        and deadline_zero
        and p99_9_ok
        and max_ok
        and memory_stable
        and scenarios_ok
        and (apply_ok is not False)
    )
    return {"all_pass": all_pass, "criteria": gate}


def write_markdown_report(report: dict, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    latency = report["soak"]["latency_ms"]
    seq = report["soak"]["sequence"]
    counters = report["soak"]["counters"]
    memory = report["soak"]["memory"]
    lines: list[str] = []
    lines.append("# Laporan Soak R2 pallet-tilt-detection")
    lines.append("")
    lines.append(f"- Schema: `{report['schema']}`")
    lines.append(f"- Mulai: `{report['started_at']}`")
    lines.append(f"- Selesai: `{report['finished_at']}`")
    lines.append(f"- Durasi aktual: `{report['duration_s']}` s (target soak produksi 24..72 jam)")
    lines.append(f"- HMI URL: `{report['config']['hmi_url']}`")
    lines.append(f"- Log: `{report['config']['log_file']}`")
    lines.append(f"- Fault dipilih: `{', '.join(report['config']['faults']) or 'none'}`")
    lines.append(f"- Apply berkala: interval `{report['config'].get('apply_interval_s', 0)}` s; fields `{', '.join(report['config'].get('apply_fields', []))}`")
    settings_apply = report.get("soak", {}).get("settings_apply")
    if settings_apply:
        lines.append("")
        lines.append("## Settings apply berkala")
        lines.append("")
        latency_apply = settings_apply.get("latency_ms", {})
        lines.append(
            f"- Percobaan: {settings_apply.get('attempts')} | applied: {settings_apply.get('applied')} | "
            f"rejected: {settings_apply.get('rejected')} | failed: {settings_apply.get('failed')} | "
            f"timeouts: {settings_apply.get('timeouts')} | catalog_errors: {settings_apply.get('catalog_errors')}"
        )
        lines.append(
            f"- Request apply latency (ms): min {latency_apply.get('min_ms')} | "
            f"p50 {latency_apply.get('p50_ms')} | max {latency_apply.get('max_ms')}"
        )
        lines.append(f"- Status HTTP: `{json.dumps(settings_apply.get('http_status_counts', {}), ensure_ascii=False)}`")
        lines.append(f"- Mode/generation: `{settings_apply.get('mode')}` / `{settings_apply.get('generation')}`")
        if settings_apply.get("last_error"):
            lines.append(f"- Error terakhir: `{settings_apply.get('last_error')}`")
        changes = settings_apply.get("changes_tested", [])
        if changes:
            lines.append(f"- Field diuji: `{json.dumps(changes, ensure_ascii=False)}`")
    lines.append("")
    lines.append("## Ringkasan gate")
    lines.append("")
    lines.append("| Kriteria | Target | Hasil | Status |")
    lines.append("|---|---|---|---|")
    for name, item in report["gate"]["criteria"].items():
        actual = item["actual"]
        if not isinstance(actual, str):
            actual = json.dumps(actual, ensure_ascii=False)
        lines.append(
            f"| `{name}` | {item['target']} | `{actual}` | "
            f"{'PASS' if item['pass'] else 'FAIL'} |"
        )
    lines.append("")
    lines.append(f"**Gate keseluruhan: {'PASS' if report['gate']['all_pass'] else 'FAIL'}**")
    lines.append("")
    lines.append("## Histogram latency")
    lines.append("")
    lines.append("| Rentang (ms) | Jumlah |")
    lines.append("|---|---:|")
    for bucket in latency.get("histogram", []):
        lines.append(f"| {bucket['range_ms']} | {bucket['count']} |")
    lines.append("")
    lines.append(
        "Percentile: min {min_ms} | p50 {p50_ms} | p95 {p95_ms} | p99 {p99_ms} | "
        "p99.9 {p99_9_ms} | max {max_ms} ms; di atas 20 ms: {over_20_ms}; "
        "di atas 30 ms: {over_30_ms}; total frame: {count}".format(**latency)
    )
    lines.append("")
    lines.append("## Sequence, verdict, dan counter")
    lines.append("")
    lines.append(
        f"- Frame log: {seq['count']} (seq {seq['first_seq']}..{seq['last_seq']}, "
        f"missing {seq['missing']}, duplicates {seq['duplicates']}, "
        f"parse_errors {seq['parse_errors']}, kontigu {seq['contiguous']})"
    )
    lines.append(f"- Verdict: `{json.dumps(report['soak']['verdicts'], ensure_ascii=False)}`")
    lines.append(f"- State log: `{json.dumps(report['soak']['states'], ensure_ascii=False)}`")
    lines.append(
        f"- Counter health (delta jendela soak): missed {counters['missed']}, "
        f"deadline_misses {counters['deadline_misses']}, "
        f"writer_dropped {counters['writer_dropped']}, "
        f"ring_depth_max {counters['ring_depth_max']}, "
        f"writer_queue_max {counters['writer_queue_max']}, "
        f"snapshots {counters['snapshots']}"
    )
    lines.append(
        f"- Counter awal (baseline): `{json.dumps(report['soak'].get('baseline_counters', {}), ensure_ascii=False)}`; "
        f"counter absolut akhir: `{json.dumps(report['soak'].get('absolute_final_counters', {}), ensure_ascii=False)}`"
    )
    lines.append(
        f"- Sample HMI: {report['soak']['status_samples']['count']} sampel, "
        f"health OK {report['soak']['status_samples']['health_ok']}, "
        f"health gagal {report['soak']['status_samples']['health_fail']}, "
        f"error status {report['soak']['status_samples']['status_error']}, "
        f"state `{json.dumps(report['soak']['status_samples']['state_counts'], ensure_ascii=False)}`"
    )
    lines.append("")
    lines.append("## Memori proses RT")
    lines.append("")
    lines.append(
        f"- Sampel RSS: {memory['samples']}; start {memory['rss_start_mb']} MB; "
        f"end {memory['rss_end_mb']} MB; min {memory['rss_min_mb']} MB; "
        f"max {memory['rss_max_mb']} MB; growth {memory['growth_mb']} MB; "
        f"range {memory['range_mb']} MB; end-min {memory.get('end_above_min_mb')} MB; "
        f"slope {memory['slope_mb_per_h']} MB/jam"
    )
    lines.append(f"- PID terlihat: `{', '.join(str(pid) for pid in report['pid']['pids_seen']) or '-'}`")
    lines.append("")
    lines.append("## Skenario fault injection")
    lines.append("")
    lines.append("| Skenario | Status | Durasi (s) | Detail |")
    lines.append("|---|---|---:|---|")
    for item in report["scenarios"]:
        detail = json.dumps(item.get("details", {}), ensure_ascii=False)
        detail = detail.replace("|", "/")
        lines.append(
            f"| `{item['name']}` | {item['status']} | {item.get('duration_s', 0)} | `{detail}` |"
        )
    lines.append("")
    lines.append("## Catatan")
    lines.append("")
    lines.append("- Laporan ini dibuat oleh `scripts/soak_test.py` (R2).")
    lines.append("- Gate produksi mensyaratkan soak >= 24 jam (maks 72 jam) di NUC dengan core RT terisolasi.")
    lines.append("- `disk_fill` dengan cap kecil di volume besar bisa berstatus inconclusive; uji ENOSPC penuh harus di volume/tmpfs kecil.")
    lines.append("- `ml_dead` N/A sampai sidecar ML S8 ada.")
    lines.append("- `camera_loss`/`camera_timeout`/`writer_stall` membutuhkan `RT_FAULT_CONTROL_FILE` pada proses RT.")
    lines.append("")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


class SoakRunner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        config_path = args.config or os.environ.get("APP_CONFIG")
        self.config: Config = load_config(config_path)
        self.data_dir = Path(args.data_dir) if args.data_dir else Path(self.config.data.dir)
        self.log_path = Path(args.log_file) if args.log_file else self.data_dir / self.config.data.log_file
        self.hmi_url = args.hmi_url.rstrip("/")
        self.report_dir = Path(args.report_dir) if args.report_dir else self.data_dir / "reports"
        self.control_file = Path(args.control_file) if args.control_file else None
        self.faults = parse_faults(args.faults)
        self.cpu_stress_cores = parse_cpu_list(args.cpu_stress_cores)
        self.session_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.stats = LogStats()
        self.log_tail = LogTail(self.log_path)
        self.rss_samples: list[tuple[float, float | None]] = []
        self.pids_seen: set[int] = set()
        self.state_counts: Counter[str] = Counter()
        self.status_sample_count = 0
        self.health_ok = 0
        self.health_fail = 0
        self.status_error = 0
        self.last_status: dict = {}
        self.max_missed = 0
        self.max_deadline_misses = 0
        self.max_writer_dropped = 0
        self.max_ring_depth = 0
        self.max_writer_queue = 0
        self.last_health_code: int | None = None
        self.baseline_counters: dict = {
            "missed": 0,
            "deadline_misses": 0,
            "writer_dropped": 0,
            "ring_depth_max": 0,
            "writer_queue_max": 0,
            "snapshots": 0,
        }
        self.samples_handle = None
        if args.samples_jsonl:
            samples_path = Path(args.samples_jsonl)
            samples_path.parent.mkdir(parents=True, exist_ok=True)
            self.samples_handle = samples_path.open("a", encoding="utf-8")
        self.apply_fields = [part.strip() for part in args.apply_fields.split(",") if part.strip()]
        self.apply_driver = (
            SettingsApplyDriver(
                self.hmi_url,
                self.apply_fields,
                float(args.apply_interval_s),
                http_timeout_s=float(args.http_timeout_s),
            )
            if float(args.apply_interval_s) > 0
            else None
        )
        self._command_counter = 0

    def close(self) -> None:
        if self.samples_handle is not None:
            self.samples_handle.close()
            self.samples_handle = None

    def _counters(self) -> dict:
        return {
            "missed": self.max_missed,
            "deadline_misses": self.max_deadline_misses,
            "writer_dropped": self.max_writer_dropped,
            "ring_depth_max": self.max_ring_depth,
            "writer_queue_max": self.max_writer_queue,
            "snapshots": self.stats.snapshots,
        }

    def _window_counters(self) -> dict:
        absolute = self._counters()
        return {
            "missed": max(0, absolute["missed"] - int(self.baseline_counters.get("missed", 0))),
            "deadline_misses": max(
                0,
                absolute["deadline_misses"] - int(self.baseline_counters.get("deadline_misses", 0)),
            ),
            "writer_dropped": max(
                0,
                absolute["writer_dropped"] - int(self.baseline_counters.get("writer_dropped", 0)),
            ),
            "ring_depth_max": absolute["ring_depth_max"],
            "writer_queue_max": absolute["writer_queue_max"],
            "snapshots": absolute["snapshots"],
        }

    def _sample_rss(self) -> tuple[list[int], float | None]:
        pids = find_pids(self.args.rt_process_match)
        if not pids:
            return [], None
        for pid in pids:
            self.pids_seen.add(pid)
        values = [read_rss_mb(pid) for pid in pids]
        values = [value for value in values if value is not None]
        if not values:
            return pids, None
        return pids, round(sum(values), 3)

    def _sample_once(self, collect: list[dict] | None = None) -> list[dict]:
        now_wall = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        status_code, status = http_get_json(
            f"{self.hmi_url}/status", timeout=self.args.http_timeout_s
        )
        health_code, health = http_get_json(
            f"{self.hmi_url}/health", timeout=self.args.http_timeout_s
        )
        self.status_sample_count += 1
        if health_code == 200:
            self.health_ok += 1
        else:
            self.health_fail += 1
        self.last_health_code = health_code
        if status_code == 200 and isinstance(status, dict) and "error" not in status:
            self.last_status = status
            state = str(status.get("state", "UNKNOWN"))
            self.state_counts[state] += 1
            self.max_missed = max(self.max_missed, int(status.get("missed", 0) or 0))
            self.max_deadline_misses = max(
                self.max_deadline_misses, int(status.get("deadline_misses", 0) or 0)
            )
            self.max_writer_dropped = max(
                self.max_writer_dropped, int(status.get("writer_dropped", 0) or 0)
            )
            self.max_ring_depth = max(self.max_ring_depth, int(status.get("ring_depth", 0) or 0))
            self.max_writer_queue = max(
                self.max_writer_queue, int(status.get("writer_queue", 0) or 0)
            )
        else:
            self.status_error += 1
            status = {"error": status.get("error", f"HTTP {status_code}") if isinstance(status, dict) else status}
        pids, rss = self._sample_rss()
        self.rss_samples.append((time.monotonic(), rss))
        records, parse_errors = self.log_tail.read_new()
        self.stats.add_records(records, parse_errors)
        if collect is not None:
            collect.append(
                {
                    "t": time.monotonic(),
                    "status_code": status_code,
                    "health_code": health_code,
                    "status": status,
                    "health": health,
                }
            )
        if self.samples_handle is not None:
            self.samples_handle.write(
                json.dumps(
                    {
                        "timestamp": now_wall,
                        "status_code": status_code,
                        "health_code": health_code,
                        "status": status,
                        "rss_mb": rss,
                        "pids": pids,
                        "recorded_frames": len(records),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        return records

    def _window_loop(
        self, seconds: float, collect: list[dict] | None = None
    ) -> list[dict]:
        end = time.monotonic() + max(0.0, seconds)
        records: list[dict] = []
        while True:
            records.extend(self._sample_once(collect))
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(max(0.05, self.args.sample_interval_s), remaining, 0.5))
        return records

    def _send_fault(self, kind: str, **extra) -> dict:
        if self.control_file is None:
            raise RuntimeError("control file tidak diset (pakai --control-file)")
        self._command_counter += 1
        command = {
            "id": f"{self.session_id}-{self._command_counter:02d}-{kind}",
            "kind": kind,
        }
        command.update(extra)
        atomic_write_json(self.control_file, command)
        return command

    def _scenario_cpu_stress(self) -> dict:
        window = max(1.0, self.args.fault_window_s)
        before = self._counters()
        before_latency = self.stats.latency_summary()
        processes: list[subprocess.Popen] = []
        code = (
            "import os, time\n"
            "os.sched_setaffinity(0, {{{cpu}}})\n"
            "end = time.monotonic() + {duration}\n"
            "acc = 0\n"
            "while time.monotonic() < end:\n"
            "    acc += 1\n"
        )
        for cpu in self.cpu_stress_cores:
            proc = subprocess.Popen(
                [sys.executable, "-c", code.format(cpu=cpu, duration=window + 1.0)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes.append(proc)
        collect: list[dict] = []
        window_records: list[dict] = []
        died_early = False
        try:
            end = time.monotonic() + window
            while time.monotonic() < end:
                window_records.extend(self._sample_once(collect))
                if any(proc.poll() is not None for proc in processes):
                    died_early = True
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(max(0.05, self.args.sample_interval_s), remaining, 0.5))
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.terminate()
            for proc in processes:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        after = self._counters()
        window_latency = summarize_records(window_records)
        status_errors = sum(1 for item in collect if item["status_code"] != 200)
        health_errors = sum(1 for item in collect if item["health_code"] != 200)
        delta_missed = after["missed"] - before["missed"]
        delta_deadline = after["deadline_misses"] - before["deadline_misses"]
        frames_advanced = int(self.last_status.get("seq", 0) or 0)
        window_gate_ok = (
            window_latency.get("p99_9_ms") is not None
            and window_latency["p99_9_ms"] <= LATENCY_P99_9_LIMIT_MS
            and window_latency.get("max_ms") is not None
            and window_latency["max_ms"] <= LATENCY_MAX_LIMIT_MS
        )
        ok = (
            not died_early
            and delta_missed == 0
            and delta_deadline == 0
            and window_latency.get("count", 0) > 0
            and window_gate_ok
        )
        return {
            "name": "cpu_stress",
            "status": "pass" if ok else "fail",
            "duration_s": round(window, 3),
            "details": {
                "cores": self.cpu_stress_cores,
                "before": before,
                "after": after,
                "delta_missed": delta_missed,
                "delta_deadline_misses": delta_deadline,
                "window_latency": window_latency,
                "baseline_p99_9_ms": before_latency.get("p99_9_ms"),
                "baseline_max_ms": before_latency.get("max_ms"),
                "window_gate_ok": window_gate_ok,
                "status_http_errors": status_errors,
                "health_http_errors": health_errors,
                "last_seq": frames_advanced,
                "died_early": died_early,
            },
        }

    def _scenario_slow_hmi(self) -> dict:
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception as exc:  # pragma: no cover - tergantung image
            return {
                "name": "slow_hmi",
                "status": "skipped",
                "duration_s": 0.0,
                "details": {"reason": f"websockets sync tidak tersedia: {exc}"},
            }
        window = max(1.0, self.args.fault_window_s)
        before = self._counters()
        ws_url = self.hmi_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
        stop_client = threading.Event()
        replies: list[dict] = []
        client_error: list[str] = []

        def _client() -> None:
            try:
                with ws_connect(ws_url, max_size=None, open_timeout=3.0) as ws:
                    while not stop_client.is_set():
                        ws.send(b"x")
                        data = ws.recv(timeout=3.0)
                        recv_ns = time.monotonic_ns()
                        if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
                            client_error.append(f"reply tidak valid: {type(data).__name__}")
                            break
                        seq, ts_ns = struct.unpack(">QQ", data[:16])
                        replies.append(
                            {
                                "seq": seq,
                                "age_ms": round((recv_ns - ts_ns) / 1e6, 3),
                            }
                        )
                        stop_client.wait(0.15)
            except Exception as exc:
                client_error.append(f"{type(exc).__name__}: {exc}")

        thread = threading.Thread(target=_client, name="slow-hmi-client", daemon=True)
        thread.start()
        collect: list[dict] = []
        window_records: list[dict] = []
        try:
            window_records = self._window_loop(window, collect)
        finally:
            stop_client.set()
            thread.join(timeout=3.0)
        after = self._counters()
        delta_missed = after["missed"] - before["missed"]
        delta_deadline = after["deadline_misses"] - before["deadline_misses"]
        seqs = [reply["seq"] for reply in replies]
        monotonic = all(seqs[i] >= seqs[i - 1] for i in range(1, len(seqs)))
        ages = [reply["age_ms"] for reply in replies]
        max_age = max(ages) if ages else None
        median_age = None
        if ages:
            ordered_ages = sorted(ages)
            median_age = ordered_ages[len(ordered_ages) // 2]
        ok = (
            len(replies) > 0
            and not client_error
            and monotonic
            and max_age is not None
            and max_age <= 1500.0
            and delta_missed == 0
            and delta_deadline == 0
        )
        return {
            "name": "slow_hmi",
            "status": "pass" if ok else "fail",
            "duration_s": round(window, 3),
            "details": {
                "ws_url": ws_url,
                "replies": len(replies),
                "seq_first": seqs[0] if seqs else None,
                "seq_last": seqs[-1] if seqs else None,
                "monotonic": monotonic,
                "frame_age_ms_median": median_age,
                "frame_age_ms_max": max_age,
                "client_errors": client_error,
                "delta_missed": delta_missed,
                "delta_deadline_misses": delta_deadline,
                "window_frames": len(window_records),
            },
        }

    def _observe_camera_recovery(
        self,
        command: dict,
        wait_initial_s: float,
        recovery_timeout_s: float,
    ) -> dict:
        seq_before = int(self.last_status.get("seq", 0) or 0)
        before = self._counters()
        collect: list[dict] = []
        degraded_observed = False
        recovered = False
        recovered_at_s: float | None = None
        start = time.monotonic()
        end = start + max(0.0, wait_initial_s) + max(1.0, recovery_timeout_s)
        while time.monotonic() < end:
            self._sample_once(collect)
            status = self.last_status
            state_text = f"{status.get('state')} {status.get('rt_state')}"
            camera_connected = status.get("camera_connected")
            if (
                "DEGRADED" in state_text
                or "NO_DATA" in state_text
                or camera_connected is False
                or status.get("rt_alive") is False
            ):
                degraded_observed = True
            seq_now = int(status.get("seq", 0) or 0)
            if (
                degraded_observed
                and time.monotonic() - start >= wait_initial_s
                and status.get("state") == "RUNNING"
                and camera_connected is True
                and seq_now > seq_before
                and self.last_health_code == 200
            ):
                recovered = True
                recovered_at_s = round(time.monotonic() - start, 3)
                break
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(max(0.1, self.args.sample_interval_s), remaining, 0.5))
        after = self._counters()
        states_seen = sorted({str(item["status"].get("state")) for item in collect if item["status_code"] == 200})
        return {
            "command": command,
            "before": before,
            "after": after,
            "delta_missed": after["missed"] - before["missed"],
            "delta_deadline_misses": after["deadline_misses"] - before["deadline_misses"],
            "degraded_observed": degraded_observed,
            "recovered": recovered,
            "recovered_at_s": recovered_at_s,
            "elapsed_s": round(time.monotonic() - start, 3),
            "seq_before": seq_before,
            "seq_after": int(self.last_status.get("seq", 0) or 0),
            "states_seen": states_seen,
            "health_ok": sum(1 for item in collect if item["health_code"] == 200),
            "health_fail": sum(1 for item in collect if item["health_code"] != 200),
        }

    def _scenario_camera_loss(self) -> dict:
        if self.control_file is None:
            return {
                "name": "camera_loss",
                "status": "skipped",
                "duration_s": 0.0,
                "details": {"reason": "butuh --control-file / RT_FAULT_CONTROL_FILE"},
            }
        duration_ms = max(
            int(self.args.fault_window_s * 1000),
            int(self.config.rt.frame_timeout_ms) + 800,
        )
        command = self._send_fault("camera_loss", duration_ms=duration_ms)
        observed = self._observe_camera_recovery(
            command,
            wait_initial_s=duration_ms / 1000.0 + self.args.reconnect_delay_hint_s,
            recovery_timeout_s=self.args.recovery_timeout_s,
        )
        ok = (
            observed["degraded_observed"]
            and observed["recovered"]
            and observed["delta_missed"] == 0
            and observed["delta_deadline_misses"] == 0
            and observed["seq_after"] > observed["seq_before"]
        )
        return {
            "name": "camera_loss",
            "status": "pass" if ok else "fail",
            "duration_s": observed["elapsed_s"],
            "details": {"duration_ms": duration_ms, **observed},
        }

    def _scenario_camera_timeout(self) -> dict:
        if self.control_file is None:
            return {
                "name": "camera_timeout",
                "status": "skipped",
                "duration_s": 0.0,
                "details": {"reason": "butuh --control-file / RT_FAULT_CONTROL_FILE"},
            }
        timeout_ms = max(int(self.config.rt.frame_timeout_ms) + 600, 2600)
        command = self._send_fault("camera_timeout", timeout_ms=timeout_ms)
        observed = self._observe_camera_recovery(
            command,
            wait_initial_s=timeout_ms / 1000.0 + self.args.reconnect_delay_hint_s,
            recovery_timeout_s=self.args.recovery_timeout_s,
        )
        ok = (
            observed["degraded_observed"]
            and observed["recovered"]
            and observed["delta_missed"] == 0
            and observed["delta_deadline_misses"] == 0
            and observed["seq_after"] > observed["seq_before"]
        )
        return {
            "name": "camera_timeout",
            "status": "pass" if ok else "fail",
            "duration_s": observed["elapsed_s"],
            "details": {"timeout_ms": timeout_ms, **observed},
        }

    def _scenario_writer_stall(self) -> dict:
        if self.control_file is None:
            return {
                "name": "writer_stall",
                "status": "skipped",
                "duration_s": 0.0,
                "details": {"reason": "butuh --control-file / RT_FAULT_CONTROL_FILE"},
            }
        duration_ms = max(int(self.args.fault_window_s * 1000), 2000)
        before = self._counters()
        seq_before = int(self.last_status.get("seq", 0) or 0)
        command = self._send_fault("writer_stall", duration_ms=duration_ms)
        collect: list[dict] = []
        window_records: list[dict] = []
        window_s = duration_ms / 1000.0
        try:
            window_records = self._window_loop(window_s, collect)
        finally:
            drain_end = time.monotonic() + self.args.recovery_timeout_s
            while time.monotonic() < drain_end:
                if int(self.last_status.get("writer_queue", 0) or 0) <= 1:
                    break
                self._sample_once()
                time.sleep(0.25)
        after = self._counters()
        delta_writer_dropped = after["writer_dropped"] - before["writer_dropped"]
        delta_missed = after["missed"] - before["missed"]
        delta_deadline = after["deadline_misses"] - before["deadline_misses"]
        seq_after = int(self.last_status.get("seq", 0) or 0)
        ok = (
            delta_writer_dropped > 0
            and delta_missed == 0
            and delta_deadline == 0
            and seq_after > seq_before
            and len(window_records) > 0
        )
        return {
            "name": "writer_stall",
            "status": "pass" if ok else "fail",
            "duration_s": round(window_s, 3),
            "details": {
                "command": command,
                "duration_ms": duration_ms,
                "before": before,
                "after": after,
                "delta_writer_dropped": delta_writer_dropped,
                "delta_missed": delta_missed,
                "delta_deadline_misses": delta_deadline,
                "seq_before": seq_before,
                "seq_after": seq_after,
                "max_writer_queue": self.max_writer_queue,
                "max_ring_depth": self.max_ring_depth,
                "window_latency": summarize_records(window_records),
                "writer_queue_after": self.last_status.get("writer_queue"),
            },
        }

    def _scenario_disk_fill(self) -> dict:
        cap_mb = max(0.0, float(self.args.disk_fill_mb))
        cap_bytes = int(cap_mb * 1024 * 1024)
        filler = self.data_dir / "soak_fault_disk_fill.bin"
        filler.parent.mkdir(parents=True, exist_ok=True)
        before = self._counters()
        seq_before = int(self.last_status.get("seq", 0) or 0)
        written = 0
        enospc = False
        error_text: str | None = None
        chunk = b"\0" * (1024 * 1024)
        start = time.monotonic()
        try:
            with filler.open("wb") as handle:
                while True:
                    if cap_bytes > 0 and written >= cap_bytes:
                        break
                    size = len(chunk)
                    if cap_bytes > 0:
                        size = min(size, cap_bytes - written)
                    handle.write(chunk[:size])
                    handle.flush()
                    written += size
        except OSError as exc:
            error_text = f"{type(exc).__name__} (errno={exc.errno}): {exc}"
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                enospc = True
        elapsed = time.monotonic() - start
        self._sample_once()
        after = self._counters()
        try:
            filler.unlink()
        except OSError:
            pass
        delta_missed = after["missed"] - before["missed"]
        delta_deadline = after["deadline_misses"] - before["deadline_misses"]
        seq_after = int(self.last_status.get("seq", 0) or 0)
        rt_ok = (
            delta_missed == 0
            and delta_deadline == 0
            and seq_after >= seq_before
            and self.last_health_code == 200
        )
        if enospc:
            status = "pass" if rt_ok else "fail"
            reason = None
        else:
            status = "inconclusive"
            reason = (
                f"ENOSPC tidak tercapai (cap {cap_mb:g} MB); uji penuh butuh volume kecil/tmpfs"
            )
        details = {
            "cap_mb": cap_mb,
            "written_mb": round(written / (1024 * 1024), 3),
            "enospc_reached": enospc,
            "error": error_text,
            "write_elapsed_s": round(elapsed, 3),
            "before": before,
            "after": after,
            "delta_missed": delta_missed,
            "delta_deadline_misses": delta_deadline,
            "seq_before": seq_before,
            "seq_after": seq_after,
            "rt_ok": rt_ok,
        }
        if reason:
            details["reason"] = reason
        return {
            "name": "disk_fill",
            "status": status,
            "duration_s": round(elapsed, 3),
            "details": details,
        }

    def _scenario_ml_dead(self) -> dict:
        return {
            "name": "ml_dead",
            "status": "skipped_na",
            "duration_s": 0.0,
            "details": {"reason": "sidecar ML belum ada sampai S8; geometri klasik tetap jalan"},
        }

    def run_scenario(self, name: str) -> dict:
        dispatch = {
            "cpu_stress": self._scenario_cpu_stress,
            "slow_hmi": self._scenario_slow_hmi,
            "camera_loss": self._scenario_camera_loss,
            "camera_timeout": self._scenario_camera_timeout,
            "writer_stall": self._scenario_writer_stall,
            "disk_fill": self._scenario_disk_fill,
            "ml_dead": self._scenario_ml_dead,
        }
        return dispatch[name]()

    def build_report(
        self,
        started: datetime,
        start_mono: float,
        fault_scenarios: list[dict],
        settings_apply_summary: dict | None = None,
    ) -> dict:
        finished = datetime.now(timezone.utc)
        actual_duration = time.monotonic() - start_mono
        # Baca sisa log sebelum membuat laporan.
        records, parse_errors = self.log_tail.read_new()
        self.stats.add_records(records, parse_errors)
        latency = self.stats.latency_summary()
        sequence = self.stats.sequence_summary()
        absolute_counters = self._counters()
        counters = self._window_counters()
        memory = memory_summary(self.rss_samples, actual_duration)
        gate = evaluate_gate(
            actual_duration,
            latency,
            counters,
            sequence,
            memory,
            fault_scenarios,
            settings_apply=settings_apply_summary,
        )
        return {
            "schema": REPORT_SCHEMA,
            "started_at": started.isoformat(timespec="milliseconds"),
            "finished_at": finished.isoformat(timespec="milliseconds"),
            "duration_s": round(actual_duration, 3),
            "config": {
                "hmi_url": self.hmi_url,
                "log_file": str(self.log_path),
                "data_dir": str(self.data_dir),
                "config": self.args.config,
                "sample_interval_s": self.args.sample_interval_s,
                "faults": self.faults,
                "fault_start_s": self.args.fault_start_s,
                "fault_window_s": self.args.fault_window_s,
                "fault_gap_s": self.args.fault_gap_s,
                "control_file": str(self.control_file) if self.control_file else None,
                "rt_process_match": self.args.rt_process_match,
                "disk_fill_mb": self.args.disk_fill_mb,
                "cpu_stress_cores": self.cpu_stress_cores,
                "apply_interval_s": self.args.apply_interval_s,
                "apply_start_s": self.args.apply_start_s,
                "apply_fields": self.apply_fields,
            },
            "soak": {
                "latency_ms": latency,
                "sequence": sequence,
                "verdicts": dict(self.stats.results),
                "states": dict(self.stats.states),
                "counters": counters,
                "baseline_counters": dict(self.baseline_counters),
                "absolute_final_counters": absolute_counters,
                "memory": memory,
                "settings_apply": settings_apply_summary,
                "status_samples": {
                    "count": self.status_sample_count,
                    "health_ok": self.health_ok,
                    "health_fail": self.health_fail,
                    "status_error": self.status_error,
                    "state_counts": dict(self.state_counts),
                    "max_missed": self.max_missed,
                    "max_deadline_misses": self.max_deadline_misses,
                    "max_writer_dropped": self.max_writer_dropped,
                    "max_ring_depth": self.max_ring_depth,
                    "max_writer_queue": self.max_writer_queue,
                },
            },
            "pid": {"pids_seen": sorted(self.pids_seen)},
            "scenarios": fault_scenarios,
            "gate": gate,
        }

    def run(self) -> dict:
        started = datetime.now(timezone.utc)
        start_mono = time.monotonic()
        end_mono = start_mono + max(0.1, float(self.args.duration_s))
        scheduled_index = 0
        next_fault_at = start_mono + max(0.0, float(self.args.fault_start_s))
        next_apply_at = start_mono + max(0.0, float(self.args.apply_start_s))
        scenarios: list[dict] = []
        stop_requested = False

        def _handle_signal(_signum, _frame):
            nonlocal stop_requested
            stop_requested = True

        old_term = signal.signal(signal.SIGTERM, _handle_signal)
        old_int = signal.signal(signal.SIGINT, _handle_signal)
        try:
            # Sampel awal agar counter/status punya baseline.
            self._sample_once()
            self.baseline_counters = dict(self._counters())
            while time.monotonic() < end_mono and not stop_requested:
                now = time.monotonic()
                if scheduled_index < len(self.faults) and now >= next_fault_at:
                    name = self.faults[scheduled_index]
                    scenarios.append(self.run_scenario(name))
                    scheduled_index += 1
                    next_fault_at = time.monotonic() + max(0.0, float(self.args.fault_gap_s))
                    continue
                if self.apply_driver is not None and now >= next_apply_at:
                    self.apply_driver.tick()
                    next_apply_at = time.monotonic() + max(
                        0.05, float(self.args.apply_interval_s)
                    )
                self._sample_once()
                sleep_candidates = [
                    max(0.05, float(self.args.sample_interval_s)),
                    max(0.0, end_mono - time.monotonic()),
                ]
                if scheduled_index < len(self.faults):
                    sleep_candidates.append(max(0.0, next_fault_at - time.monotonic()))
                if self.apply_driver is not None:
                    sleep_candidates.append(max(0.0, next_apply_at - time.monotonic()))
                sleep_s = min(sleep_candidates)
                if sleep_s > 0:
                    time.sleep(sleep_s)
            for name in self.faults[scheduled_index:]:
                scenarios.append(
                    {
                        "name": name,
                        "status": "skipped",
                        "duration_s": 0.0,
                        "details": {"reason": "soak selesai sebelum skenario dijadwalkan"},
                    }
                )
            self._sample_once()
            settings_apply_summary = (
                self.apply_driver.summary() if self.apply_driver is not None else None
            )
            report = self.build_report(
                started, start_mono, scenarios, settings_apply_summary
            )
        finally:
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)
            self.close()
        self.report_dir.mkdir(parents=True, exist_ok=True)
        stem = f"soak_{self.session_id}"
        json_path = self.report_dir / f"{stem}.json"
        md_path = self.report_dir / f"{stem}.md"
        json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        write_markdown_report(report, md_path)
        print(f"soak: laporan JSON {json_path}")
        print(f"soak: laporan Markdown {md_path}")
        print(
            "soak: gate all_pass={all_pass} duration_ok={dur} missed={miss} "
            "p99.9={p999} max={max_ms} memory_ok={mem} scenarios_ok={sc}".format(
                all_pass=report["gate"]["all_pass"],
                dur=report["gate"]["criteria"]["duration_24h"]["pass"],
                miss=report["gate"]["criteria"]["missed_zero"]["pass"],
                p999=report["gate"]["criteria"]["latency_p99_9"]["pass"],
                max_ms=report["gate"]["criteria"]["latency_max"]["pass"],
                mem=report["gate"]["criteria"]["memory_stable"]["pass"],
                sc=report["gate"]["criteria"]["scenarios_all_ok"]["pass"],
            )
        )
        for item in scenarios:
            print(f"soak: skenario {item['name']} status={item['status']}")
        return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Soak test dan fault injection R2.")
    parser.add_argument("--config", default=None, help="path YAML; default APP_CONFIG")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--report-dir", default=None)
    parser.add_argument("--samples-jsonl", default=None)
    parser.add_argument(
        "--hmi-url",
        default=f"http://127.0.0.1:{os.environ.get('APP_PORT', '8080')}",
    )
    parser.add_argument("--duration-s", type=float, default=MIN_PRODUCTION_DURATION_S)
    parser.add_argument("--faults", default=DEFAULT_FAULTS)
    parser.add_argument("--fault-start-s", type=float, default=60.0)
    parser.add_argument("--fault-window-s", type=float, default=20.0)
    parser.add_argument("--fault-gap-s", type=float, default=5.0)
    parser.add_argument("--recovery-timeout-s", type=float, default=15.0)
    parser.add_argument("--reconnect-delay-hint-s", type=float, default=2.0)
    parser.add_argument("--sample-interval-s", type=float, default=5.0)
    parser.add_argument("--http-timeout-s", type=float, default=2.0)
    parser.add_argument("--control-file", default=os.environ.get("RT_FAULT_CONTROL_FILE") or None)
    parser.add_argument("--rt-process-match", default="pallet_tilt.rt_app")
    parser.add_argument("--disk-fill-mb", type=float, default=16.0)
    parser.add_argument("--cpu-stress-cores", default="0,1")
    parser.add_argument("--apply-interval-s", type=float, default=0.0)
    parser.add_argument("--apply-start-s", type=float, default=5.0)
    parser.add_argument("--apply-fields", default="exposure_us,gain_raw")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    runner = SoakRunner(args)
    runner.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
