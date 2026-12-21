"""Test F4: API HMI settings, mode, profil, event, dan fallback status."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from pallet_tilt import hmi, settings, shm
from pallet_tilt.config import load_config

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
META = {
    "device_model": "acA1920-40gc",
    "device_serial": "24173813",
    "device_firmware": "fw-1",
}


def _base_entries():
    return [
        settings.make_entry("exposure_us", 38000.0),
        settings.make_entry("gain_raw", 238),
        settings.make_entry("balance_ratio_abs", 1.0, "Red"),
        settings.make_entry("balance_ratio_abs", 1.0, "Green"),
        settings.make_entry("balance_ratio_abs", 1.0, "Blue"),
        settings.make_entry("gamma_enable", True),
        settings.make_entry("light_source_selector", "Daylight"),
    ]


def _make_app(tmp_path: Path, *, timeout_s: float = 2.5, snapshot: bool = True,
              generation: int = 11):
    cfg = load_config(DEFAULT_PATH)
    settings_path = tmp_path / "settings.shm"
    result_path = tmp_path / "result.shm"
    preview_path = tmp_path / "preview.shm"
    capture_path = tmp_path / "capture.shm"
    data_dir = tmp_path / "data"
    if snapshot:
        _init_snapshot(settings_path, generation)
    app = hmi.create_app(
        config=cfg,
        result_path=result_path,
        preview_path=preview_path,
        capture_path=capture_path,
        settings_path=settings_path,
        data_dir=data_dir,
        capture_timeout_s=0.2,
        settings_timeout_s=timeout_s,
    )
    return app, settings_path, data_dir


def _init_snapshot(path: Path, generation: int, entries=None) -> shm.SettingsControl:
    control = shm.SettingsControl(path, reset=True)
    control.initialize(generation)
    control.write_snapshot(
        generation,
        {**META, "captured_at_ns": time.monotonic_ns()},
        entries if entries is not None else _base_entries(),
    )
    control.close()
    return shm.SettingsControl(path)


def _merge(entries, changed):
    merged = list(entries)
    for entry in changed:
        for index, current in enumerate(merged):
            if (int(current.field_id), int(current.selector_id)) == (
                int(entry.field_id),
                int(entry.selector_id),
            ):
                merged[index] = entry
                break
        else:
            merged.append(entry)
    return merged


class _Responder:
    def __init__(self, path: Path, generation: int, *, delay_s: float = 0.0,
                 state: int = shm.SETTINGS_ACK_APPLIED, error_code: int = 0,
                 entries_override=None, restart_generation: int | None = None):
        self.path = path
        self.generation = generation
        self.delay_s = delay_s
        self.state = state
        self.error_code = error_code
        self.entries_override = entries_override
        self.restart_generation = restart_generation
        self.stop_event = threading.Event()
        self.requests: list[dict] = []
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=2.0)

    def _run(self):
        last_id = 0
        with shm.SettingsControl(self.path) as control:
            while not self.stop_event.is_set():
                request = control.read_request()
                if request is not None and int(request["request_id"]) != last_id:
                    last_id = int(request["request_id"])
                    self.requests.append(request)
                    if self.delay_s > 0:
                        self.stop_event.wait(self.delay_s)
                    if self.restart_generation is not None:
                        control.initialize(self.restart_generation)
                        control.write_snapshot(
                            self.restart_generation,
                            {**META, "captured_at_ns": time.monotonic_ns()},
                            _base_entries(),
                        )
                        continue
                    entries = request["entries"]
                    if self.state == shm.SETTINGS_ACK_APPLIED:
                        control.write_snapshot(
                            self.generation,
                            {**META, "captured_at_ns": time.monotonic_ns()},
                            _merge(_base_entries(), entries),
                        )
                        control.write_ack(
                            int(request["request_id"]),
                            self.generation,
                            shm.SETTINGS_ACK_APPLIED,
                            0,
                            entries if self.entries_override is None else self.entries_override,
                        )
                    else:
                        control.write_ack(
                            int(request["request_id"]),
                            self.generation,
                            self.state,
                            self.error_code,
                            entries if self.entries_override is None else self.entries_override,
                        )
                self.stop_event.wait(0.01)


def test_settings_unavailable_without_rt_snapshot(tmp_path):
    app, _, _ = _make_app(tmp_path, snapshot=False)
    with TestClient(app) as client:
        assert client.get("/api/settings").status_code == 503
        assert client.post("/api/settings/apply", json={"changes": []}).status_code == 503
        assert client.post("/api/settings/mode", json={"mode": "tuning"}).status_code == 503
        assert client.post("/api/profiles/save", json={"profile_id": "production"}).status_code == 503


def test_settings_get_returns_schema_actual_values_and_mode(tmp_path):
    app, settings_path, _ = _make_app(tmp_path, generation=42)
    with TestClient(app) as client:
        response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["generation"] == 42
    assert body["mode"] == "live"
    assert len(body["schema"]) == 43
    assert body["schema"]["exposure_us"]["group"] == "image_lighting"
    assert body["values"]["exposure_us"]["none"] == pytest.approx(38000.0)
    assert body["values"]["gain_raw"]["none"] == 238
    assert body["values"]["balance_ratio_abs"]["Red"] == pytest.approx(1.0)
    assert body["device"]["model"] == "acA1920-40gc"
    assert body["device"]["serial"] == "24173813"
    assert body["snapshot_seq"] == 1
    assert body["active_profile"] is None
    assert settings_path.exists()


def test_settings_apply_success_readback_and_validation(tmp_path):
    app, settings_path, _ = _make_app(tmp_path, generation=7)
    responder = _Responder(settings_path, 7).start()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/settings/apply",
                json={
                    "changes": [
                        {"key": "exposure_us", "selector": "none", "value": 36000.0},
                        {"key": "gain_raw", "selector": "none", "value": 240},
                    ]
                },
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["ok"] is True
            assert payload["state"] == "applied"
            assert payload["error_code"] == 0
            assert payload["entries"][0]["key"] == "exposure_us"
            assert payload["entries"][0]["value"] == pytest.approx(36000.0)
            assert payload["entries"][1]["value"] == 240
            assert payload["snapshot_seq"] >= 2
            assert payload["values"]["exposure_us"]["none"] == pytest.approx(36000.0)
            assert payload["values"]["gain_raw"]["none"] == 240

            for bad_changes in (
                [{"key": "exposure_us", "selector": "none", "value": 38001.0}],
                [{"key": "gain_raw", "selector": "none", "value": 1}] * 5,
                [{"key": "gain_raw", "selector": "none", "value": 1}] * 2,
                [{"key": "tidak_ada", "selector": "none", "value": 1}],
                [{"key": "exposure_auto", "selector": "none", "value": "Continuous"}],
            ):
                bad = client.post("/api/settings/apply", json={"changes": bad_changes})
                assert bad.status_code == 422, bad.text
                assert bad.json()["ok"] is False
            bad_mode = client.post(
                "/api/settings/apply",
                json={"mode": "tuning", "changes": [{"key": "gain_raw", "value": 240}]},
            )
            assert bad_mode.status_code == 409
            assert len(responder.requests) == 1
    finally:
        responder.stop()


def test_settings_apply_single_flight_and_timeout(tmp_path):
    app, settings_path, _ = _make_app(tmp_path, timeout_s=0.15, generation=5)
    with TestClient(app) as client:
        ctx = app.state.ctx
        assert ctx.settings_lock.acquire(blocking=False)
        try:
            busy = client.post(
                "/api/settings/apply",
                json={"changes": [{"key": "gain_raw", "value": 240}]},
            )
            assert busy.status_code == 409
        finally:
            ctx.settings_lock.release()
        timeout = client.post(
            "/api/settings/apply",
            json={"changes": [{"key": "gain_raw", "value": 240}]},
        )
        assert timeout.status_code == 504, timeout.text
        assert "timeout" in timeout.json()["error"]

    app2, settings_path2, _ = _make_app(tmp_path / "concurrent", timeout_s=1.0, generation=6)
    responder = _Responder(settings_path2, 6, delay_s=0.25).start()
    try:
        async def _concurrent():
            transport = httpx.ASGITransport(app=app2)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = asyncio.create_task(
                    client.post(
                        "/api/settings/apply",
                        json={"changes": [{"key": "gain_raw", "value": 240}]},
                    )
                )
                await asyncio.sleep(0.05)
                second = await client.post(
                    "/api/settings/apply",
                    json={"changes": [{"key": "gain_raw", "value": 241}]},
                )
                return await first, second

        first_response, second_response = asyncio.run(_concurrent())
        assert first_response.status_code == 200
        assert second_response.status_code == 409
        assert len(responder.requests) == 1
    finally:
        responder.stop()

    app3, settings_path3, _ = _make_app(tmp_path / "restart", timeout_s=1.0, generation=8)
    responder_restart = _Responder(
        settings_path3, 8, delay_s=0.05, restart_generation=9
    ).start()
    try:
        with TestClient(app3) as client:
            restarted = client.post(
                "/api/settings/apply",
                json={"changes": [{"key": "gain_raw", "value": 240}]},
            )
            assert restarted.status_code == 503, restarted.text
            assert "RT restarted" in restarted.json()["error"]
    finally:
        responder_restart.stop()


def test_settings_mode_tuning_apply_and_generation_reset(tmp_path):
    app, settings_path, _ = _make_app(tmp_path, generation=9)
    responder = _Responder(settings_path, 9).start()
    try:
        with TestClient(app) as client:
            assert client.post("/api/settings/mode", json={"mode": "tidak"}).status_code == 422
            response = client.post("/api/settings/mode", json={"mode": "tuning"})
            assert response.status_code == 200
            assert response.json()["mode"] == "tuning"
            assert client.get("/api/settings").json()["mode"] == "tuning"
            assert (
                client.post("/api/profiles/save", json={"profile_id": "production"}).status_code
                == 409
            )
            applied = client.post(
                "/api/settings/apply",
                json={
                    "changes": [
                        {"key": "exposure_auto", "selector": "none", "value": "Continuous"},
                        {"key": "gain_raw", "selector": "none", "value": 240},
                    ]
                },
            )
            assert applied.status_code == 200, applied.text
            assert applied.json()["mode"] == "tuning"

            assert client.post("/api/settings/mode", json={"mode": "live"}).status_code == 200
            assert client.get("/api/settings").json()["mode"] == "live"

            # Restart RT: generation baru harus mengembalikan mode ke live.
            assert client.post("/api/settings/mode", json={"mode": "tuning"}).status_code == 200
            with shm.SettingsControl(settings_path) as control:
                control.initialize(10)
                control.write_snapshot(
                    10,
                    {**META, "captured_at_ns": time.monotonic_ns()},
                    _base_entries(),
                )
            after_restart = client.get("/api/settings").json()
            assert after_restart["generation"] == 10
            assert after_restart["mode"] == "live"

            assert app.state.ctx.settings_lock.acquire(blocking=False)
            try:
                busy = client.post("/api/settings/mode", json={"mode": "tuning"})
                assert busy.status_code == 409
            finally:
                app.state.ctx.settings_lock.release()
    finally:
        responder.stop()


def test_events_endpoint_tails_bounded_log(tmp_path):
    app, _, data_dir = _make_app(tmp_path)
    log_path = data_dir / "logs" / "detections.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for index in range(1, 501):
        lines.append(
            json.dumps(
                {"seq": index, "result": "OK", "tilt_deg": 0.2, "reason_text": "dalam batas"}
            )
        )
    lines.insert(20, "{broken json")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with TestClient(app) as client:
        response = client.get("/api/events", params={"limit": 5})
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["count"] == 5
        assert [item["seq"] for item in payload["events"]] == [496, 497, 498, 499, 500]
        bounded = client.get("/api/events", params={"limit": 500, "max_bytes": 1024})
        bounded_payload = bounded.json()
        assert bounded_payload["bytes_read"] <= 1024
        assert bounded_payload["truncated"] is True
        assert bounded_payload["count"] < 500
        assert client.get("/api/events", params={"limit": 0}).status_code == 422
        assert client.get("/api/events", params={"limit": 501}).status_code == 422
        assert client.get("/api/events", params={"max_bytes": 0}).status_code == 422


def test_auto_calibration_runs_in_tuning_and_commits_default(tmp_path):
    app, settings_path, _ = _make_app(tmp_path, generation=5)
    responder = _Responder(settings_path, 5).start()
    try:
        with TestClient(app) as client:
            live = client.post("/api/profiles/auto-calibrate", json={})
            assert live.status_code == 409
            assert client.post("/api/settings/mode", json={"mode": "tuning"}).status_code == 200
            response = client.post("/api/profiles/auto-calibrate", json={"settle_s": 0.01})
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["auto_calibration"] is True
            assert payload["saved_default"] is False
            assert payload["mode"] == "tuning"
            assert client.get("/api/profiles").json()["profiles"] == {}
            keys = [
                settings.spec_for(int(entry.field_id)).key
                for request in responder.requests
                for entry in request["entries"]
            ]
            assert "exposure_auto" in keys
            assert "gain_auto" in keys
            assert "balance_white_auto" in keys
            commit = client.post("/api/profiles/auto-calibrate", json={"commit": True})
            assert commit.status_code == 200, commit.text
            assert commit.json()["active"]["profile_id"] == "default"
            assert commit.json()["active"]["revision"] == 1
            assert client.get("/api/profiles").json()["profiles"] == {"default": [1]}
            again = client.post("/api/profiles/auto-calibrate", json={"commit": True})
            assert again.status_code == 409
    finally:
        responder.stop()


def test_profiles_save_list_load_revert_and_errors(tmp_path):
    app, settings_path, data_dir = _make_app(tmp_path, generation=5)
    store = app.state.ctx.get_profile_store()
    with TestClient(app) as client:
        missing = client.post("/api/profiles/load", json={"profile_id": "production"})
        assert missing.status_code == 404
        bad_id = client.post("/api/profiles/save", json={"profile_id": "../escape"})
        assert bad_id.status_code == 422

        saved = client.post("/api/profiles/save", json={"profile_id": "production"})
        assert saved.status_code == 201, saved.text
        pointer1 = saved.json()["active"]
        assert pointer1["profile_id"] == "production"
        assert pointer1["revision"] == 1
        saved2 = client.post("/api/profiles/save", json={"profile_id": "production"})
        assert saved2.status_code == 201
        pointer2 = saved2.json()["active"]
        assert pointer2["revision"] == 2
        profile_path = data_dir / "camera" / "profiles" / "production" / "1.yaml"
        assert profile_path.is_file()
        assert len(saved.json()["controls"]) >= 3
        listing = client.get("/api/profiles")
        assert listing.status_code == 200
        assert listing.json()["profiles"] == {"production": [1, 2]}
        assert listing.json()["active"] == pointer2

        responder = _Responder(settings_path, 5).start()
        try:
            loaded = client.post(
                "/api/profiles/load",
                json={"profile_id": "production", "revision": 1},
            )
            assert loaded.status_code == 200, loaded.text
            payload = loaded.json()
            assert payload["ok"] is True
            assert payload["active"]["revision"] == 1
            assert payload["profile_id"] == "production"
            assert payload["revision"] == 1
            assert len(responder.requests) == 2
            assert [len(req["entries"]) for req in responder.requests] == [4, 3]
        finally:
            responder.stop()

        reverted = client.post("/api/profiles/revert")
        assert reverted.status_code == 200, reverted.text
        # Load rev1 menjadikan rev2 sebagai last_good; revert mengembalikan rev2.
        assert reverted.json()["active"]["revision"] == 2
        assert len(store.list_profiles()["profiles"]["production"]) == 2

        mismatch = store.save_profile(
            "other-camera",
            saved.json()["controls"],
            {"serial": "99999999", "model": "acA1920-40gc"},
        )
        assert mismatch["profile_id"] == "other-camera"
        mismatch_load = client.post("/api/profiles/load", json={"profile_id": "other-camera"})
        assert mismatch_load.status_code == 422
        assert "tidak cocok" in mismatch_load.json()["error"]
        assert client.post("/api/profiles/load", json={"profile_id": "production", "revision": 999}).status_code == 404
        assert client.post("/api/profiles/load", json={"profile_id": 5}).status_code == 422

        assert app.state.ctx.settings_lock.acquire(blocking=False)
        try:
            assert client.post("/api/profiles/save", json={"profile_id": "production"}).status_code == 409
            assert client.post("/api/profiles/revert").status_code == 409
        finally:
            app.state.ctx.settings_lock.release()


def test_profile_load_chunks_large_profile(tmp_path):
    app, settings_path, data_dir = _make_app(tmp_path, generation=6)
    store = app.state.ctx.get_profile_store()
    controls = [
        {"key": "exposure_us", "selector": "none", "value": 36000.0},
        {"key": "gain_raw", "selector": "none", "value": 240},
        {"key": "black_level_raw", "selector": "none", "value": 10},
        {"key": "digital_shift", "selector": "none", "value": 1},
        {"key": "balance_ratio_abs", "selector": "Red", "value": 1.25},
        {"key": "balance_ratio_abs", "selector": "Green", "value": 1.5},
    ]
    store.save_profile("production", controls, {"serial": META["device_serial"], "model": META["device_model"]})
    responder = _Responder(settings_path, 6).start()
    try:
        with TestClient(app) as client:
            loaded = client.post("/api/profiles/load", json={"profile_id": "production"})
            assert loaded.status_code == 200, loaded.text
            assert len(responder.requests) == 2
            assert [len(req["entries"]) for req in responder.requests] == [4, 2]
            assert len(loaded.json()["entries"]) == 6
    finally:
        responder.stop()
    assert (data_dir / "camera" / "active.json").is_file()


def test_hmi_source_does_not_import_pypylon():
    source = (Path(__file__).resolve().parents[1] / "src" / "pallet_tilt" / "hmi.py").read_text(
        encoding="utf-8"
    )
    lower = source.lower()
    assert "import pypylon" not in lower
    assert "from pypylon" not in lower
