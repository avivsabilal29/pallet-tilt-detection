"""HMI web FastAPI: halaman status, WebSocket pull, MJPEG cadangan, /status, /health."""

from __future__ import annotations

import asyncio
import json
import math
import struct
import time
import threading
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from . import settings, shm
from .config import Config, load_config
from .profile_store import ProfileLockedError, ProfileStore, ProfileStoreError, ProfileValidationError

VERDICT_NAMES = {0: "OK", 1: "NG", 2: "NO_DETECTION", 3: "FAILSAFE"}
WEB_DIR = Path(__file__).resolve().parent / "web"


class FpsTracker:
    """Perkiraan fps dari kenaikan seq pada jendela waktu singkat."""

    def __init__(self, window_s: float = 2.0):
        self.window_s = float(window_s)
        self.samples: deque[tuple[int, int]] = deque()
        self._last_seq: int | None = None
        self._last_fps = 0.0

    def update(self, seq: int | None, now_ns: int) -> float:
        if seq is None:
            return 0.0
        seq = int(seq)
        if self._last_seq is not None and seq < self._last_seq:
            self.samples.clear()
        if seq == self._last_seq and self.samples:
            return self._last_fps
        self._last_seq = seq
        self.samples.append((now_ns, seq))
        cutoff = now_ns - int(self.window_s * 1e9)
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        if len(self.samples) < 2:
            self._last_fps = 0.0
            return 0.0
        t0, s0 = self.samples[0]
        t1, s1 = self.samples[-1]
        dt = (t1 - t0) / 1e9
        self._last_fps = max(0.0, (s1 - s0) / dt) if dt > 0 else 0.0
        return self._last_fps

    @property
    def last_fps(self) -> float:
        return self._last_fps


@dataclass
class HmiContext:
    config_path: str | None = None
    config: Config | None = None
    result_path: str | Path = shm.DEFAULT_RESULT_PATH
    preview_path: str | Path = shm.DEFAULT_PREVIEW_PATH
    capture_path: str | Path = shm.DEFAULT_CAPTURE_PATH
    settings_path: str | Path = field(default_factory=shm.settings_path_from_env)
    capture_timeout_s: float = 2.5
    settings_timeout_s: float = 2.5
    data_dir: str | Path | None = None
    frame_timeout_s: float = 5.0
    heartbeat_timeout_s: float = 5.0
    capture_lock: threading.Lock = field(default_factory=threading.Lock)
    settings_lock: threading.Lock = field(default_factory=threading.Lock)
    settings_state_lock: threading.Lock = field(default_factory=threading.Lock)
    settings_mode: str = "live"
    settings_generation: int = 0
    auto_calibration_pending: bool = False
    auto_calibration_generation: int = 0
    fps_tracker: FpsTracker = field(default_factory=FpsTracker)
    _profile_store: ProfileStore | None = field(default=None, repr=False)

    def get_config(self) -> Config:
        if self.config is None:
            self.config = load_config(self.config_path)
        return self.config

    def get_profile_store(self) -> ProfileStore:
        if self._profile_store is None:
            cfg = self.get_config()
            base = Path(self.data_dir) if self.data_dir is not None else Path(cfg.data.dir)
            self._profile_store = ProfileStore(
                base / cfg.data.profile_dir, fps_cap=cfg.camera.fps_cap
            )
        return self._profile_store


def _collect(ctx: HmiContext) -> dict:
    now_ns = time.monotonic_ns()
    result_reader = shm.ShmResultReader(ctx.result_path)
    result = result_reader.read()
    health = result_reader.read_health()
    preview_reader = shm.ShmPreviewReader(ctx.preview_path)
    preview = preview_reader.read()
    heartbeat_ns = preview.heartbeat_ns if preview is not None else preview_reader.heartbeat_ns()
    rt_alive = (
        heartbeat_ns is not None
        and 0 <= now_ns - heartbeat_ns <= int(ctx.heartbeat_timeout_s * 1e9)
    )
    frame_age_s = None
    frame_fresh = False
    if result is not None:
        age_ns = now_ns - int(result.ts_decision_ns)
        frame_age_s = max(0.0, age_ns / 1e9)
        frame_fresh = age_ns <= int(ctx.frame_timeout_s * 1e9) and age_ns >= int(-1e9)
    rt_degraded = bool(health and int(health["state"]) == shm.RESULT_STATE_DEGRADED)
    if not rt_alive:
        state = "NO_DATA"
    elif rt_degraded or not frame_fresh:
        state = "DEGRADED"
    else:
        state = "RUNNING"
    return {
        "now_ns": now_ns,
        "result": result,
        "health": health,
        "rt_degraded": rt_degraded,
        "preview": preview,
        "heartbeat_ns": heartbeat_ns,
        "rt_alive": rt_alive,
        "frame_age_s": frame_age_s,
        "frame_fresh": frame_fresh,
        "state": state,
    }


def _status_dict(ctx: HmiContext) -> dict:
    data = _collect(ctx)
    now_ns = data["now_ns"]
    result = data["result"]
    frame_age_s = data["frame_age_s"]

    tilt_deg = None
    offset_px = None
    result_name = None
    timestamp = None
    seq = None
    latency_ms = None
    if result is not None:
        seq = int(result.seq)
        latency_ms = round(float(result.latency_ms), 2)
        tilt_deg = None if math.isnan(result.tilt_deg) else round(float(result.tilt_deg), 3)
        if not (math.isnan(result.offset_x_px) or math.isnan(result.offset_y_px)):
            offset_px = [
                round(float(result.offset_x_px), 2),
                round(float(result.offset_y_px), 2),
            ]
        result_name = VERDICT_NAMES.get(int(result.verdict), "UNKNOWN")
        age_s = max(0.0, (now_ns - int(result.ts_decision_ns)) / 1e9)
        ts_wall = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        timestamp = ts_wall.isoformat(timespec="milliseconds")

    fps = ctx.fps_tracker.update(seq, now_ns)
    health = data["health"] or {}
    cfg = ctx.get_config()
    return {
        "tilt_deg": tilt_deg,
        "offset_px": offset_px,
        "result": result_name,
        "fps": round(fps, 1),
        "timestamp": timestamp,
        "camera_connected": bool(data["frame_fresh"]),
        "state": data["state"],
        "seq": seq,
        "latency_ms": latency_ms,
        "age_ms": None if frame_age_s is None else round(frame_age_s * 1000.0, 1),
        "rt_alive": bool(data["rt_alive"]),
        "rt_state": health.get("state_name"),
        "missed": health.get("missed"),
        "deadline_misses": health.get("deadline_misses"),
        "writer_dropped": health.get("writer_dropped"),
        "ring_depth": health.get("ring_depth"),
        "writer_queue": health.get("writer_queue"),
        "thresholds": {
            "max_tilt_deg": cfg.pipeline.max_tilt_deg,
            "max_offset_px": cfg.pipeline.max_offset_px,
        },
    }


def _selector_name(selector_id: int) -> str:
    try:
        return settings.SELECTOR_NAMES[settings.SelectorId(int(selector_id))]
    except (ValueError, KeyError):
        return str(int(selector_id))


def _entry_json(entry: shm.SettingsEntry) -> dict:
    try:
        spec = settings.spec_for(int(entry.field_id))
        key = spec.key
    except (KeyError, ValueError):
        key = None
    try:
        value = settings.value_of(entry)
    except (KeyError, ValueError):
        value = None
    return {
        "key": key,
        "field_id": int(entry.field_id),
        "selector": _selector_name(int(entry.selector_id)),
        "selector_id": int(entry.selector_id),
        "value": value,
        "error_code": int(entry.error_code),
    }


def _snapshot_values(snapshot: dict) -> dict[str, dict[str, object]]:
    values: dict[str, dict[str, object]] = {}
    for entry in snapshot.get("entries", []):
        try:
            spec = settings.spec_for(int(entry.field_id))
            value = settings.value_of(entry)
        except (KeyError, ValueError):
            continue
        bucket = values.setdefault(spec.key, {})
        bucket[_selector_name(int(entry.selector_id))] = value
    return values


def _snapshot_controls(snapshot: dict) -> list[dict]:
    controls: list[dict] = []
    for entry in snapshot.get("entries", []):
        try:
            spec = settings.spec_for(int(entry.field_id))
        except (KeyError, ValueError):
            continue
        if spec.risk != settings.RISK_LIVE_SAFE:
            continue
        # BalanceRatioRaw and BalanceRatioAbs address the same selector; storing
        # both makes profile load order-dependent. Store the absolute float only.
        if spec.key == "balance_ratio_raw":
            continue
        controls.append(
            {
                "key": spec.key,
                "selector": _selector_name(int(entry.selector_id)),
                "value": settings.value_of(entry),
            }
        )
    return controls


def _read_settings_snapshot(ctx: HmiContext) -> tuple[dict | None, int]:
    try:
        with shm.SettingsControl(ctx.settings_path) as control:
            snapshot = control.read_snapshot()
            generation = int(control.generation())
    except OSError:
        return None, 0
    if snapshot is None:
        return None, 0
    return snapshot, generation


def _sync_settings_mode(ctx: HmiContext, generation: int) -> str:
    with ctx.settings_state_lock:
        if int(generation) != int(ctx.settings_generation):
            ctx.settings_generation = int(generation)
            ctx.settings_mode = "live"
            ctx.auto_calibration_pending = False
            ctx.auto_calibration_generation = 0
        return ctx.settings_mode


def _settings_unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"ok": False, "error": "RT settings snapshot unavailable"},
    )


def _parse_changes(
    payload: object, mode: str, fps_cap: float
) -> tuple[list[shm.SettingsEntry] | None, tuple[int, dict] | None]:
    if not isinstance(payload, dict):
        return None, (422, {"ok": False, "error": "payload harus object"})
    changes = payload.get("changes")
    if not isinstance(changes, list):
        return None, (422, {"ok": False, "error": "changes harus berupa daftar"})
    entries: list[shm.SettingsEntry] = []
    seen: set[tuple[int, int]] = set()
    for index, item in enumerate(changes):
        if not isinstance(item, dict):
            return None, (422, {"ok": False, "error": f"changes[{index}] harus object"})
        key = item.get("key")
        if not isinstance(key, str) or key not in settings.SCHEMA:
            return None, (422, {"ok": False, "error": f"key tidak dikenal: {key!r}"})
        selector = item.get("selector", "none")
        if "value" not in item:
            return None, (422, {"ok": False, "error": f"value wajib ada untuk {key}"})
        try:
            entry = settings.make_entry(key, item["value"], selector)
        except (TypeError, ValueError) as exc:
            return None, (422, {"ok": False, "error": f"{key}: {exc}"})
        pair = (int(entry.field_id), int(entry.selector_id))
        if pair in seen:
            return None, (422, {"ok": False, "error": f"field duplikat: {key}"})
        seen.add(pair)
        entries.append(entry)
    mode_id = settings.MODE_BY_NAME.get(mode, settings.MODE_LIVE)
    result = settings.validate_batch(entries, mode_id, fps_cap=float(fps_cap))
    if not result.ok:
        return None, (
            422,
            {
                "ok": False,
                "error": result.message,
                "error_code": int(result.error_code),
                "field_id": int(result.field_id),
                "selector_id": int(result.selector_id),
            },
        )
    return entries, None


async def _wait_settings_ack(
    control: shm.SettingsControl, request_id: int, generation: int, timeout_s: float
) -> dict | None:
    deadline = time.monotonic() + float(timeout_s)
    while True:
        ack = control.read_ack(request_id, generation)
        if ack is not None:
            return {"kind": "ack", "ack": ack}
        if int(control.generation()) != int(generation):
            return {"kind": "generation"}
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.01)


def _ack_response(ack: dict, request_id: int, generation: int) -> tuple[int, dict]:
    state = int(ack["state"])
    error_code = int(ack["error_code"])
    entries = [_entry_json(entry) for entry in ack.get("entries", [])]
    state_name = {
        shm.SETTINGS_ACK_APPLIED: "applied",
        shm.SETTINGS_ACK_REJECTED: "rejected",
        shm.SETTINGS_ACK_FAILED: "failed",
        shm.SETTINGS_ACK_PENDING: "pending",
    }.get(state, "unknown")
    body = {
        "ok": state == shm.SETTINGS_ACK_APPLIED,
        "state": state_name,
        "request_id": int(request_id),
        "generation": int(generation),
        "error_code": error_code,
        "entries": entries,
    }
    if state == shm.SETTINGS_ACK_APPLIED:
        return 200, body
    if error_code in (settings.ERR_GENERATION_MISMATCH, settings.ERR_CAMERA_NOT_READY):
        return 503, body
    return 422, body


async def _apply_chunks(
    control: shm.SettingsControl,
    generation: int,
    mode: str,
    entries: list[shm.SettingsEntry],
    timeout_s: float,
) -> tuple[int | None, dict | None]:
    merged: list[dict] = []
    for offset in range(0, len(entries), settings.SETTINGS_MAX_APPLY_ENTRIES):
        chunk = entries[offset : offset + settings.SETTINGS_MAX_APPLY_ENTRIES]
        request_id = max(time.time_ns(), int(control.request_id()) + 1) & 0xFFFFFFFFFFFFFFFF
        if request_id == 0:
            request_id = 1
        control.write_request(
            request_id, generation, settings.MODE_BY_NAME.get(mode, settings.MODE_LIVE), chunk
        )
        outcome = await _wait_settings_ack(control, request_id, generation, timeout_s)
        if outcome is None:
            return 504, {"ok": False, "error": "settings apply timeout"}
        if outcome["kind"] == "generation":
            return 503, {"ok": False, "error": "RT restarted; resync required"}
        status, body = _ack_response(outcome["ack"], request_id, generation)
        if status != 200:
            body["entries"] = merged + body.get("entries", [])
            return status, body
        merged.extend(body.get("entries", []))
    return 200, {"ok": True, "state": "applied", "error_code": 0, "generation": int(generation), "entries": merged}


async def _wait_settings_frames(ctx: HmiContext, seq_before: int, timeout_s: float = 0.8) -> int | None:
    reader = shm.ShmResultReader(ctx.result_path)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        latest = reader.read()
        if latest is not None and int(latest.seq) > seq_before:
            return int(latest.seq)
        await asyncio.sleep(0.02)
    return None


def _tail_events(
    path: Path, limit: int, max_bytes: int
) -> tuple[list[dict], bool, int]:
    if not path.is_file():
        return [], False, 0
    size = path.stat().st_size
    read_size = min(size, max_bytes)
    try:
        with path.open("rb") as handle:
            handle.seek(size - read_size)
            raw = handle.read(read_size)
    except OSError:
        return [], read_size < size, 0
    lines = raw.split(b"\n")
    truncated = read_size < size
    if truncated:
        lines = lines[1:]
    events: list[dict] = []
    for line in reversed(lines):
        if len(events) >= limit:
            break
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict):
            events.append(record)
    events.reverse()
    return events, truncated, len(raw)


async def _wait_preview(path: str | Path, timeout_ms: float = 250.0) -> shm.PreviewFrame | None:
    reader = shm.ShmPreviewReader(path)
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        frame = reader.read()
        if frame is not None:
            return frame
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.005)


async def _fps_sampler(ctx: HmiContext) -> None:
    """Sampel seq di latar belakang agar /status punya fps walau client jarang memanggil."""
    reader = shm.ShmResultReader(ctx.result_path)
    while True:
        result = reader.read()
        if result is not None:
            ctx.fps_tracker.update(int(result.seq), time.monotonic_ns())
        await asyncio.sleep(0.1)





def _capture_dir(ctx: HmiContext) -> Path:
    cfg = ctx.get_config()
    base = Path(ctx.data_dir) if ctx.data_dir is not None else Path(cfg.data.dir)
    return base / cfg.data.capture_dir


def create_app(
    config: Config | None = None,
    config_path: str | None = None,
    result_path: str | Path | None = None,
    preview_path: str | Path | None = None,
    capture_path: str | Path | None = None,
    settings_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    capture_timeout_s: float = 2.5,
    settings_timeout_s: float = 2.5,
    frame_timeout_s: float = 5.0,
    heartbeat_timeout_s: float = 5.0,
) -> FastAPI:
    """Buat app FastAPI; path shared memory bisa di-override untuk test."""
    ctx = HmiContext(
        config_path=config_path if config_path is not None else None,
        config=config,
        result_path=result_path or shm.result_path_from_env(),
        preview_path=preview_path or shm.preview_path_from_env(),
        capture_path=capture_path or shm.capture_path_from_env(),
        settings_path=settings_path or shm.settings_path_from_env(),
        capture_timeout_s=capture_timeout_s,
        settings_timeout_s=settings_timeout_s,
        data_dir=data_dir,
        frame_timeout_s=frame_timeout_s,
        heartbeat_timeout_s=heartbeat_timeout_s,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        task = asyncio.create_task(_fps_sampler(application.state.ctx))
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="pallet-tilt HMI", version="1.0.0", lifespan=lifespan)
    app.state.ctx = ctx

    @app.get("/", response_class=HTMLResponse)
    async def home() -> FileResponse:
        index = (WEB_DIR / "index.html").resolve()
        if not index.is_file():
            raise HTTPException(status_code=503, detail="HMI assets unavailable")
        return FileResponse(index, media_type="text/html")

    @app.get("/api/settings")
    async def api_settings_get() -> JSONResponse:
        ctx = app.state.ctx
        snapshot, generation = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        mode = _sync_settings_mode(ctx, generation)
        try:
            active = ctx.get_profile_store().active_pointer()
        except OSError:
            active = None
        meta = snapshot.get("meta", {})
        return JSONResponse(
            {
                "ok": True,
                "generation": int(generation),
                "mode": mode,
                "modes": ["live", "tuning"],
                "schema": settings.schema_public(),
                "values": _snapshot_values(snapshot),
                "snapshot_seq": int(snapshot["seq"]),
                "captured_at_ns": int(meta.get("captured_at_ns", 0)),
                "device": {
                    "model": meta.get("device_model", ""),
                    "serial": meta.get("device_serial", ""),
                    "firmware": meta.get("device_firmware", ""),
                },
                "active_profile": active,
            }
        )

    @app.post("/api/settings/apply")
    async def api_settings_apply(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        if not isinstance(payload, dict):
            return JSONResponse(status_code=422, content={"ok": False, "error": "payload harus object"})
        snapshot, _ = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409, content={"ok": False, "error": "settings apply already in progress"}
            )
        try:
            snapshot, generation = _read_settings_snapshot(ctx)
            if snapshot is None:
                return _settings_unavailable()
            mode = _sync_settings_mode(ctx, generation)
            requested_mode = payload.get("mode")
            if requested_mode is not None:
                if requested_mode not in ("live", "tuning"):
                    return JSONResponse(
                        status_code=422, content={"ok": False, "error": "mode tidak dikenal"}
                    )
                if requested_mode != mode:
                    return JSONResponse(
                        status_code=409,
                        content={"ok": False, "error": "mode harus diubah lewat /api/settings/mode"},
                    )
            entries, error = _parse_changes(payload, mode, ctx.get_config().camera.fps_cap)
            if error is not None:
                return JSONResponse(status_code=error[0], content=error[1])
            with shm.SettingsControl(ctx.settings_path) as control:
                status, body = await _apply_chunks(
                    control, generation, mode, entries or [], ctx.settings_timeout_s
                )
            if body is None:
                body = {"ok": False, "error": "settings apply failed"}
            body["mode"] = mode
            if status == 200:
                latest, _ = _read_settings_snapshot(ctx)
                if latest is not None:
                    body["snapshot_seq"] = int(latest["seq"])
                    body["values"] = _snapshot_values(latest)
            return JSONResponse(status_code=status or 500, content=body)
        finally:
            ctx.settings_lock.release()

    @app.post("/api/settings/mode")
    async def api_settings_mode(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        if not isinstance(payload, dict):
            return JSONResponse(status_code=422, content={"ok": False, "error": "payload harus object"})
        requested = payload.get("mode")
        if requested not in ("live", "tuning"):
            return JSONResponse(status_code=422, content={"ok": False, "error": "mode harus live atau tuning"})
        snapshot, _ = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"ok": False, "error": "settings busy"})
        try:
            snapshot, generation = _read_settings_snapshot(ctx)
            if snapshot is None:
                return _settings_unavailable()
            with ctx.settings_state_lock:
                if int(generation) != int(ctx.settings_generation):
                    ctx.settings_generation = int(generation)
                    ctx.settings_mode = "live"
                    ctx.auto_calibration_pending = False
                    ctx.auto_calibration_generation = 0
                ctx.settings_generation = int(generation)
                ctx.settings_mode = requested
                if requested != "tuning":
                    ctx.auto_calibration_pending = False
                    ctx.auto_calibration_generation = 0
            return JSONResponse(
                status_code=200,
                content={"ok": True, "mode": requested, "generation": int(generation)},
            )
        finally:
            ctx.settings_lock.release()

    @app.get("/api/profiles")
    async def api_profiles_list() -> JSONResponse:
        ctx = app.state.ctx
        try:
            listing = ctx.get_profile_store().list_profiles()
        except OSError as exc:
            return JSONResponse(
                status_code=503, content={"ok": False, "error": f"profile store unavailable: {exc}"}
            )
        return JSONResponse(status_code=200, content={"ok": True, **listing})

    @app.post("/api/profiles/save")
    async def api_profiles_save(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        if not isinstance(payload, dict):
            payload = {}
        profile_id = payload.get("profile_id", "production")
        snapshot, _ = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"ok": False, "error": "profile save busy"})
        try:
            snapshot, generation = _read_settings_snapshot(ctx)
            if snapshot is None:
                return _settings_unavailable()
            mode = _sync_settings_mode(ctx, generation)
            if mode != "live":
                return JSONResponse(
                    status_code=409,
                    content={"ok": False, "error": "profile save disabled in tuning mode"},
                )
            controls = _snapshot_controls(snapshot)
            if not controls:
                return JSONResponse(
                    status_code=422, content={"ok": False, "error": "snapshot tidak punya nilai produksi"}
                )
            meta = snapshot.get("meta", {})
            camera = {
                "serial": str(meta.get("device_serial", "")),
                "model": str(meta.get("device_model", "")),
            }
            store = ctx.get_profile_store()
            try:
                pointer = store.save_profile(
                    profile_id,
                    controls,
                    camera,
                    actor="hmi",
                    request_id=int(time.time_ns()),
                    mode="live",
                    readback=controls,
                )
            except ProfileLockedError as exc:
                return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
            except ProfileValidationError as exc:
                return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
            except OSError as exc:
                return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
            return JSONResponse(
                status_code=201,
                content={
                    "ok": True,
                    "active": pointer,
                    "controls": controls,
                },
            )
        finally:
            ctx.settings_lock.release()

    @app.post("/api/profiles/load")
    async def api_profiles_load(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        if not isinstance(payload, dict):
            return JSONResponse(status_code=422, content={"ok": False, "error": "payload harus object"})
        profile_id = payload.get("profile_id")
        if not isinstance(profile_id, str) or not profile_id:
            return JSONResponse(status_code=422, content={"ok": False, "error": "profile_id wajib ada"})
        revision = payload.get("revision")
        if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int) or revision < 1):
            return JSONResponse(status_code=422, content={"ok": False, "error": "revision tidak valid"})
        snapshot, _ = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"ok": False, "error": "profile load busy"})
        try:
            snapshot, generation = _read_settings_snapshot(ctx)
            if snapshot is None:
                return _settings_unavailable()
            mode = _sync_settings_mode(ctx, generation)
            if mode != "live":
                return JSONResponse(
                    status_code=409, content={"ok": False, "error": "profile load disabled in tuning mode"}
                )
            store = ctx.get_profile_store()
            try:
                profile = store.load_profile(profile_id, revision)
            except ProfileLockedError as exc:
                return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
            except ProfileValidationError as exc:
                text = str(exc).lower()
                status = 404 if "tidak ada" in text else 422
                return JSONResponse(status_code=status, content={"ok": False, "error": str(exc)})
            meta = snapshot.get("meta", {})
            serial = str(meta.get("device_serial", ""))
            model = str(meta.get("device_model", ""))
            if profile["camera"]["serial"] != serial or profile["camera"]["model"] != model:
                return JSONResponse(
                    status_code=422, content={"ok": False, "error": "serial atau model kamera tidak cocok"}
                )
            try:
                entries = [
                    settings.make_entry(item["key"], item["value"], item.get("selector", "none"))
                    for item in profile["controls"]
                ]
            except (KeyError, TypeError, ValueError) as exc:
                return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
            with shm.SettingsControl(ctx.settings_path) as control:
                status, body = await _apply_chunks(
                    control, generation, "live", entries, ctx.settings_timeout_s
                )
            if body is None:
                body = {"ok": False, "error": "profile apply failed"}
            if status == 200:
                try:
                    pointer = store.activate_profile(
                        profile["profile_id"],
                        profile["revision"],
                        actor="hmi",
                        request_id=int(time.time_ns()),
                        mode="live",
                    )
                except ProfileLockedError as exc:
                    return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
                except ProfileValidationError as exc:
                    return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
                except OSError as exc:
                    return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
                body["active"] = pointer
                body["profile_id"] = profile["profile_id"]
                body["revision"] = profile["revision"]
                latest, _ = _read_settings_snapshot(ctx)
                if latest is not None:
                    body["values"] = _snapshot_values(latest)
                return JSONResponse(status_code=200, content=body)
            if status == 422:
                try:
                    current = store.resolve_for_camera(serial, model)
                    if current.profile is not None:
                        rollback_entries = [
                            settings.make_entry(
                                item["key"], item["value"], item.get("selector", "none")
                            )
                            for item in current.profile["controls"]
                        ]
                        with shm.SettingsControl(ctx.settings_path) as control:
                            rollback_status, _ = await _apply_chunks(
                                control,
                                generation,
                                "live",
                                rollback_entries,
                                min(1.0, ctx.settings_timeout_s),
                            )
                        body["rollback"] = "ok" if rollback_status == 200 else "failed"
                    else:
                        body["rollback"] = "unavailable"
                except (OSError, ProfileStoreError, ProfileValidationError):
                    body["rollback"] = "failed"
            return JSONResponse(status_code=status or 500, content=body)
        finally:
            ctx.settings_lock.release()

    @app.post("/api/profiles/revert")
    async def api_profiles_revert(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        snapshot, generation = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        mode = _sync_settings_mode(ctx, generation)
        if mode != "live":
            return JSONResponse(status_code=409, content={"ok": False, "error": "revert disabled in tuning mode"})
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"ok": False, "error": "profile revert busy"})
        try:
            store = ctx.get_profile_store()
            try:
                pointer = store.revert(
                    actor="hmi",
                    request_id=int(time.time_ns()),
                    mode="live",
                    duration_ms=None,
                )
            except ProfileLockedError as exc:
                return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
            except ProfileValidationError as exc:
                return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
            except OSError as exc:
                return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
            return JSONResponse(status_code=200, content={"ok": True, "active": pointer})
        finally:
            ctx.settings_lock.release()

    @app.post("/api/profiles/auto-calibrate")
    async def api_profiles_auto_calibrate(payload: dict | None = None) -> JSONResponse:
        ctx = app.state.ctx
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return JSONResponse(status_code=422, content={"ok": False, "error": "payload harus object"})
        commit_only = bool(payload.get("commit", False))
        save_default = bool(payload.get("save_default", False))
        raw_settle = payload.get("settle_s", 3.0)
        try:
            settle_s = min(10.0, max(0.01, float(raw_settle)))
        except (TypeError, ValueError):
            return JSONResponse(status_code=422, content={"ok": False, "error": "settle_s tidak valid"})
        snapshot, _ = _read_settings_snapshot(ctx)
        if snapshot is None:
            return _settings_unavailable()
        if not ctx.settings_lock.acquire(blocking=False):
            return JSONResponse(status_code=409, content={"ok": False, "error": "auto calibration busy"})
        try:
            snapshot, generation = _read_settings_snapshot(ctx)
            if snapshot is None:
                return _settings_unavailable()
            mode = _sync_settings_mode(ctx, generation)
            if mode != "tuning":
                return JSONResponse(
                    status_code=409,
                    content={"ok": False, "error": "auto calibration requires tuning mode"},
                )
            store = ctx.get_profile_store()
            meta = snapshot.get("meta", {})
            camera = {
                "serial": str(meta.get("device_serial", "")),
                "model": str(meta.get("device_model", "")),
            }
            if commit_only:
                if (
                    not ctx.auto_calibration_pending
                    or int(ctx.auto_calibration_generation) != int(generation)
                ):
                    return JSONResponse(
                        status_code=409,
                        content={"ok": False, "error": "tidak ada hasil auto calibration yang menunggu disimpan"},
                    )
                controls = _snapshot_controls(snapshot)
                if not controls:
                    return JSONResponse(
                        status_code=422,
                        content={"ok": False, "error": "snapshot tidak punya nilai produksi"},
                    )
                try:
                    pointer = store.save_profile(
                        "default",
                        controls,
                        camera,
                        actor="auto_calibration",
                        request_id=int(time.time_ns()),
                        mode="tuning",
                        readback=controls,
                    )
                except ProfileLockedError as exc:
                    return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
                except ProfileValidationError as exc:
                    return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
                except OSError as exc:
                    return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
                ctx.auto_calibration_pending = False
                return JSONResponse(
                    status_code=200,
                    content={
                        "ok": True,
                        "saved_default": True,
                        "active": pointer,
                        "controls": controls,
                        "values": _snapshot_values(snapshot),
                        "mode": mode,
                    },
                )

            old_controls = _snapshot_controls(snapshot)
            auto_entries = [
                settings.make_entry("auto_function_profile", "GainMinimum"),
                settings.make_entry("exposure_auto", "Continuous"),
                settings.make_entry("gain_auto", "Continuous"),
                settings.make_entry("balance_white_auto", "Once"),
            ]
            off_entries = [
                settings.make_entry("exposure_auto", "Off"),
                settings.make_entry("gain_auto", "Off"),
                settings.make_entry("balance_white_auto", "Off"),
            ]
            needs_rollback = False

            def _auto_error(status: int | None, body: dict | None, message: str) -> JSONResponse:
                content = dict(body or {})
                content.setdefault("ok", False)
                content.setdefault("error", message)
                return JSONResponse(status_code=status or 500, content=content)

            try:
                with shm.SettingsControl(ctx.settings_path) as control:
                    status, body = await _apply_chunks(
                        control, generation, "tuning", auto_entries, ctx.settings_timeout_s
                    )
                    if status != 200:
                        return _auto_error(status, body, "auto calibration failed to start auto")
                    needs_rollback = True
                    await asyncio.sleep(0.5)
                    status, body = await _apply_chunks(
                        control,
                        generation,
                        "tuning",
                        [settings.make_entry("balance_white_auto", "Continuous")],
                        ctx.settings_timeout_s,
                    )
                    if status != 200:
                        return _auto_error(status, body, "auto calibration failed to start continuous WB")
                    await asyncio.sleep(settle_s)
                    status, body = await _apply_chunks(
                        control, generation, "tuning", off_entries, ctx.settings_timeout_s
                    )
                    if status != 200:
                        return _auto_error(status, body, "auto calibration failed to stop auto")
                    latest, _ = _read_settings_snapshot(ctx)
                    if latest is None:
                        return _settings_unavailable()
                    frozen = _snapshot_controls(latest)
                    if frozen:
                        frozen_entries = [
                            settings.make_entry(
                                item["key"], item["value"], item.get("selector", "none")
                            )
                            for item in frozen
                        ]
                        status, body = await _apply_chunks(
                            control, generation, "tuning", frozen_entries, ctx.settings_timeout_s
                        )
                        if status != 200:
                            return _auto_error(status, body, "auto calibration failed to freeze values")
                    final_snapshot, _ = _read_settings_snapshot(ctx)
                    if final_snapshot is None:
                        return _settings_unavailable()
                    final_controls = _snapshot_controls(final_snapshot)
                    if not final_controls:
                        return JSONResponse(
                            status_code=422,
                            content={"ok": False, "error": "snapshot tidak punya nilai produksi"},
                        )
                    if save_default:
                        try:
                            pointer = store.save_profile(
                                "default",
                                final_controls,
                                camera,
                                actor="auto_calibration",
                                request_id=int(time.time_ns()),
                                mode="tuning",
                                readback=final_controls,
                                old_values=old_controls,
                            )
                        except ProfileLockedError as exc:
                            return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
                        except ProfileValidationError as exc:
                            return JSONResponse(status_code=422, content={"ok": False, "error": str(exc)})
                        except OSError as exc:
                            return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
                        needs_rollback = False
                        ctx.auto_calibration_pending = False
                        return JSONResponse(
                            status_code=200,
                            content={
                                "ok": True,
                                "state": "applied",
                                "auto_calibration": True,
                                "saved_default": True,
                                "mode": "tuning",
                                "active": pointer,
                                "controls": final_controls,
                                "values": _snapshot_values(final_snapshot),
                            },
                        )
                needs_rollback = False
                ctx.auto_calibration_pending = True
                ctx.auto_calibration_generation = int(generation)
                return JSONResponse(
                    status_code=200,
                    content={
                        "ok": True,
                        "state": "applied",
                        "auto_calibration": True,
                        "saved_default": False,
                        "mode": "tuning",
                        "controls": final_controls,
                        "values": _snapshot_values(final_snapshot),
                    },
                )
            finally:
                if needs_rollback:
                    try:
                        with shm.SettingsControl(ctx.settings_path) as control:
                            await _apply_chunks(
                                control,
                                generation,
                                "tuning",
                                off_entries,
                                min(1.0, ctx.settings_timeout_s),
                            )
                            if old_controls:
                                rollback_entries = [
                                    settings.make_entry(
                                        item["key"], item["value"], item.get("selector", "none")
                                    )
                                    for item in old_controls
                                ]
                                await _apply_chunks(
                                    control,
                                    generation,
                                    "tuning",
                                    rollback_entries,
                                    min(1.0, ctx.settings_timeout_s),
                                )
                    except OSError:
                        pass
        finally:
            ctx.settings_lock.release()

    @app.get("/api/events")
    async def api_events(
        limit: int = Query(default=100, ge=1, le=500),
        max_bytes: int = Query(default=262144, ge=1, le=1048576),
    ) -> JSONResponse:
        ctx = app.state.ctx
        cfg = ctx.get_config()
        base = Path(ctx.data_dir) if ctx.data_dir is not None else Path(cfg.data.dir)
        path = base / cfg.data.log_file
        events, truncated, read_bytes = _tail_events(path, limit, max_bytes)
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "events": events,
                "count": len(events),
                "limit": limit,
                "max_bytes": max_bytes,
                "bytes_read": read_bytes,
                "truncated": truncated,
            },
        )

    @app.get("/assets/{asset_path:path}")
    async def assets(asset_path: str) -> FileResponse:
        root = WEB_DIR.resolve()
        suffix = Path(asset_path).suffix.lower()
        if suffix not in {".css", ".js", ".png"} or "\\" in asset_path or asset_path.startswith("/"):
            raise HTTPException(status_code=404, detail="asset not found")
        target = (root / asset_path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="asset not found") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="asset not found")
        media_type = {"css": "text/css", "js": "application/javascript", "png": "image/png"}[suffix.lstrip(".")]
        return FileResponse(target, media_type=media_type)

    @app.get("/status")
    async def status() -> dict:
        return _status_dict(app.state.ctx)

    @app.post("/capture")
    async def capture() -> JSONResponse:
        ctx = app.state.ctx
        data = _collect(ctx)
        if not data["rt_alive"]:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": "RT process not alive"},
            )
        if not ctx.capture_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": "capture already in progress"},
            )
        try:
            with shm.CaptureControl(ctx.capture_path) as control:
                request_id = time.time_ns() or 1
                control.set_request(request_id)
                deadline = time.monotonic() + float(ctx.capture_timeout_s)
                ack = None
                while time.monotonic() < deadline:
                    ack = control.read_ack()
                    if ack is not None and int(ack["ack_id"]) == request_id:
                        break
                    await asyncio.sleep(0.02)
                if ack is None or int(ack["ack_id"]) != request_id:
                    return JSONResponse(
                        status_code=504,
                        content={"ok": False, "error": "capture timeout"},
                    )
                if int(ack["state"]) == shm.CAPTURE_ACK_SAVED and ack["filename"]:
                    filename = str(ack["filename"])
                    return JSONResponse(
                        status_code=200,
                        content={
                            "ok": True,
                            "filename": filename,
                            "url": f"/captures/{filename}",
                        },
                    )
                return JSONResponse(
                    status_code=500,
                    content={"ok": False, "error": "capture failed"},
                )
        except OSError as exc:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": f"capture control unavailable: {exc}"},
            )
        finally:
            ctx.capture_lock.release()

    @app.get("/captures/{filename}")
    async def saved_capture(filename: str) -> FileResponse:
        ctx = app.state.ctx
        if (
            not filename.startswith("capture_")
            or not filename.endswith(".png")
            or Path(filename).name != filename
            or "/" in filename
            or "\\" in filename
        ):
            raise HTTPException(status_code=404, detail="capture not found")
        capture_dir = _capture_dir(ctx).resolve()
        path = (capture_dir / filename).resolve()
        try:
            path.relative_to(capture_dir)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="capture not found") from exc
        if not path.is_file():
            raise HTTPException(status_code=404, detail="capture not found")
        return FileResponse(path, media_type="image/png", filename=filename)

    @app.get("/health")
    async def health() -> JSONResponse:
        data = _collect(app.state.ctx)
        healthy = bool(data["rt_alive"] and data["frame_fresh"])
        result = data["result"]
        age_ms = (
            None
            if data["frame_age_s"] is None
            else round(data["frame_age_s"] * 1000.0, 1)
        )
        payload = {
            "status": "ok" if healthy else "degraded",
            "rt_alive": bool(data["rt_alive"]),
            "camera_connected": bool(data["frame_fresh"]),
            "state": data["state"],
            "rt_state": (data["health"] or {}).get("state_name"),
            "age_ms": age_ms,
            "seq": int(result.seq) if result is not None else None,
        }
        return JSONResponse(status_code=200 if healthy else 503, content=payload)

    @app.websocket("/ws")
    async def ws_pull(websocket: WebSocket) -> None:
        await websocket.accept()
        ctx_inner: HmiContext = app.state.ctx
        try:
            while True:
                await websocket.receive()
                preview = await _wait_preview(ctx_inner.preview_path)
                if preview is None:
                    await websocket.send_bytes(struct.pack(">QQ", 0, 0))
                else:
                    ctx_inner.fps_tracker.update(preview.seq, time.monotonic_ns())
                    await websocket.send_bytes(
                        struct.pack(">QQ", preview.seq, preview.ts_ns) + preview.jpeg
                    )
        except WebSocketDisconnect:
            return
        except Exception:
            return

    @app.get("/mjpeg")
    async def mjpeg() -> StreamingResponse:
        ctx_inner: HmiContext = app.state.ctx
        interval_s = max(0.001, ctx_inner.get_config().hmi.pull_interval_ms / 1000.0)

        async def frames():
            reader = shm.ShmPreviewReader(ctx_inner.preview_path)
            try:
                while True:
                    preview = reader.read()
                    if preview is not None and preview.jpeg:
                        header = (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            b"Content-Length: "
                            + str(len(preview.jpeg)).encode()
                            + b"\r\n\r\n"
                        )
                        yield header + preview.jpeg + b"\r\n"
                    await asyncio.sleep(interval_s)
            except asyncio.CancelledError:
                return

        return StreamingResponse(
            frames(),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    return app


app = create_app()
