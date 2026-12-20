import importlib.util
import json
from pathlib import Path

import pytest

_SOAK_PATH = Path(__file__).resolve().parents[1] / "scripts" / "soak_test.py"
_SPEC = importlib.util.spec_from_file_location("soak_test", _SOAK_PATH)
assert _SPEC and _SPEC.loader
soak_test = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(soak_test)


def _record(seq, latency, result="OK", state="RUNNING", snapshot=None):
    return {
        "seq": seq,
        "latency_ms": latency,
        "result": result,
        "state": state,
        "snapshot": snapshot,
    }


def test_log_stats_sequence_gaps_and_percentiles():
    stats = soak_test.LogStats()
    stats.add_records(
        [
            _record(1, 10.0),
            _record(2, 12.0),
            _record(4, 25.0, result="FAILSAFE", state="DEGRADED"),
            _record(5, 31.0, result="NG", snapshot="snap.png"),
        ]
    )
    seq = stats.sequence_summary()
    assert seq["count"] == 4
    assert seq["first_seq"] == 1
    assert seq["last_seq"] == 5
    assert seq["missing"] == 1
    assert 3 in seq["missing_examples"]
    assert seq["duplicates"] == 0
    assert seq["contiguous"] is False
    latency = stats.latency_summary()
    assert latency["count"] == 4
    assert latency["min_ms"] == 10.0
    assert latency["max_ms"] == 31.0
    assert latency["p50_ms"] == 12.0
    assert latency["over_20_ms"] == 2
    assert latency["over_30_ms"] == 1
    assert sum(bucket["count"] for bucket in latency["histogram"]) == 4
    assert stats.results["OK"] == 2
    assert stats.results["FAILSAFE"] == 1
    assert stats.results["NG"] == 1
    assert stats.states["DEGRADED"] == 1
    assert stats.snapshots == 1


def test_log_stats_duplicates_and_invalid_records():
    stats = soak_test.LogStats()
    stats.add_records(
        [
            _record(1, 5.0),
            _record(2, 6.0),
            _record(2, 7.0),
            {"seq": None, "latency_ms": 1.0},
            "bukan dict",
        ]
    )
    seq = stats.sequence_summary()
    assert seq["count"] == 3
    assert seq["duplicates"] == 1
    assert seq["contiguous"] is False
    assert stats.invalid_records == 2


def test_log_tail_reads_incremental_and_partial_lines(tmp_path):
    path = tmp_path / "detections.jsonl"
    path.write_text("", encoding="utf-8")
    tail = soak_test.LogTail(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_record(1, 10.0)) + "\n")
        handle.write('{"seq": 2, "latency')
    records, errors = tail.read_new()
    assert [r["seq"] for r in records] == [1]
    assert errors == 0
    with path.open("a", encoding="utf-8") as handle:
        handle.write('_ms": 12.0, "result": "OK", "state": "RUNNING"}\n')
    records, errors = tail.read_new()
    assert [r["seq"] for r in records] == [2]
    assert errors == 0
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    records, errors = tail.read_new()
    assert records == []
    assert errors == 1


def test_log_tail_skips_existing_content(tmp_path):
    path = tmp_path / "detections.jsonl"
    path.write_text(json.dumps(_record(1, 10.0)) + "\n", encoding="utf-8")
    tail = soak_test.LogTail(path)
    assert tail.read_new() == ([], 0)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_record(2, 11.0)) + "\n")
    records, errors = tail.read_new()
    assert [r["seq"] for r in records] == [2]
    assert errors == 0


def test_atomic_write_json_and_parse_faults(tmp_path):
    target = tmp_path / "control.json"
    soak_test.atomic_write_json(target, {"id": "a1", "kind": "writer_stall", "duration_ms": 100})
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "id": "a1",
        "kind": "writer_stall",
        "duration_ms": 100,
    }
    assert list(tmp_path.glob("*.tmp")) == []
    assert soak_test.parse_faults("all") == list(soak_test.ALLOWED_FAULTS)
    assert soak_test.parse_faults("none") == []
    assert soak_test.parse_faults("cpu_stress, slow_hmi") == ["cpu_stress", "slow_hmi"]
    with pytest.raises(ValueError):
        soak_test.parse_faults("bogus")


def test_memory_summary_and_gate_pass_fail():
    samples = [(0.0, 100.0), (10.0, 104.0), (20.0, 103.0)]
    memory = soak_test.memory_summary(samples, 20.0)
    assert memory["samples"] == 3
    assert memory["growth_mb"] == 3.0
    assert memory["range_mb"] == 4.0
    assert memory["slope_mb_per_h"] == 540.0
    latency = {
        "count": 10,
        "p99_9_ms": 15.0,
        "max_ms": 25.0,
    }
    counters = {"missed": 0, "deadline_misses": 0}
    sequence = {"contiguous": True, "missing": 0, "duplicates": 0, "parse_errors": 0}
    scenarios = [
        {"name": "cpu_stress", "status": "pass"},
        {"name": "ml_dead", "status": "skipped_na"},
    ]
    gate = soak_test.evaluate_gate(86400.0, latency, counters, sequence, memory, scenarios)
    assert gate["all_pass"] is True
    for name, item in gate["criteria"].items():
        assert item["pass"] is True, name
    gate_short = soak_test.evaluate_gate(10.0, latency, counters, sequence, memory, scenarios)
    assert gate_short["criteria"]["duration_24h"]["pass"] is False
    assert gate_short["all_pass"] is False
    gate_slow = soak_test.evaluate_gate(
        86400.0,
        {"count": 10, "p99_9_ms": 20.1, "max_ms": 30.0},
        {"missed": 0, "deadline_misses": 0},
        sequence,
        memory,
        scenarios,
    )
    assert gate_slow["criteria"]["latency_p99_9"]["pass"] is False
    assert gate_slow["all_pass"] is False
    gate_fault = soak_test.evaluate_gate(
        86400.0,
        latency,
        {"missed": 0, "deadline_misses": 0},
        sequence,
        memory,
        [{"name": "camera_loss", "status": "inconclusive"}],
    )
    assert gate_fault["criteria"]["scenarios_all_ok"]["pass"] is False
    leaked_memory = soak_test.memory_summary([(0.0, 100.0), (10.0, 130.0)], 10.0)
    gate_memory = soak_test.evaluate_gate(
        86400.0, latency, {"missed": 0, "deadline_misses": 0}, sequence, leaked_memory, scenarios
    )
    assert gate_memory["criteria"]["memory_stable"]["pass"] is False


def test_markdown_report_contains_required_sections(tmp_path):
    report = {
        "schema": soak_test.REPORT_SCHEMA,
        "started_at": "2026-12-20T00:00:00.000+00:00",
        "finished_at": "2026-12-20T00:01:00.000+00:00",
        "duration_s": 60.0,
        "config": {
            "hmi_url": "http://127.0.0.1:8088",
            "log_file": "/app/data/logs/detections.jsonl",
            "faults": ["cpu_stress"],
        },
        "soak": {
            "latency_ms": {
                "count": 4,
                "min_ms": 1.0,
                "p50_ms": 10.0,
                "p95_ms": 20.0,
                "p99_ms": 21.0,
                "p99_9_ms": 22.0,
                "max_ms": 23.0,
                "over_20_ms": 2,
                "over_30_ms": 0,
                "histogram": [{"range_ms": "0-5", "count": 4}],
            },
            "sequence": {
                "count": 4,
                "first_seq": 1,
                "last_seq": 4,
                "missing": 0,
                "duplicates": 0,
                "parse_errors": 0,
                "contiguous": True,
            },
            "verdicts": {"OK": 4},
            "states": {"RUNNING": 4},
            "counters": {
                "missed": 0,
                "deadline_misses": 0,
                "writer_dropped": 0,
                "ring_depth_max": 0,
                "writer_queue_max": 1,
                "snapshots": 0,
            },
            "memory": {
                "samples": 2,
                "rss_start_mb": 100.0,
                "rss_end_mb": 101.0,
                "rss_min_mb": 100.0,
                "rss_max_mb": 101.0,
                "growth_mb": 1.0,
                "range_mb": 1.0,
                "slope_mb_per_h": 1.0,
            },
            "status_samples": {
                "count": 3,
                "health_ok": 3,
                "health_fail": 0,
                "status_error": 0,
                "state_counts": {"RUNNING": 3},
            },
        },
        "pid": {"pids_seen": [100]},
        "scenarios": [
            {"name": "cpu_stress", "status": "pass", "duration_s": 2.0, "details": {"k": 1}},
        ],
        "gate": {
            "all_pass": False,
            "criteria": {
                "duration_24h": {"target": ">= 86400 s", "actual": 60.0, "pass": False},
                "missed_zero": {"target": "== 0", "actual": 0, "pass": True},
            },
        },
    }
    path = tmp_path / "report.md"
    soak_test.write_markdown_report(report, path)
    text = path.read_text(encoding="utf-8")
    for needle in [
        "Ringkasan gate",
        "Histogram latency",
        "Sequence, verdict, dan counter",
        "Memori proses RT",
        "Skenario fault injection",
        "Gate keseluruhan: FAIL",
        "0-5",
        "cpu_stress",
    ]:
        assert needle in text
