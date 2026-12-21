"""Profile store kamera: YAML immutable per revisi, pointer aktif atomik, audit JSONL.

Root default adalah ``<data.dir>/<data.profile_dir>`` dan berisi:

    profiles/<profile_id>/<revision>.yaml
    active.json
    audit.jsonl

Semua penulisan file memakai temp file di direktori yang sama, flush, fsync,
rename atomik, lalu fsync direktori. Penulis diserialisasi dengan lock file
``flock`` dan lock thread lokal. Modul ini tidak mengimpor pypylon dan tidak
membuka kamera.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from . import settings
from .settings import MODE_LIVE, RISK_LIVE_SAFE, SelectorId, spec_for

PROFILE_SCHEMA_VERSION = 1
ACTIVE_SCHEMA_VERSION = 1
CONTROLS_MAX = settings.SETTINGS_MAX_SNAPSHOT_ENTRIES
PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REVISION_RE = re.compile(r"^[1-9][0-9]*$")


class ProfileStoreError(ValueError):
    """Operasi profile store gagal."""


class ProfileValidationError(ProfileStoreError):
    """Skema atau nilai profil tidak valid."""


class ProfileLockedError(ProfileStoreError):
    """Penulis lain sedang memegang lock."""


@dataclass(frozen=True)
class ResolvedProfile:
    profile: dict[str, Any] | None
    source: str
    warnings: tuple[str, ...] = ()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _validate_profile_id(profile_id: str) -> str:
    if not isinstance(profile_id, str) or not PROFILE_ID_RE.fullmatch(profile_id):
        raise ProfileValidationError(f"profile_id tidak valid: {profile_id!r}")
    return profile_id


def _selector_name(selector_id: int) -> str:
    return settings.SELECTOR_NAMES[SelectorId(int(selector_id))]


def normalize_controls(
    controls: Iterable[Mapping[str, Any]] | Mapping[str, Any],
    *,
    fps_cap: float = 25.0,
) -> list[dict[str, Any]]:
    """Validasi kontrol produksi dan kembalikan bentuk kanonik untuk YAML."""
    if isinstance(controls, Mapping):
        raise ProfileValidationError("controls harus berupa daftar")
    items = list(controls)
    if not items:
        raise ProfileValidationError("profil harus berisi minimal satu kontrol")
    if len(items) > CONTROLS_MAX:
        raise ProfileValidationError(f"profil melebihi {CONTROLS_MAX} kontrol")
    if not (isinstance(fps_cap, (int, float)) and float(fps_cap) > 0):
        raise ProfileValidationError("fps_cap harus > 0")

    normalized: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    exposure_value: float | None = None
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ProfileValidationError(f"control[{index}] harus mapping")
        if "key" not in item:
            raise ProfileValidationError(f"control[{index}].key wajib ada")
        key = item["key"]
        if not isinstance(key, str) or key not in settings.SCHEMA:
            raise ProfileValidationError(f"control[{index}].key tidak dikenal: {key!r}")
        spec = spec_for(key)
        if spec.risk != RISK_LIVE_SAFE:
            raise ProfileValidationError(
                f"{key} bukan field live-safe untuk profil produksi"
            )
        selector = item.get("selector", "none")
        try:
            selector_id = settings.selector_id_for(selector)
        except ValueError as exc:
            raise ProfileValidationError(f"{key}: {exc}") from exc
        if selector_id not in spec.selectors:
            raise ProfileValidationError(
                f"{key}: selector {selector!r} tidak berlaku untuk field ini"
            )
        pair = (int(spec.field_id), selector_id)
        if pair in seen:
            raise ProfileValidationError(f"{key} dengan selector yang sama duplikat")
        seen.add(pair)
        if "value" not in item:
            raise ProfileValidationError(f"{key}.value wajib ada")
        value = item["value"]
        try:
            entry = settings.make_entry(spec.field_id, value, selector_id)
        except (TypeError, ValueError) as exc:
            raise ProfileValidationError(f"{key}: {exc}") from exc
        result = settings.validate_entry(entry, MODE_LIVE)
        if not result.ok:
            raise ProfileValidationError(f"{key}: {result.message}")
        if spec.kind == settings.KIND_FLOAT and not math.isfinite(float(entry.value_f64)):
            raise ProfileValidationError(f"{key}: nilai tidak finite")
        if spec.field_id == int(settings.FieldId.EXPOSURE_US):
            exposure_value = float(entry.value_f64)
        if spec.kind == settings.KIND_FLOAT:
            canonical_value: Any = float(entry.value_f64)
        elif spec.kind == settings.KIND_BOOL:
            canonical_value = bool(entry.value_i64)
        elif spec.kind == settings.KIND_ENUM:
            canonical_value = settings.value_of(entry)
        else:
            canonical_value = int(entry.value_i64)
        normalized.append(
            {
                "key": spec.key,
                "selector": _selector_name(selector_id),
                "value": canonical_value,
            }
        )
    max_exposure = 0.95 * 1000000.0 / float(fps_cap)
    if exposure_value is not None and exposure_value > max_exposure + 1e-6:
        raise ProfileValidationError("exposure_us melampaui batas fps_cap")
    return normalized


@dataclass(frozen=True)
class _WriteOps:
    """Hook kecil supaya test dapat mensimulasikan disk penuh atau rename gagal."""

    write_temp: Callable[[Path, bytes], Path]
    fsync_dir: Callable[[Path], None]


def _default_write_temp(path: Path, data: bytes) -> Path:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        offset = 0
        while offset < len(data):
            offset += os.write(fd, data[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def _default_fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


_DEFAULT_OPS = _WriteOps(_default_write_temp, _default_fsync_dir)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    ops: _WriteOps | None = None,
    committed: list[bool] | None = None,
) -> None:
    """Tulis file temp di direktori yang sama lalu rename atomik."""
    if ops is None:
        ops = _DEFAULT_OPS
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    temp_path = directory / f".tmp-{path.name}-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        ops.write_temp(temp_path, data)
        os.replace(temp_path, path)
        if committed is not None:
            committed[0] = True
        ops.fsync_dir(directory)
    except BaseException:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class ProfileStore:
    def __init__(
        self,
        root: str | Path,
        *,
        clock: Callable[[], str] | None = None,
        ops: _WriteOps | None = None,
        fps_cap: float = 25.0,
    ) -> None:
        self.root = Path(root)
        self.profiles_dir = self.root / "profiles"
        self.active_path = self.root / "active.json"
        self.audit_path = self.root / "audit.jsonl"
        self.lock_path = self.root / ".lock"
        self._clock = clock or utc_now
        self._ops = ops or _DEFAULT_OPS
        self._fps_cap = float(fps_cap)
        self._local_lock = threading.Lock()

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        if not self._local_lock.acquire(blocking=False):
            raise ProfileLockedError("penulis lain sedang aktif")
        fd: int | None = None
        try:
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ProfileLockedError("penulis lain sedang aktif") from exc
            yield
        finally:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
            self._local_lock.release()

    # ------------------------------------------------------------------ pointer

    def _read_active_root(self) -> dict[str, Any] | None:
        try:
            raw = self.active_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            root = json.loads(raw)
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(root, dict) or root.get("schema_version") != ACTIVE_SCHEMA_VERSION:
            return {}
        return root

    def active_pointer(self) -> dict[str, Any] | None:
        root = self._read_active_root()
        if not root:
            return None
        pointer = root.get("active")
        return dict(pointer) if isinstance(pointer, dict) else None

    def _write_active_root(self, root: Mapping[str, Any], *,
                           committed: list[bool] | None = None) -> None:
        text = json.dumps(root, indent=2, sort_keys=False, ensure_ascii=True) + "\n"
        atomic_write_bytes(self.active_path, text.encode("utf-8"), ops=self._ops,
                           committed=committed)

    # ------------------------------------------------------------------ profile

    def _profile_path(self, profile_id: str, revision: int) -> Path:
        _validate_profile_id(profile_id)
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ProfileValidationError(f"revision tidak valid: {revision!r}")
        return self.profiles_dir / profile_id / f"{revision}.yaml"

    def _parse_profile_yaml(self, content: str, *, validate_camera: bool = False,
                            camera: Mapping[str, str] | None = None) -> dict[str, Any]:
        import yaml

        try:
            root = yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise ProfileValidationError(f"YAML tidak valid: {exc}") from exc
        if not isinstance(root, dict):
            raise ProfileValidationError("root profil harus mapping")
        if root.get("schema_version") != PROFILE_SCHEMA_VERSION:
            raise ProfileValidationError("schema_version profil tidak didukung")
        profile_id = _validate_profile_id(root.get("profile_id", ""))
        revision = root.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ProfileValidationError("revision profil tidak valid")
        created_at = root.get("created_at")
        if not isinstance(created_at, str) or not created_at:
            raise ProfileValidationError("created_at profil wajib ada")
        camera_section = root.get("camera")
        if not isinstance(camera_section, dict):
            raise ProfileValidationError("camera profil wajib mapping")
        serial = camera_section.get("serial")
        model = camera_section.get("model")
        if not isinstance(serial, str) or not serial:
            raise ProfileValidationError("camera.serial wajib ada")
        if not isinstance(model, str) or not model:
            raise ProfileValidationError("camera.model wajib ada")
        if validate_camera and camera is not None:
            if str(camera.get("serial", "")) != serial:
                raise ProfileValidationError("serial kamera tidak cocok")
            if str(camera.get("model", "")) != model:
                raise ProfileValidationError("model kamera tidak cocok")
        controls = normalize_controls(root.get("controls", []), fps_cap=self._fps_cap)
        return {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "profile_id": profile_id,
            "revision": revision,
            "created_at": created_at,
            "camera": {"serial": serial, "model": model},
            "controls": controls,
        }

    def _load_profile_path(self, path: Path, *, expected_hash: str | None = None) -> dict[str, Any]:
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise ProfileValidationError("file profil tidak ada") from exc
        digest = hashlib.sha256(raw).hexdigest()
        if expected_hash is not None and digest != expected_hash.lower():
            raise ProfileValidationError("sha256 profil tidak cocok")
        profile = self._parse_profile_yaml(raw.decode("utf-8"))
        return profile

    def _resolve_pointer(self, pointer: Any, camera: Mapping[str, str]) -> dict[str, Any]:
        if not isinstance(pointer, Mapping):
            raise ProfileValidationError("pointer bukan object")
        profile_id = _validate_profile_id(str(pointer.get("profile_id", "")))
        revision = pointer.get("revision")
        digest = pointer.get("sha256")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ProfileValidationError("revision pointer tidak valid")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ProfileValidationError("sha256 pointer tidak valid")
        path = self._profile_path(profile_id, revision)
        profile = self._load_profile_path(path, expected_hash=digest)
        if profile["profile_id"] != profile_id or profile["revision"] != revision:
            raise ProfileValidationError("profile_id atau revision tidak cocok dengan pointer")
        if profile["camera"]["serial"] != camera.get("serial") or profile["camera"]["model"] != camera.get("model"):
            raise ProfileValidationError("serial atau model kamera tidak cocok")
        return profile

    def list_profiles(self) -> dict[str, Any]:
        profiles: dict[str, list[int]] = {}
        if self.profiles_dir.is_dir():
            for directory in sorted(self.profiles_dir.iterdir()):
                if not directory.is_dir() or not PROFILE_ID_RE.fullmatch(directory.name):
                    continue
                revisions = sorted(
                    int(item.stem)
                    for item in directory.iterdir()
                    if item.is_file() and REVISION_RE.fullmatch(item.stem)
                )
                if revisions:
                    profiles[directory.name] = revisions
        return {"profiles": profiles, "active": self.active_pointer()}

    def load_profile(self, profile_id: str, revision: int | None = None) -> dict[str, Any]:
        _validate_profile_id(profile_id)
        if revision is None:
            directory = self.profiles_dir / profile_id
            if not directory.is_dir():
                raise ProfileValidationError("profil tidak ada")
            candidates = sorted(
                int(item.stem)
                for item in directory.iterdir()
                if item.is_file() and REVISION_RE.fullmatch(item.stem)
            )
            if not candidates:
                raise ProfileValidationError("profil tidak ada")
            revision = candidates[-1]
        return self._load_profile_path(self._profile_path(profile_id, revision))

    def _load_old_values(self) -> list[dict[str, Any]]:
        root = self._read_active_root()
        if not root or not isinstance(root.get("active"), Mapping):
            return []
        pointer = root["active"]
        try:
            profile = self.load_profile(
                str(pointer.get("profile_id", "")),
                pointer.get("revision") if isinstance(pointer.get("revision"), int) else None,
            )
        except ProfileValidationError:
            return []
        return list(profile["controls"])

    def _append_audit(self, record: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=True, sort_keys=False) + "\n"
        fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            data = line.encode("utf-8")
            offset = 0
            while offset < len(data):
                offset += os.write(fd, data[offset:])
            os.fsync(fd)
        finally:
            os.close(fd)

    # ------------------------------------------------------------------ mutasi

    def save_profile(
        self,
        profile_id: str,
        controls: Iterable[Mapping[str, Any]],
        camera: Mapping[str, Any],
        *,
        actor: str = "hmi",
        request_id: int | None = None,
        mode: str = "live",
        readback: Any = None,
        old_values: Any = None,
        duration_ms: float | None = None,
        result: str = "ok",
        error: str | None = None,
    ) -> dict[str, Any]:
        _validate_profile_id(profile_id)
        if not isinstance(camera, Mapping):
            raise ProfileValidationError("camera harus mapping")
        serial = camera.get("serial")
        model = camera.get("model")
        if not isinstance(serial, str) or not serial:
            raise ProfileValidationError("camera.serial wajib ada")
        if not isinstance(model, str) or not model:
            raise ProfileValidationError("camera.model wajib ada")
        normalized = normalize_controls(controls, fps_cap=self._fps_cap)
        with self.lock():
            directory = self.profiles_dir / profile_id
            directory.mkdir(parents=True, exist_ok=True)
            existing = [
                int(item.stem)
                for item in directory.iterdir()
                if item.is_file() and REVISION_RE.fullmatch(item.stem)
            ]
            revision = max(existing, default=0) + 1
            created_at = self._clock()
            profile = {
                "schema_version": PROFILE_SCHEMA_VERSION,
                "profile_id": profile_id,
                "revision": revision,
                "created_at": created_at,
                "camera": {"serial": serial, "model": model},
                "controls": normalized,
            }
            import yaml

            yaml_text = yaml.safe_dump(
                profile,
                sort_keys=False,
                default_flow_style=False,
                allow_unicode=False,
            )
            yaml_bytes = yaml_text.encode("utf-8")
            digest = hashlib.sha256(yaml_bytes).hexdigest()
            path = self._profile_path(profile_id, revision)
            applied_at = self._clock()
            pointer = {
                "profile_id": profile_id,
                "revision": revision,
                "sha256": digest,
                "applied_at": applied_at,
            }
            old_root = self._read_active_root() or {}
            old_active = old_root.get("active") if isinstance(old_root.get("active"), Mapping) else None
            previous_controls = (
                old_values if old_values is not None else self._load_old_values()
            )
            profile_written = False
            active_committed = [False]
            try:
                atomic_write_bytes(path, yaml_bytes, ops=self._ops)
                profile_written = True
                new_root = {
                    "schema_version": ACTIVE_SCHEMA_VERSION,
                    "active": pointer,
                    "last_good": dict(old_active) if isinstance(old_active, Mapping) else None,
                }
                self._write_active_root(new_root, committed=active_committed)
            except BaseException:
                if profile_written and not active_committed[0]:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            record = {
                "timestamp": applied_at,
                "action": "save",
                "actor": actor,
                "request_id": request_id,
                "mode": mode,
                "serial": serial,
                "profile_id": profile_id,
                "revision": revision,
                "sha256": digest,
                "old_values": previous_controls,
                "new_values": normalized,
                "readback": readback if readback is not None else normalized,
                "result": result,
                "error": error,
                "duration_ms": duration_ms,
            }
            self._append_audit(record)
            return dict(pointer)

    def activate_profile(
        self,
        profile_id: str,
        revision: int | None = None,
        *,
        actor: str = "hmi",
        request_id: int | None = None,
        mode: str = "live",
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        """Jadikan profil yang sudah ada sebagai pointer aktif tanpa membuat revisi baru."""
        with self.lock():
            profile = self.load_profile(profile_id, revision)
            pid = profile["profile_id"]
            rev = profile["revision"]
            path = self._profile_path(pid, rev)
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            root = self._read_active_root() or {}
            old_active = root.get("active") if isinstance(root.get("active"), Mapping) else None
            old_values = self._load_old_values()
            applied_at = self._clock()
            pointer = {
                "profile_id": pid,
                "revision": rev,
                "sha256": digest,
                "applied_at": applied_at,
            }
            new_root = {
                "schema_version": ACTIVE_SCHEMA_VERSION,
                "active": pointer,
                "last_good": dict(old_active) if isinstance(old_active, Mapping) else None,
            }
            self._write_active_root(new_root)
            self._append_audit(
                {
                    "timestamp": applied_at,
                    "action": "load",
                    "actor": actor,
                    "request_id": request_id,
                    "mode": mode,
                    "serial": profile["camera"]["serial"],
                    "profile_id": pid,
                    "revision": rev,
                    "sha256": digest,
                    "old_values": old_values,
                    "new_values": profile["controls"],
                    "readback": profile["controls"],
                    "result": "ok",
                    "error": None,
                    "duration_ms": duration_ms,
                }
            )
            return dict(pointer)

    def revert(
        self,
        *,
        actor: str = "hmi",
        request_id: int | None = None,
        mode: str = "live",
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        with self.lock():
            root = self._read_active_root()
            if not root or not isinstance(root.get("active"), Mapping):
                raise ProfileValidationError("tidak ada pointer aktif")
            active = root["active"]
            last_good = root.get("last_good")
            if not isinstance(last_good, Mapping):
                raise ProfileValidationError("last_good tidak tersedia")
            # Validasi pointer last_good terhadap file dan hash sebelum commit.
            pointer_id = _validate_profile_id(str(last_good.get("profile_id", "")))
            pointer_revision = last_good.get("revision")
            pointer_hash = last_good.get("sha256")
            if not isinstance(pointer_revision, int) or pointer_revision < 1:
                raise ProfileValidationError("revision last_good tidak valid")
            if not isinstance(pointer_hash, str) or len(pointer_hash) != 64:
                raise ProfileValidationError("sha256 last_good tidak valid")
            restored = self._load_profile_path(
                self._profile_path(pointer_id, pointer_revision), expected_hash=pointer_hash
            )
            new_active = {
                "profile_id": pointer_id,
                "revision": pointer_revision,
                "sha256": pointer_hash.lower(),
                "applied_at": self._clock(),
            }
            new_root = {
                "schema_version": ACTIVE_SCHEMA_VERSION,
                "active": new_active,
                "last_good": dict(active),
            }
            self._write_active_root(new_root)
            record = {
                "timestamp": new_active["applied_at"],
                "action": "revert",
                "actor": actor,
                "request_id": request_id,
                "mode": mode,
                "serial": restored["camera"]["serial"],
                "profile_id": pointer_id,
                "revision": pointer_revision,
                "sha256": pointer_hash.lower(),
                "old_values": [],
                "new_values": restored["controls"],
                "readback": restored["controls"],
                "result": "ok",
                "error": None,
                "duration_ms": duration_ms,
            }
            self._append_audit(record)
            return dict(new_active)

    def resolve_for_camera(self, serial: str, model: str) -> ResolvedProfile:
        camera = {"serial": str(serial), "model": str(model)}
        root = self._read_active_root()
        warnings: list[str] = []
        if root is None:
            return ResolvedProfile(None, "none", ("active.json tidak ada",))
        if not root:
            return ResolvedProfile(None, "none", ("active.json rusak atau schema salah",))
        for key, source in (("active", "active"), ("last_good", "last_good")):
            pointer = root.get(key)
            if not isinstance(pointer, Mapping):
                warnings.append(f"{key} tidak ada")
                continue
            try:
                profile = self._resolve_pointer(pointer, camera)
                return ResolvedProfile(profile, source, tuple(warnings))
            except ProfileValidationError as exc:
                warnings.append(f"{key} gagal: {exc}")
        return ResolvedProfile(None, "none", tuple(warnings))
