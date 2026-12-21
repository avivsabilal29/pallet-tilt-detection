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


def test_choose_alternate_value_stays_aligned_and_in_range():
    exposure = {"kind": 1, "min": 200.0, "max": 38000.0, "increment": 1.0, "default": 38000.0}
    alt = soak_test.choose_alternate_value(exposure, 38000.0)
    assert alt is not None and alt != 38000.0
    assert 200.0 <= alt <= 38000.0
    assert soak_test.align_numeric_value(exposure, alt) == alt
    gain = {"kind": 2, "min": 0, "max": 360, "increment": 1, "default": 238}
    gain_alt = soak_test.choose_alternate_value(gain, 238)
    assert isinstance(gain_alt, int) and gain_alt != 238
    assert 0 <= gain_alt <= 360
    at_min = soak_test.choose_alternate_value(gain, 0)
    assert at_min is not None and at_min > 0
    assert soak_test.choose_alternate_value({"kind": 1, "min": 1.0, "max": 1.0}, 1.0) is None


def test_settings_apply_driver_alternates_changes_and_counts(monkeypatch):
    catalog = {
        "ok": True,
        "schema": {
            "exposure_us": {
                "kind": 1,
                "min": 200.0,
                "max": 38000.0,
                "increment": 1.0,
                "default": 38000.0,
                "risk": "live_safe",
            },
            "gain_raw": {
                "kind": 2,
                "min": 0,
                "max": 360,
                "increment": 1,
                "default": 238,
                "risk": "live_safe",
            },
            "exposure_auto": {
                "kind": 4,
                "min": 0,
                "max": 0,
                "increment": 0,
                "default": "Off",
                "risk": "tuning_only",
            },
            "pixel_format": {
                "kind": 4,
                "min": 0,
                "max": 0,
                "increment": 0,
                "default": "BayerRG8",
                "risk": "structural",
            },
        },
        "values": {
            "exposure_us": {"none": 38000.0},
            "gain_raw": {"none": 238},
            "exposure_auto": {"none": "Off"},
            "pixel_format": {"none": "BayerRG8"},
        },
        "mode": "live",
        "generation": 99,
    }
    posted = []

    def fake_get(url, timeout=2.0):
        assert url.endswith("/api/settings")
        return 200, catalog

    def fake_post(url, payload, timeout=2.0):
        posted.append(payload)
        return 200, {"ok": True, "state": "applied"}

    monkeypatch.setattr(soak_test, "http_get_json", fake_get)
    monkeypatch.setattr(soak_test, "http_post_json", fake_post)
    driver = soak_test.SettingsApplyDriver(
        "http://hmi", ["exposure_us", "gain_raw", "exposure_auto"], 2.0
    )
    first = driver.tick()
    second = driver.tick()
    assert first["result"] == "applied"
    assert second["result"] == "applied"
    assert len(posted) == 2
    assert [item["key"] for item in posted[0]["changes"]] == ["exposure_us", "gain_raw"]
    assert posted[0]["changes"][0]["value"] == 38000.0
    assert posted[0]["changes"][1]["value"] == 238
    assert posted[1]["changes"][0]["value"] != posted[0]["changes"][0]["value"]
    assert posted[1]["changes"][1]["value"] != posted[0]["changes"][1]["value"]
    summary = driver.summary()
    assert summary["attempts"] == 2
    assert summary["applied"] == 2
    assert summary["rejected"] == 0
    assert summary["failed"] == 0
    assert summary["timeouts"] == 0
    assert summary["catalog_errors"] == 0
    assert summary["generation"] == 99
    assert summary["mode"] == "live"
    assert summary["latency_ms"]["count"] == 2
    assert len(summary["changes_tested"]) == 2


def test_settings_apply_driver_counts_rejection_timeout_and_catalog_error(monkeypatch):
    responses = iter(
        [
            (422, {"error": "di luar rentang"}),
            (504, {"error": "settings apply timeout"}),
            (None, {"error": "connection refused"}),
            (200, {"ok": True}),
        ]
    )
    catalog = {
        "ok": True,
        "schema": {
            "gain_raw": {
                "kind": 2,
                "min": 0,
                "max": 360,
                "increment": 1,
                "default": 238,
                "risk": "live_safe",
            }
        },
        "values": {"gain_raw": {"none": 238}},
        "mode": "live",
        "generation": 7,
    }
    monkeypatch.setattr(soak_test, "http_get_json", lambda url, timeout=2.0: (200, catalog))
    monkeypatch.setattr(
        soak_test, "http_post_json", lambda url, payload, timeout=2.0: next(responses)
    )
    driver = soak_test.SettingsApplyDriver("http://hmi", ["gain_raw"], 2.0)
    for expected in ("rejected", "timeout", "failed", "applied"):
        assert driver.tick()["result"] == expected
    summary = driver.summary()
    assert summary["attempts"] == 4
    assert summary["rejected"] == 1
    assert summary["timeouts"] == 1
    assert summary["failed"] == 1
    assert summary["applied"] == 1
    assert summary["http_status_counts"] == {"422": 1, "504": 1, "error": 1, "200": 1}
    assert len(summary["errors"]) == 3

    monkeypatch.setattr(
        soak_test, "http_get_json", lambda url, timeout=2.0: (503, {"error": "down"})
    )
    bad = soak_test.SettingsApplyDriver("http://hmi", ["gain_raw"], 2.0)
    assert bad.tick()["result"] == "catalog_error"
    assert bad.summary()["catalog_errors"] == 1


def test_evaluate_gate_settings_apply_criterion():
    latency = {"count": 10, "p99_9_ms": 15.0, "max_ms": 25.0}
    counters = {"missed": 0, "deadline_misses": 0}
    sequence = {"contiguous": True, "missing": 0, "duplicates": 0, "parse_errors": 0}
    memory = soak_test.memory_summary([(0.0, 100.0), (10.0, 101.0)], 10.0)
    scenarios = [{"name": "ml_dead", "status": "skipped_na"}]
    apply_ok = {
        "enabled": True,
        "attempts": 10,
        "applied": 10,
        "rejected": 0,
        "failed": 0,
        "timeouts": 0,
        "catalog_errors": 0,
    }
    gate = soak_test.evaluate_gate(86400.0, latency, counters, sequence, memory, scenarios, apply_ok)
    assert gate["all_pass"] is True
    assert gate["criteria"]["settings_apply_ok"]["pass"] is True
    apply_bad = dict(apply_ok, rejected=1)
    gate_bad = soak_test.evaluate_gate(86400.0, latency, counters, sequence, memory, scenarios, apply_bad)
    assert gate_bad["criteria"]["settings_apply_ok"]["pass"] is False
    assert gate_bad["all_pass"] is False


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
            "apply_interval_s": 2.0,
            "apply_fields": ["exposure_us", "gain_raw"],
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
            "settings_apply": {
                "enabled": True,
                "interval_s": 2.0,
                "fields": ["exposure_us", "gain_raw"],
                "attempts": 2,
                "applied": 2,
                "rejected": 0,
                "failed": 0,
                "timeouts": 0,
                "catalog_errors": 0,
                "latency_ms": {"count": 2, "min_ms": 40.0, "p50_ms": 44.0, "max_ms": 48.0},
                "http_status_counts": {"200": 2},
                "mode": "live",
                "generation": 9,
                "last_error": None,
                "changes_tested": [{"key": "gain_raw", "base": 238, "alternate": 220}],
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
        "Memori proses RT",
        "Skenario fault injection",
        "Settings apply berkala",
        "applied: 2",
        "Request apply latency (ms)",
    ]:
        assert needle in text
