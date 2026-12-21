"""Test F3: profile store YAML, pointer aktif atomik, fallback, lock, dan audit."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from pallet_tilt import camera, profile_store, settings, shm
from pallet_tilt.config import load_config
from pallet_tilt.profile_store import (
    ProfileLockedError,
    ProfileStore,
    ProfileValidationError,
    ResolvedProfile,
    normalize_controls,
)

CAMERA = {"serial": "24173813", "model": "acA1920-40gc"}
CONTROLS = [
    {"key": "exposure_us", "selector": "none", "value": 36000.0},
    {"key": "gain_raw", "selector": "none", "value": 240},
    {"key": "balance_ratio_abs", "selector": "Red", "value": 1.75},
]


def make_store(tmp_path: Path) -> ProfileStore:
    return ProfileStore(tmp_path / "camera")


def test_save_load_list_audit_pointer_and_hash_chain(tmp_path):
    store = make_store(tmp_path)
    pointer = store.save_profile("production", CONTROLS, CAMERA, request_id=11)
    assert pointer["profile_id"] == "production"
    assert pointer["revision"] == 1
    assert len(pointer["sha256"]) == 64
    active_root = json.loads(store.active_path.read_text(encoding="utf-8"))
    assert active_root["schema_version"] == 1
    assert active_root["active"] == pointer
    assert active_root["last_good"] is None

    profile_path = store.profiles_dir / "production" / "1.yaml"
    raw = profile_path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == pointer["sha256"]
    profile = store.load_profile("production")
    assert profile["schema_version"] == 1
    assert profile["profile_id"] == "production"
    assert profile["revision"] == 1
    assert profile["camera"] == CAMERA
    assert profile["controls"] == [
        {"key": "exposure_us", "selector": "none", "value": 36000.0},
        {"key": "gain_raw", "selector": "none", "value": 240},
        {"key": "balance_ratio_abs", "selector": "Red", "value": 1.75},
    ]
    assert profile["created_at"].endswith("Z")

    second = store.save_profile("production", CONTROLS, CAMERA, request_id=12)
    assert second["revision"] == 2
    root = json.loads(store.active_path.read_text(encoding="utf-8"))
    assert root["active"] == second
    assert root["last_good"] == pointer

    listing = store.list_profiles()
    assert listing["profiles"] == {"production": [1, 2]}
    assert listing["active"] == second
    assert store.active_pointer() == second

    audit_lines = [
        json.loads(line)
        for line in store.audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(audit_lines) == 2
    required = {
        "timestamp",
        "action",
        "actor",
        "request_id",
        "mode",
        "serial",
        "profile_id",
        "revision",
        "sha256",
        "old_values",
        "new_values",
        "readback",
        "result",
        "error",
        "duration_ms",
    }
    assert required.issubset(audit_lines[0])
    assert audit_lines[0]["action"] == "save"
    assert audit_lines[0]["request_id"] == 11
    assert audit_lines[1]["request_id"] == 12
    assert audit_lines[1]["new_values"] == CONTROLS
    assert audit_lines[1]["old_values"] == CONTROLS
    assert audit_lines[1]["result"] == "ok"
    assert not list(store.root.rglob(".tmp-*"))


def test_revert_restores_last_good_and_writes_audit(tmp_path):
    store = make_store(tmp_path)
    first = store.save_profile("production", CONTROLS, CAMERA, request_id=1)
    other = CONTROLS[0:1] + [{"key": "gain_raw", "selector": "none", "value": 250}]
    second = store.save_profile("production", other, CAMERA, request_id=2)
    assert store.active_pointer()["revision"] == 2

    reverted = store.revert(request_id=3)
    assert reverted["profile_id"] == "production"
    assert reverted["revision"] == first["revision"]
    assert reverted["sha256"] == first["sha256"]
    root = json.loads(store.active_path.read_text(encoding="utf-8"))
    assert root["last_good"]["revision"] == second["revision"]
    assert store.load_profile("production", 1)["controls"] == CONTROLS
    audit = [json.loads(line) for line in store.audit_path.read_text().splitlines()]
    assert audit[-1]["action"] == "revert"
    assert audit[-1]["request_id"] == 3
    assert audit[-1]["new_values"] == CONTROLS


def test_writer_lock_rejects_second_writer(tmp_path):
    store1 = ProfileStore(tmp_path / "camera")
    store2 = ProfileStore(tmp_path / "camera")
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with store1.lock():
            entered.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(timeout=2)
    try:
        with pytest.raises(ProfileLockedError):
            with store2.lock():
                pass
        with pytest.raises(ProfileLockedError):
            with store1.lock():
                pass
    finally:
        release.set()
        thread.join(timeout=5)
    with store2.lock():
        assert True


def test_save_disk_full_keeps_old_active_and_cleans_temp(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / "camera")
    first = store.save_profile("production", CONTROLS, CAMERA)
    original_active = store.active_path.read_bytes()
    old_write = profile_store._default_write_temp

    def failing_write(path: Path, data: bytes) -> Path:
        if path.name.startswith(".tmp-"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return old_write(path, data)

    store._ops = profile_store._WriteOps(failing_write, profile_store._default_fsync_dir)
    with pytest.raises(OSError):
        store.save_profile("production", CONTROLS, CAMERA)
    assert store.active_path.read_bytes() == original_active
    assert store.active_pointer() == first
    assert store.load_profile("production", 1)["controls"] == CONTROLS
    assert not list(store.root.rglob(".tmp-*"))
    assert not (store.profiles_dir / "production" / "2.yaml").exists()


def test_save_pointer_replace_failure_keeps_old_active(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / "camera")
    first = store.save_profile("production", CONTROLS, CAMERA)
    original_active = store.active_path.read_bytes()
    original_replace = profile_store.os.replace

    def failing_replace(src, dst):
        if Path(dst).name == "active.json":
            raise OSError(errno.EIO, "simulated pointer failure")
        return original_replace(src, dst)

    monkeypatch.setattr(profile_store.os, "replace", failing_replace)
    with pytest.raises(OSError):
        store.save_profile("production", CONTROLS, CAMERA)
    monkeypatch.setattr(profile_store.os, "replace", original_replace)
    assert store.active_path.read_bytes() == original_active
    assert store.active_pointer() == first
    assert store.load_profile("production", 1)["controls"] == CONTROLS
    assert not (store.profiles_dir / "production" / "2.yaml").exists()
    assert not list(store.root.rglob(".tmp-*"))


def test_resolve_falls_back_to_last_good_then_yaml(tmp_path):
    store = make_store(tmp_path)
    first = store.save_profile("production", CONTROLS, CAMERA)
    second_controls = CONTROLS[0:1] + [{"key": "gain_raw", "selector": "none", "value": 250}]
    second = store.save_profile("production", second_controls, CAMERA)
    resolved = store.resolve_for_camera("24173813", "acA1920-40gc")
    assert isinstance(resolved, ResolvedProfile)
    assert resolved.source == "active"
    assert resolved.profile is not None
    assert resolved.profile["revision"] == second["revision"]
    assert resolved.profile["controls"] == second_controls

    # Hash active rusak: file diubah setelah pointer ditulis.
    active_file = store.profiles_dir / "production" / "2.yaml"
    active_file.write_text(active_file.read_text() + "# rusak\n", encoding="utf-8")
    resolved = store.resolve_for_camera("24173813", "acA1920-40gc")
    assert resolved.source == "last_good"
    assert resolved.profile is not None
    assert resolved.profile["revision"] == first["revision"]
    assert resolved.profile["controls"] == CONTROLS
    assert resolved.warnings

    active_file.unlink()
    resolved = store.resolve_for_camera("24173813", "acA1920-40gc")
    assert resolved.source == "last_good"
    assert resolved.profile["revision"] == 1

    (store.profiles_dir / "production" / "1.yaml").unlink()
    resolved = store.resolve_for_camera("24173813", "acA1920-40gc")
    assert resolved.source == "none"
    assert resolved.profile is None

    store.save_profile("production", CONTROLS, CAMERA)
    mismatched = store.resolve_for_camera("99999999", "acA1920-40gc")
    assert mismatched.source == "none"
    assert mismatched.profile is None


def test_resolve_serial_or_schema_mismatch_falls_back(tmp_path):
    store = make_store(tmp_path)
    first = store.save_profile("production", CONTROLS, CAMERA)
    store.save_profile("production", CONTROLS[0:1], CAMERA)
    second_path = store.profiles_dir / "production" / "2.yaml"
    by_path = store.load_profile("production", 2)
    # Invalid schema but hash valid: ganti file dan pointer sha.
    second_path.write_text(
        second_path.read_text(encoding="utf-8").replace("schema_version: 1", "schema_version: 2"),
        encoding="utf-8",
    )
    root = json.loads(store.active_path.read_text(encoding="utf-8"))
    root["active"]["sha256"] = hashlib.sha256(second_path.read_bytes()).hexdigest()
    store.active_path.write_text(json.dumps(root, indent=2) + "\n", encoding="utf-8")
    resolved = store.resolve_for_camera("24173813", "acA1920-40gc")
    assert resolved.source == "last_good"
    assert resolved.profile["revision"] == first["revision"]
    assert by_path["revision"] == 2


def test_validation_rejects_non_production_or_invalid_controls():
    with pytest.raises(ProfileValidationError):
        normalize_controls([])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "pixel_format", "selector": "none", "value": "BayerRG8"}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "temperature_abs", "selector": "none", "value": 300.0}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "exposure_auto", "selector": "none", "value": "Off"}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "balance_white_auto", "selector": "none", "value": "Continuous"}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "exposure_us", "selector": "none", "value": 38001.0}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "balance_ratio_abs", "selector": "Red", "value": 1.70}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "balance_ratio_abs", "selector": "none", "value": 1.75}])
    with pytest.raises(ProfileValidationError):
        normalize_controls(CONTROLS + CONTROLS[0:1])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "exposure_us", "selector": "none", "value": 38000.0}], fps_cap=30.0)
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"key": "tidak_ada", "selector": "none", "value": 1}])
    with pytest.raises(ProfileValidationError):
        normalize_controls([{"selector": "none", "value": 1}])

    store = make_store(Path(pytest.importorskip("tempfile").mkdtemp()))
    with pytest.raises(ProfileValidationError):
        store.save_profile("../escape", CONTROLS, CAMERA)
    with pytest.raises(ProfileValidationError):
        store.save_profile("production", CONTROLS, {"serial": "", "model": "acA1920-40gc"})


def test_controls_include_six_color_sectors_and_rgb():
    controls = [
        {"key": "balance_ratio_raw", "selector": color, "value": 65}
        for color in ("Red", "Green", "Blue")
    ] + [
        {"key": "color_adjustment_saturation", "selector": color, "value": 1.0234375}
        for color in ("Red", "Yellow", "Green", "Cyan", "Blue", "Magenta")
    ]
    normalized = normalize_controls(controls)
    assert [item["selector"] for item in normalized[:3]] == ["Red", "Green", "Blue"]
    assert len([item for item in normalized if item["key"] == "color_adjustment_saturation"]) == 6


def test_default_config_has_profile_dir_under_data_dir(tmp_path):
    config_path = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
    cfg = load_config(config_path)
    assert cfg.data.profile_dir == "camera"
    assert Path(cfg.data.dir) / cfg.data.profile_dir == Path("/app/data/camera")


def _rt_core_binary() -> Path:
    binary = Path(os.environ.get("PALLET_RT_CORE_BIN", "/app/bin/rt-core"))
    if not binary.is_file():
        pytest.skip("rt-core binary tidak tersedia di environment ini")
    pytest.importorskip("pypylon")
    return binary


def _camera_identity():
    infos = camera.enumerate_devices(retries=1, delay=0.2)
    if not infos:
        pytest.skip("kamera tidak terhubung untuk gate profil")
    info = infos[0]
    return {"serial": str(info.GetSerialNumber()), "model": str(info.GetModelName())}


def _rt_env(tmp_path: Path, data_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "APP_CONFIG": str(Path(__file__).resolve().parents[1] / "configs" / "default.yaml"),
            "PALLET_SHM_RESULT": str(tmp_path / "result.shm"),
            "PALLET_SHM_PREVIEW": str(tmp_path / "preview.shm"),
            "PALLET_SHM_CAPTURE": str(tmp_path / "capture.shm"),
            "PALLET_SHM_SETTINGS": str(tmp_path / "settings.shm"),
            "RT_FAULT_CONTROL_FILE": "",
        }
    )
    return env


def _rt_command(
    binary: Path, tmp_path: Path, data_dir: Path, frames: int, *, fault: Path | None = None
) -> list[str]:
    config = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
    command = [
        str(binary),
        "--config",
        str(config),
        "--frames",
        str(frames),
        "--data-dir",
        str(data_dir),
        "--result-path",
        str(tmp_path / "result.shm"),
        "--preview-path",
        str(tmp_path / "preview.shm"),
        "--roi",
        "top",
        "--timeout-ms",
        "1500",
        "--reconnect-delay",
        "0.5",
    ]
    if fault is not None:
        command += ["--fault-control-file", str(fault)]
    return command


def _wait_for_snapshot(control: shm.SettingsControl, process: subprocess.Popen, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshot = control.read_snapshot()
        if snapshot is not None and int(snapshot["generation"]) > 0:
            return snapshot
        if process.poll() is not None:
            break
        time.sleep(0.02)
    return None


def _snapshot_value(snapshot, key: str):
    spec = settings.schema_public()[key]
    target_field = int(spec["field_id"])
    selector_id = settings.selector_id_for("none")
    for entry in snapshot["entries"]:
        if int(entry.field_id) == target_field and int(entry.selector_id) == selector_id:
            return settings.value_of(entry)
    return None


def test_rt_core_profile_persists_across_restart(tmp_path):
    binary = _rt_core_binary()
    identity = _camera_identity()
    data_dir = tmp_path / "data"
    store = ProfileStore(data_dir / "camera")
    controls = [
        {"key": "exposure_us", "selector": "none", "value": 33000.0},
        {"key": "gain_raw", "selector": "none", "value": 245},
    ]
    store.save_profile("production", controls, identity, request_id=1)
    for run in range(2):
        if run == 1 and (tmp_path / "settings.shm").exists():
            (tmp_path / "settings.shm").unlink()
        env = _rt_env(tmp_path, data_dir)
        command = _rt_command(binary, tmp_path, data_dir, 40)
        process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        control = shm.SettingsControl(tmp_path / "settings.shm")
        try:
            snapshot = _wait_for_snapshot(control, process)
            if snapshot is None:
                stdout, stderr = process.communicate(timeout=5)
                pytest.fail(f"snapshot tidak siap run {run}:\n{stdout}\n{stderr}")
            assert _snapshot_value(snapshot, "exposure_us") == pytest.approx(33000.0)
            assert int(_snapshot_value(snapshot, "gain_raw")) == 245
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stdout + stderr
            assert "settings profile source=active" in stderr
            log_path = data_dir / "logs" / "detections.jsonl"
            records = [json.loads(line) for line in log_path.read_text().splitlines()
                       if line.strip()]
            assert len(records) == (run + 1) * 40
            assert records[0]["exposure_us"] == pytest.approx(33000.0)
            assert records[0]["gain"] == 245
            assert records[-1]["exposure_us"] == pytest.approx(33000.0)
            assert records[-1]["gain"] == 245
        finally:
            control.close()
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)


def test_rt_core_profile_reconnect_reloads_values(tmp_path):
    binary = _rt_core_binary()
    identity = _camera_identity()
    data_dir = tmp_path / "data"
    store = ProfileStore(data_dir / "camera")
    controls = [
        {"key": "exposure_us", "selector": "none", "value": 33000.0},
        {"key": "gain_raw", "selector": "none", "value": 245},
    ]
    store.save_profile("production", controls, identity, request_id=1)
    fault_path = tmp_path / "rt_fault.json"
    env = _rt_env(tmp_path, data_dir)
    command = _rt_command(binary, tmp_path, data_dir, 150, fault=fault_path)
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    control = shm.SettingsControl(tmp_path / "settings.shm")
    try:
        snapshot = _wait_for_snapshot(control, process)
        if snapshot is None:
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"snapshot awal tidak siap:\n{stdout}\n{stderr}")
        initial_seq = int(snapshot["seq"])
        assert _snapshot_value(snapshot, "exposure_us") == pytest.approx(33000.0)
        fault_path.write_text(
            json.dumps({"id": "loss-1", "kind": "camera_loss", "duration_ms": 300}),
            encoding="utf-8",
        )
        reconnect_seq = initial_seq
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and process.poll() is None:
            current = control.read_snapshot()
            if current is not None:
                reconnect_seq = int(current["seq"])
                if reconnect_seq > initial_seq:
                    break
            time.sleep(0.02)
        assert reconnect_seq > initial_seq, "snapshot tidak diperbarui setelah reconnect"
        after = control.read_snapshot()
        assert after is not None
        assert _snapshot_value(after, "exposure_us") == pytest.approx(33000.0)
        assert int(_snapshot_value(after, "gain_raw")) == 245
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stdout + stderr
        assert "rt: camera error" in stderr
        log_path = data_dir / "logs" / "detections.jsonl"
        records = [json.loads(line) for line in log_path.read_text().splitlines()
                   if line.strip()]
        assert len(records) == 150
        assert records[-1]["exposure_us"] == pytest.approx(33000.0)
        assert records[-1]["gain"] == 245
    finally:
        control.close()
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


def test_rt_core_profile_corrupt_falls_back_to_yaml(tmp_path):
    binary = _rt_core_binary()
    identity = _camera_identity()
    data_dir = tmp_path / "data"
    store = ProfileStore(data_dir / "camera")
    controls = [
        {"key": "exposure_us", "selector": "none", "value": 33000.0},
        {"key": "gain_raw", "selector": "none", "value": 245},
    ]
    store.save_profile("production", controls, identity, request_id=1)
    store.active_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active": {
                    "profile_id": "production",
                    "revision": 1,
                    "sha256": "0" * 64,
                    "applied_at": "2026-12-21T00:00:00Z",
                },
                "last_good": None,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    env = _rt_env(tmp_path, data_dir)
    command = _rt_command(binary, tmp_path, data_dir, 30)
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    control = shm.SettingsControl(tmp_path / "settings.shm")
    try:
        snapshot = _wait_for_snapshot(control, process)
        if snapshot is None:
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"snapshot fallback tidak siap:\n{stdout}\n{stderr}")
        assert _snapshot_value(snapshot, "exposure_us") == pytest.approx(38000.0)
        assert int(_snapshot_value(snapshot, "gain_raw")) == 238
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stdout + stderr
        assert "settings profile fallback YAML" in stderr
    finally:
        control.close()
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


def test_configs_read_only_when_container_mounts_ro():
    configs = Path("/app/configs")
    if not configs.is_dir():
        pytest.skip("bukan environment container dengan /app/configs")
    with pytest.raises(OSError):
        with open(configs / ".write_probe", "w", encoding="utf-8"):
            pass
