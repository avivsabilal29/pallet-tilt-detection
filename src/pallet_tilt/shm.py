"""Kontrak shared memory: FrameResult v1 (double buffer + seqlock) dan preview slot JPEG."""

from __future__ import annotations

import ctypes
import mmap
import os
import struct
import threading
import time
from pathlib import Path
from typing import NamedTuple

FRAME_RESULT_VERSION = 1
RESULT_MAGIC = 0x50544C54  # "PTLT"
RESULT_HEADER_SIZE = 64
RESULT_SLOT_SIZE = 56
RESULT_SHM_SIZE = RESULT_HEADER_SIZE + 2 * RESULT_SLOT_SIZE

RESULT_MAGIC_OFFSET = 0
RESULT_VERSION_OFFSET = 4
RESULT_ACTIVE_SLOT_OFFSET = 8
RESULT_SEQLOCK0_OFFSET = 12
RESULT_SEQLOCK1_OFFSET = 16
RESULT_STATE_OFFSET = 20
RESULT_MISSED_OFFSET = 24
RESULT_DEADLINE_MISSES_OFFSET = 32
RESULT_WRITER_DROPPED_OFFSET = 40
RESULT_RING_DEPTH_OFFSET = 48
RESULT_WRITER_QUEUE_OFFSET = 52

RESULT_STATE_RUNNING = 0
RESULT_STATE_DEGRADED = 1
RESULT_STATE_NAMES = {
    RESULT_STATE_RUNNING: "RUNNING",
    RESULT_STATE_DEGRADED: "DEGRADED",
}


class FrameResultV1(ctypes.Structure):
    """Layout FrameResult v1; offset dan ukuran di-freeze oleh tests/test_contract.py."""

    _fields_ = [
        ("version", ctypes.c_uint16),
        ("seq", ctypes.c_uint64),
        ("ts_capture_ns", ctypes.c_uint64),
        ("ts_decision_ns", ctypes.c_uint64),
        ("tilt_deg", ctypes.c_float),
        ("offset_x_px", ctypes.c_float),
        ("offset_y_px", ctypes.c_float),
        ("verdict", ctypes.c_uint8),
        ("reason", ctypes.c_uint16),
        ("latency_ms", ctypes.c_float),
    ]


FRAME_RESULT_SIZE = ctypes.sizeof(FrameResultV1)
FRAME_RESULT_OFFSETS = {
    name: getattr(FrameResultV1, name).offset for name, _ in FrameResultV1._fields_
}
# Layout diharapkan sama dengan struct C++ (alignment natural x86_64).
EXPECTED_FRAME_RESULT_OFFSETS = {
    "version": 0,
    "seq": 8,
    "ts_capture_ns": 16,
    "ts_decision_ns": 24,
    "tilt_deg": 32,
    "offset_x_px": 36,
    "offset_y_px": 40,
    "verdict": 44,
    "reason": 46,
    "latency_ms": 48,
}
EXPECTED_FRAME_RESULT_SIZE = 56

PREVIEW_MAGIC = 0x50545056  # "PTPV"
PREVIEW_LAYOUT_VERSION = 1
PREVIEW_HEADER_SIZE = 64
PREVIEW_JPEG_MAX = 1024 * 1024
PREVIEW_SHM_SIZE = PREVIEW_HEADER_SIZE + PREVIEW_JPEG_MAX

PREVIEW_MAGIC_OFFSET = 0
PREVIEW_VERSION_OFFSET = 4
PREVIEW_SEQ_OFFSET = 8
PREVIEW_TS_NS_OFFSET = 16
PREVIEW_LENGTH_OFFSET = 24
PREVIEW_SEQLOCK_OFFSET = 28
PREVIEW_HEARTBEAT_NS_OFFSET = 32

CAPTURE_MAGIC = 0x50544350  # "PTCP"
CAPTURE_LAYOUT_VERSION = 1
CAPTURE_HEADER_SIZE = 32
CAPTURE_PATH_MAX = 256
CAPTURE_SHM_SIZE = CAPTURE_HEADER_SIZE + CAPTURE_PATH_MAX
CAPTURE_REQUEST_ID_OFFSET = 8
CAPTURE_ACK_ID_OFFSET = 16
CAPTURE_ACK_STATE_OFFSET = 24
CAPTURE_ACK_PATH_LENGTH_OFFSET = 28
CAPTURE_PATH_OFFSET = 32
CAPTURE_ACK_PENDING = 0
CAPTURE_ACK_SAVED = 1
CAPTURE_ACK_ERROR = 2

SETTINGS_MAGIC = 0x50545353  # "PTSS"
SETTINGS_LAYOUT_VERSION = 1
SETTINGS_HEADER_SIZE = 128
SETTINGS_ENTRY_SIZE = 32
SETTINGS_MAX_REQUEST_ENTRIES = 16
SETTINGS_MAX_APPLY_ENTRIES = 4
SETTINGS_MAX_SNAPSHOT_ENTRIES = 128
SETTINGS_REQUEST_OFFSET = 128
SETTINGS_REQUEST_BYTES = SETTINGS_MAX_REQUEST_ENTRIES * SETTINGS_ENTRY_SIZE
SETTINGS_ACK_OFFSET = 640
SETTINGS_ACK_BYTES = SETTINGS_MAX_REQUEST_ENTRIES * SETTINGS_ENTRY_SIZE
SETTINGS_SNAPSHOT_META_OFFSET = 1152
SETTINGS_SNAPSHOT_META_SIZE = 256
SETTINGS_SNAPSHOT_ENTRIES_OFFSET = 1408
SETTINGS_SNAPSHOT_ENTRIES_BYTES = SETTINGS_MAX_SNAPSHOT_ENTRIES * SETTINGS_ENTRY_SIZE
SETTINGS_SHM_SIZE = 16384

SETTINGS_MAGIC_OFFSET = 0
SETTINGS_VERSION_OFFSET = 4
SETTINGS_GENERATION_OFFSET = 8
SETTINGS_REQUEST_ID_OFFSET = 16
SETTINGS_REQUEST_MODE_OFFSET = 24
SETTINGS_REQUEST_COUNT_OFFSET = 28
SETTINGS_ACK_ID_OFFSET = 32
SETTINGS_ACK_STATE_OFFSET = 40
SETTINGS_ACK_ERROR_OFFSET = 44
SETTINGS_ACK_COUNT_OFFSET = 48
SETTINGS_SNAPSHOT_SEQ_OFFSET = 56
SETTINGS_SNAPSHOT_SEQLOCK_OFFSET = 64
SETTINGS_SNAPSHOT_COUNT_OFFSET = 68

SETTINGS_DEVICE_MODEL_MAX = 64
SETTINGS_DEVICE_SERIAL_MAX = 32
SETTINGS_DEVICE_FIRMWARE_MAX = 96

SETTINGS_MODE_LIVE = 0
SETTINGS_MODE_TUNING = 1
SETTINGS_ACK_PENDING = 0
SETTINGS_ACK_APPLIED = 1
SETTINGS_ACK_REJECTED = 2
SETTINGS_ACK_FAILED = 3

DEFAULT_RESULT_PATH = "/dev/shm/pallet_tilt_result"
DEFAULT_PREVIEW_PATH = "/dev/shm/pallet_tilt_preview"
DEFAULT_CAPTURE_PATH = "/dev/shm/pallet_tilt_capture"
DEFAULT_SETTINGS_PATH = "/dev/shm/pallet_tilt_settings"


def result_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_RESULT", DEFAULT_RESULT_PATH)


def preview_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_PREVIEW", DEFAULT_PREVIEW_PATH)


def capture_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_CAPTURE", DEFAULT_CAPTURE_PATH)


def settings_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_SETTINGS", DEFAULT_SETTINGS_PATH)


def result_seqlock_offset(slot: int) -> int:
    if slot not in (0, 1):
        raise ValueError(f"slot tidak valid: {slot}")
    return RESULT_SEQLOCK0_OFFSET + 4 * slot


def result_slot_offset(slot: int) -> int:
    if slot not in (0, 1):
        raise ValueError(f"slot tidak valid: {slot}")
    return RESULT_HEADER_SIZE + slot * RESULT_SLOT_SIZE


class PreviewFrame(NamedTuple):
    seq: int
    ts_ns: int
    jpeg: bytes
    heartbeat_ns: int


class ShmResultWriter:
    """Penulis double buffer FrameResult v1 dengan seqlock per slot."""

    def __init__(self, path: str | Path = DEFAULT_RESULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o666)
        self._file = os.fdopen(fd, "r+b", buffering=0)
        self._file.truncate(RESULT_SHM_SIZE)
        self._mm = mmap.mmap(self._file.fileno(), RESULT_SHM_SIZE)
        self._reset()
        self._active = 0
        self._seq_locks = [0, 0]
        self._health_lock = threading.Lock()

    def _reset(self) -> None:
        self._mm[:RESULT_SHM_SIZE] = b"\x00" * RESULT_SHM_SIZE
        struct.pack_into("<I", self._mm, RESULT_MAGIC_OFFSET, RESULT_MAGIC)
        struct.pack_into("<I", self._mm, RESULT_VERSION_OFFSET, FRAME_RESULT_VERSION)

    def write(self, result: FrameResultV1) -> None:
        if not isinstance(result, FrameResultV1):
            raise TypeError("result harus FrameResultV1")
        slot = 1 - self._active
        odd = (self._seq_locks[slot] + 1) & 0xFFFFFFFF
        if odd % 2 == 0:
            odd = (odd + 1) & 0xFFFFFFFF
        struct.pack_into("<I", self._mm, result_seqlock_offset(slot), odd)
        offset = result_slot_offset(slot)
        self._mm[offset : offset + FRAME_RESULT_SIZE] = bytes(result)
        even = (odd + 1) & 0xFFFFFFFF
        struct.pack_into("<I", self._mm, result_seqlock_offset(slot), even)
        self._seq_locks[slot] = even
        self._active = slot
        struct.pack_into("<I", self._mm, RESULT_ACTIVE_SLOT_OFFSET, slot)

    def write_health(
        self,
        *,
        state: int = RESULT_STATE_RUNNING,
        missed: int = 0,
        deadline_misses: int = 0,
        writer_dropped: int = 0,
        ring_depth: int = 0,
        writer_queue: int = 0,
    ) -> None:
        with self._health_lock:
            struct.pack_into("<I", self._mm, RESULT_STATE_OFFSET, int(state) & 0xFFFFFFFF)
            struct.pack_into("<Q", self._mm, RESULT_MISSED_OFFSET, int(missed) & 0xFFFFFFFFFFFFFFFF)
            struct.pack_into(
                "<Q",
                self._mm,
                RESULT_DEADLINE_MISSES_OFFSET,
                int(deadline_misses) & 0xFFFFFFFFFFFFFFFF,
            )
            struct.pack_into(
                "<Q",
                self._mm,
                RESULT_WRITER_DROPPED_OFFSET,
                int(writer_dropped) & 0xFFFFFFFFFFFFFFFF,
            )
            struct.pack_into("<I", self._mm, RESULT_RING_DEPTH_OFFSET, int(ring_depth) & 0xFFFFFFFF)
            struct.pack_into(
                "<I", self._mm, RESULT_WRITER_QUEUE_OFFSET, int(writer_queue) & 0xFFFFFFFF
            )

    def set_active_slot_for_test(self, slot: int) -> None:
        """Hanya untuk test kontrak; menandai slot seolah sedang ditulis (kunci ganjil)."""
        if slot not in (0, 1):
            raise ValueError("slot harus 0 atau 1")
        odd = (self._seq_locks[slot] + 1) & 0xFFFFFFFF
        if odd % 2 == 0:
            odd = (odd + 1) & 0xFFFFFFFF
        struct.pack_into("<I", self._mm, result_seqlock_offset(slot), odd)
        struct.pack_into("<I", self._mm, RESULT_ACTIVE_SLOT_OFFSET, slot)
        self._active = slot

    def close(self) -> None:
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            self._file.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class ShmResultReader:
    def __init__(self, path: str | Path = DEFAULT_RESULT_PATH):
        self.path = Path(path)

    def _read_once(self) -> FrameResultV1 | None:
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError:
            return None
        try:
            if os.fstat(fd).st_size < RESULT_SHM_SIZE:
                return None
            with mmap.mmap(fd, RESULT_SHM_SIZE, access=mmap.ACCESS_READ) as mm:
                magic = struct.unpack_from("<I", mm, RESULT_MAGIC_OFFSET)[0]
                layout = struct.unpack_from("<I", mm, RESULT_VERSION_OFFSET)[0]
                if magic != RESULT_MAGIC or layout != FRAME_RESULT_VERSION:
                    return None
                for _ in range(3):
                    active = struct.unpack_from("<I", mm, RESULT_ACTIVE_SLOT_OFFSET)[0]
                    if active not in (0, 1):
                        return None
                    lock_offset = result_seqlock_offset(active)
                    lock1 = struct.unpack_from("<I", mm, lock_offset)[0]
                    if lock1 == 0 or lock1 & 1:
                        continue
                    offset = result_slot_offset(active)
                    raw = mm[offset : offset + FRAME_RESULT_SIZE]
                    lock2 = struct.unpack_from("<I", mm, lock_offset)[0]
                    active2 = struct.unpack_from("<I", mm, RESULT_ACTIVE_SLOT_OFFSET)[0]
                    if lock2 != lock1 or active2 != active:
                        continue
                    result = FrameResultV1.from_buffer_copy(raw)
                    if int(result.version) != FRAME_RESULT_VERSION:
                        continue
                    return result
                return None
        except (OSError, ValueError):
            return None
        finally:
            os.close(fd)

    def read_health(self) -> dict | None:
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError:
            return None
        try:
            if os.fstat(fd).st_size < RESULT_SHM_SIZE:
                return None
            with mmap.mmap(fd, RESULT_SHM_SIZE, access=mmap.ACCESS_READ) as mm:
                magic = struct.unpack_from("<I", mm, RESULT_MAGIC_OFFSET)[0]
                layout = struct.unpack_from("<I", mm, RESULT_VERSION_OFFSET)[0]
                if magic != RESULT_MAGIC or layout != FRAME_RESULT_VERSION:
                    return None
                state = struct.unpack_from("<I", mm, RESULT_STATE_OFFSET)[0]
                return {
                    "state": int(state),
                    "state_name": RESULT_STATE_NAMES.get(int(state), "UNKNOWN"),
                    "missed": int(struct.unpack_from("<Q", mm, RESULT_MISSED_OFFSET)[0]),
                    "deadline_misses": int(
                        struct.unpack_from("<Q", mm, RESULT_DEADLINE_MISSES_OFFSET)[0]
                    ),
                    "writer_dropped": int(
                        struct.unpack_from("<Q", mm, RESULT_WRITER_DROPPED_OFFSET)[0]
                    ),
                    "ring_depth": int(struct.unpack_from("<I", mm, RESULT_RING_DEPTH_OFFSET)[0]),
                    "writer_queue": int(
                        struct.unpack_from("<I", mm, RESULT_WRITER_QUEUE_OFFSET)[0]
                    ),
                }
        except (OSError, ValueError):
            return None
        finally:
            os.close(fd)

    def read(self, timeout_ms: float = 0.0, retry_delay_s: float = 0.001) -> FrameResultV1 | None:
        deadline = time.monotonic() + max(0.0, float(timeout_ms)) / 1000.0
        while True:
            result = self._read_once()
            if result is not None:
                return result
            if time.monotonic() >= deadline:
                return None
            time.sleep(max(0.0, retry_delay_s))


class ShmPreviewWriter:
    """Penulis satu slot preview JPEG drop-oldest dengan seqlock dan heartbeat."""

    def __init__(self, path: str | Path = DEFAULT_PREVIEW_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o666)
        self._file = os.fdopen(fd, "r+b", buffering=0)
        self._file.truncate(PREVIEW_SHM_SIZE)
        self._mm = mmap.mmap(self._file.fileno(), PREVIEW_SHM_SIZE)
        self._mm[:PREVIEW_SHM_SIZE] = b"\x00" * PREVIEW_SHM_SIZE
        struct.pack_into("<I", self._mm, PREVIEW_MAGIC_OFFSET, PREVIEW_MAGIC)
        struct.pack_into("<I", self._mm, PREVIEW_VERSION_OFFSET, PREVIEW_LAYOUT_VERSION)
        self._lock = 0
        self._write_lock = threading.Lock()
        self.touch_heartbeat()

    def touch_heartbeat(self) -> None:
        with self._write_lock:
            struct.pack_into(
                "<Q", self._mm, PREVIEW_HEARTBEAT_NS_OFFSET, time.monotonic_ns()
            )

    def write(self, seq: int, ts_ns: int, jpeg: bytes) -> None:
        payload = bytes(jpeg)
        if len(payload) > PREVIEW_JPEG_MAX:
            raise ValueError(f"JPEG {len(payload)} byte melebihi batas {PREVIEW_JPEG_MAX}")
        with self._write_lock:
            odd = (self._lock + 1) & 0xFFFFFFFF
            if odd % 2 == 0:
                odd = (odd + 1) & 0xFFFFFFFF
            struct.pack_into("<I", self._mm, PREVIEW_SEQLOCK_OFFSET, odd)
            struct.pack_into("<Q", self._mm, PREVIEW_SEQ_OFFSET, int(seq) & 0xFFFFFFFFFFFFFFFF)
            struct.pack_into("<Q", self._mm, PREVIEW_TS_NS_OFFSET, int(ts_ns) & 0xFFFFFFFFFFFFFFFF)
            start = PREVIEW_HEADER_SIZE
            self._mm[start : start + len(payload)] = payload
            struct.pack_into("<I", self._mm, PREVIEW_LENGTH_OFFSET, len(payload))
            struct.pack_into("<Q", self._mm, PREVIEW_HEARTBEAT_NS_OFFSET, time.monotonic_ns())
            even = (odd + 1) & 0xFFFFFFFF
            struct.pack_into("<I", self._mm, PREVIEW_SEQLOCK_OFFSET, even)
            self._lock = even

    def close(self) -> None:
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            self._file.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class ShmPreviewReader:
    def __init__(self, path: str | Path = DEFAULT_PREVIEW_PATH):
        self.path = Path(path)

    def _open_mm(self):
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError:
            return None, None, None
        try:
            if os.fstat(fd).st_size < PREVIEW_SHM_SIZE:
                os.close(fd)
                return None, None, None
            mm = mmap.mmap(fd, PREVIEW_SHM_SIZE, access=mmap.ACCESS_READ)
        except (OSError, ValueError):
            os.close(fd)
            return None, None, None
        return mm, fd, mm

    def _read_once(self) -> PreviewFrame | None:
        mm, fd, _ = self._open_mm()
        if mm is None:
            return None
        try:
            magic = struct.unpack_from("<I", mm, PREVIEW_MAGIC_OFFSET)[0]
            layout = struct.unpack_from("<I", mm, PREVIEW_VERSION_OFFSET)[0]
            if magic != PREVIEW_MAGIC or layout != PREVIEW_LAYOUT_VERSION:
                return None
            for _ in range(3):
                lock1 = struct.unpack_from("<I", mm, PREVIEW_SEQLOCK_OFFSET)[0]
                if lock1 == 0 or lock1 & 1:
                    continue
                seq = struct.unpack_from("<Q", mm, PREVIEW_SEQ_OFFSET)[0]
                ts_ns = struct.unpack_from("<Q", mm, PREVIEW_TS_NS_OFFSET)[0]
                length = struct.unpack_from("<I", mm, PREVIEW_LENGTH_OFFSET)[0]
                heartbeat = struct.unpack_from("<Q", mm, PREVIEW_HEARTBEAT_NS_OFFSET)[0]
                if length == 0 or length > PREVIEW_JPEG_MAX:
                    return None
                start = PREVIEW_HEADER_SIZE
                payload = bytes(mm[start : start + length])
                lock2 = struct.unpack_from("<I", mm, PREVIEW_SEQLOCK_OFFSET)[0]
                if lock2 != lock1 or lock2 & 1:
                    continue
                return PreviewFrame(seq=int(seq), ts_ns=int(ts_ns), jpeg=payload, heartbeat_ns=int(heartbeat))
            return None
        except (OSError, ValueError):
            return None
        finally:
            try:
                mm.close()
            except Exception:
                pass
            os.close(fd)

    def read(self, timeout_ms: float = 0.0, retry_delay_s: float = 0.001) -> PreviewFrame | None:
        deadline = time.monotonic() + max(0.0, float(timeout_ms)) / 1000.0
        while True:
            frame = self._read_once()
            if frame is not None:
                return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(max(0.0, retry_delay_s))

    def heartbeat_ns(self) -> int | None:
        mm, fd, _ = self._open_mm()
        if mm is None:
            return None
        try:
            magic = struct.unpack_from("<I", mm, PREVIEW_MAGIC_OFFSET)[0]
            layout = struct.unpack_from("<I", mm, PREVIEW_VERSION_OFFSET)[0]
            if magic != PREVIEW_MAGIC or layout != PREVIEW_LAYOUT_VERSION:
                return None
            value = struct.unpack_from("<Q", mm, PREVIEW_HEARTBEAT_NS_OFFSET)[0]
            return int(value) if value else None
        except (OSError, ValueError):
            return None
        finally:
            try:
                mm.close()
            except Exception:
                pass
            os.close(fd)


def read_result(timeout_ms: float = 0.0, path: str | Path | None = None) -> FrameResultV1 | None:
    return ShmResultReader(path or result_path_from_env()).read(timeout_ms=timeout_ms)


def read_preview(timeout_ms: float = 0.0, path: str | Path | None = None) -> PreviewFrame | None:
    return ShmPreviewReader(path or preview_path_from_env()).read(timeout_ms=timeout_ms)


class CaptureControl:
    """Shared memory request/ack untuk capture foto full-resolution dari HMI."""

    def __init__(self, path: str | Path = DEFAULT_CAPTURE_PATH, reset: bool = False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o666)
        if os.fstat(self._fd).st_size < CAPTURE_SHM_SIZE:
            os.ftruncate(self._fd, CAPTURE_SHM_SIZE)
        self._mm = mmap.mmap(self._fd, CAPTURE_SHM_SIZE)
        magic = struct.unpack_from("<I", self._mm, 0)[0]
        version = struct.unpack_from("<I", self._mm, 4)[0]
        if reset or magic != CAPTURE_MAGIC or version != CAPTURE_LAYOUT_VERSION:
            self._mm[:CAPTURE_SHM_SIZE] = b"\x00" * CAPTURE_SHM_SIZE
            struct.pack_into("<I", self._mm, 0, CAPTURE_MAGIC)
            struct.pack_into("<I", self._mm, 4, CAPTURE_LAYOUT_VERSION)
            struct.pack_into("<I", self._mm, CAPTURE_ACK_STATE_OFFSET, CAPTURE_ACK_PENDING)

    def close(self) -> None:
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            os.close(self._fd)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def set_request(self, request_id: int) -> None:
        request_id = int(request_id) & 0xFFFFFFFFFFFFFFFF
        struct.pack_into("<Q", self._mm, CAPTURE_ACK_ID_OFFSET, 0)
        struct.pack_into("<I", self._mm, CAPTURE_ACK_STATE_OFFSET, CAPTURE_ACK_PENDING)
        struct.pack_into("<I", self._mm, CAPTURE_ACK_PATH_LENGTH_OFFSET, 0)
        struct.pack_into("<Q", self._mm, CAPTURE_REQUEST_ID_OFFSET, request_id)

    def read_request(self) -> int:
        return int(struct.unpack_from("<Q", self._mm, CAPTURE_REQUEST_ID_OFFSET)[0])

    def write_ack(self, request_id: int, ok: bool, filename: str = "") -> None:
        request_id = int(request_id) & 0xFFFFFFFFFFFFFFFF
        self._mm[CAPTURE_PATH_OFFSET : CAPTURE_PATH_OFFSET + CAPTURE_PATH_MAX] = (
            b"\x00" * CAPTURE_PATH_MAX
        )
        if ok and filename:
            payload = filename.encode("utf-8")[: CAPTURE_PATH_MAX - 1]
            self._mm[CAPTURE_PATH_OFFSET : CAPTURE_PATH_OFFSET + len(payload)] = payload
            struct.pack_into("<I", self._mm, CAPTURE_ACK_PATH_LENGTH_OFFSET, len(payload))
            struct.pack_into("<I", self._mm, CAPTURE_ACK_STATE_OFFSET, CAPTURE_ACK_SAVED)
        else:
            struct.pack_into("<I", self._mm, CAPTURE_ACK_PATH_LENGTH_OFFSET, 0)
            struct.pack_into("<I", self._mm, CAPTURE_ACK_STATE_OFFSET, CAPTURE_ACK_ERROR)
        struct.pack_into("<Q", self._mm, CAPTURE_ACK_ID_OFFSET, request_id)

    def read_ack(self) -> dict[str, int | str | None] | None:
        ack_id = int(struct.unpack_from("<Q", self._mm, CAPTURE_ACK_ID_OFFSET)[0])
        state = int(struct.unpack_from("<I", self._mm, CAPTURE_ACK_STATE_OFFSET)[0])
        length = int(struct.unpack_from("<I", self._mm, CAPTURE_ACK_PATH_LENGTH_OFFSET)[0])
        if length > CAPTURE_PATH_MAX - 1:
            length = 0
        raw = bytes(
            self._mm[CAPTURE_PATH_OFFSET : CAPTURE_PATH_OFFSET + length]
        )
        try:
            filename = raw.decode("utf-8")
        except UnicodeDecodeError:
            filename = ""
        return {
            "request_id": int(struct.unpack_from("<Q", self._mm, CAPTURE_REQUEST_ID_OFFSET)[0]),
            "ack_id": ack_id,
            "state": state,
            "filename": filename,
        }


class SettingsEntry(ctypes.Structure):
    """Entry fixed-layout untuk mailbox settings v1; 32 byte."""

    _fields_ = [
        ("field_id", ctypes.c_uint16),
        ("selector_id", ctypes.c_uint16),
        ("flags", ctypes.c_uint32),
        ("value_i64", ctypes.c_int64),
        ("value_f64", ctypes.c_double),
        ("error_code", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
    ]


class SettingsSnapshotMeta(ctypes.Structure):
    """Metadata snapshot settings v1; 256 byte."""

    _fields_ = [
        ("device_model", ctypes.c_char * SETTINGS_DEVICE_MODEL_MAX),
        ("device_serial", ctypes.c_char * SETTINGS_DEVICE_SERIAL_MAX),
        ("device_firmware", ctypes.c_char * SETTINGS_DEVICE_FIRMWARE_MAX),
        ("captured_at_ns", ctypes.c_uint64),
        ("entry_count", ctypes.c_uint32),
        ("reserved0", ctypes.c_uint32),
        ("reserved", ctypes.c_uint8 * 48),
    ]


SETTINGS_ENTRY_ACTUAL_SIZE = ctypes.sizeof(SettingsEntry)
SETTINGS_SNAPSHOT_META_ACTUAL_SIZE = ctypes.sizeof(SettingsSnapshotMeta)
SETTINGS_ENTRY_OFFSETS = {
    name: getattr(SettingsEntry, name).offset for name, _ in SettingsEntry._fields_
}


def _settings_meta_bytes(meta: dict) -> bytes:
    obj = SettingsSnapshotMeta()
    model = str(meta.get("device_model", "")).encode("utf-8")[: SETTINGS_DEVICE_MODEL_MAX - 1]
    serial = str(meta.get("device_serial", "")).encode("utf-8")[: SETTINGS_DEVICE_SERIAL_MAX - 1]
    firmware = str(meta.get("device_firmware", "")).encode("utf-8")[: SETTINGS_DEVICE_FIRMWARE_MAX - 1]
    obj.device_model = model
    obj.device_serial = serial
    obj.device_firmware = firmware
    obj.captured_at_ns = int(meta.get("captured_at_ns", 0)) & 0xFFFFFFFFFFFFFFFF
    obj.entry_count = int(meta.get("entry_count", 0)) & 0xFFFFFFFF
    return bytes(obj)


def _settings_meta_dict(raw: bytes) -> dict:
    obj = SettingsSnapshotMeta.from_buffer_copy(raw)
    def _text(field: bytes | str) -> str:
        if isinstance(field, str):
            return field.split("\x00", 1)[0]
        return field.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    return {
        "device_model": _text(obj.device_model),
        "device_serial": _text(obj.device_serial),
        "device_firmware": _text(obj.device_firmware),
        "captured_at_ns": int(obj.captured_at_ns),
        "entry_count": int(obj.entry_count),
    }


class SettingsControl:
    """Mailbox settings v1: request, ack, dan snapshot nilai aktual."""

    def __init__(self, path: str | Path = DEFAULT_SETTINGS_PATH, reset: bool = False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o666)
        self._fd = fd
        if os.fstat(fd).st_size < SETTINGS_SHM_SIZE:
            os.ftruncate(fd, SETTINGS_SHM_SIZE)
        self._mm = mmap.mmap(fd, SETTINGS_SHM_SIZE)
        magic = struct.unpack_from("<I", self._mm, SETTINGS_MAGIC_OFFSET)[0]
        layout = struct.unpack_from("<I", self._mm, SETTINGS_VERSION_OFFSET)[0]
        if reset or magic != SETTINGS_MAGIC or layout != SETTINGS_LAYOUT_VERSION:
            self.initialize(0)

    def close(self) -> None:
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            os.close(self._fd)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _zero(self, offset: int, size: int) -> None:
        self._mm[offset : offset + size] = b"\x00" * size

    def initialize(self, generation: int = 0) -> None:
        self._mm[:SETTINGS_SHM_SIZE] = b"\x00" * SETTINGS_SHM_SIZE
        struct.pack_into("<I", self._mm, SETTINGS_MAGIC_OFFSET, SETTINGS_MAGIC)
        struct.pack_into("<I", self._mm, SETTINGS_VERSION_OFFSET, SETTINGS_LAYOUT_VERSION)
        struct.pack_into("<Q", self._mm, SETTINGS_GENERATION_OFFSET, int(generation) & 0xFFFFFFFFFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_STATE_OFFSET, SETTINGS_ACK_PENDING)
        struct.pack_into("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET, 0)

    def generation(self) -> int:
        return int(struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0])

    def request_id(self) -> int:
        return int(struct.unpack_from("<Q", self._mm, SETTINGS_REQUEST_ID_OFFSET)[0])

    def ack_id(self) -> int:
        return int(struct.unpack_from("<Q", self._mm, SETTINGS_ACK_ID_OFFSET)[0])

    def snapshot_seq(self) -> int:
        return int(struct.unpack_from("<Q", self._mm, SETTINGS_SNAPSHOT_SEQ_OFFSET)[0])

    def write_request(self, request_id: int, generation: int, mode: int, entries: list[SettingsEntry]) -> None:
        if len(entries) > SETTINGS_MAX_REQUEST_ENTRIES:
            raise ValueError("request settings melebihi 16 entry")
        request_id = int(request_id) & 0xFFFFFFFFFFFFFFFF
        generation = int(generation) & 0xFFFFFFFFFFFFFFFF
        # Reset ack ke pending dan tulis payload dulu; request_id dipublikasikan terakhir.
        struct.pack_into("<Q", self._mm, SETTINGS_ACK_ID_OFFSET, 0)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_STATE_OFFSET, SETTINGS_ACK_PENDING)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_ERROR_OFFSET, 0)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_COUNT_OFFSET, 0)
        self._zero(SETTINGS_ACK_OFFSET, SETTINGS_ACK_BYTES)
        self._zero(SETTINGS_REQUEST_OFFSET, SETTINGS_REQUEST_BYTES)
        for index, entry in enumerate(entries):
            if not isinstance(entry, SettingsEntry):
                raise TypeError("entries harus SettingsEntry")
            offset = SETTINGS_REQUEST_OFFSET + index * SETTINGS_ENTRY_SIZE
            self._mm[offset : offset + SETTINGS_ENTRY_SIZE] = bytes(entry)
        struct.pack_into("<Q", self._mm, SETTINGS_GENERATION_OFFSET, generation)
        struct.pack_into("<I", self._mm, SETTINGS_REQUEST_MODE_OFFSET, int(mode) & 0xFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_REQUEST_COUNT_OFFSET, len(entries))
        struct.pack_into("<Q", self._mm, SETTINGS_REQUEST_ID_OFFSET, request_id)

    def read_request(self) -> dict | None:
        magic = struct.unpack_from("<I", self._mm, SETTINGS_MAGIC_OFFSET)[0]
        layout = struct.unpack_from("<I", self._mm, SETTINGS_VERSION_OFFSET)[0]
        if magic != SETTINGS_MAGIC or layout != SETTINGS_LAYOUT_VERSION:
            return None
        request_id = struct.unpack_from("<Q", self._mm, SETTINGS_REQUEST_ID_OFFSET)[0]
        if request_id == 0:
            return None
        generation = struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0]
        mode = struct.unpack_from("<I", self._mm, SETTINGS_REQUEST_MODE_OFFSET)[0]
        count = struct.unpack_from("<I", self._mm, SETTINGS_REQUEST_COUNT_OFFSET)[0]
        if count > SETTINGS_MAX_REQUEST_ENTRIES:
            return None
        entries = []
        for index in range(count):
            offset = SETTINGS_REQUEST_OFFSET + index * SETTINGS_ENTRY_SIZE
            entries.append(SettingsEntry.from_buffer_copy(bytes(self._mm[offset : offset + SETTINGS_ENTRY_SIZE])))
        request_id2 = struct.unpack_from("<Q", self._mm, SETTINGS_REQUEST_ID_OFFSET)[0]
        generation2 = struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0]
        if request_id2 != request_id or generation2 != generation:
            return None
        return {
            "request_id": int(request_id),
            "generation": int(generation),
            "mode": int(mode),
            "count": int(count),
            "entries": entries,
        }

    def write_ack(self, ack_id: int, generation: int, state: int, error_code: int, entries: list[SettingsEntry]) -> None:
        if len(entries) > SETTINGS_MAX_REQUEST_ENTRIES:
            raise ValueError("ack settings melebihi 16 entry")
        ack_id = int(ack_id) & 0xFFFFFFFFFFFFFFFF
        self._zero(SETTINGS_ACK_OFFSET, SETTINGS_ACK_BYTES)
        for index, entry in enumerate(entries):
            if not isinstance(entry, SettingsEntry):
                raise TypeError("entries harus SettingsEntry")
            offset = SETTINGS_ACK_OFFSET + index * SETTINGS_ENTRY_SIZE
            self._mm[offset : offset + SETTINGS_ENTRY_SIZE] = bytes(entry)
        struct.pack_into("<Q", self._mm, SETTINGS_GENERATION_OFFSET, int(generation) & 0xFFFFFFFFFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_STATE_OFFSET, int(state) & 0xFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_ERROR_OFFSET, int(error_code) & 0xFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_ACK_COUNT_OFFSET, len(entries))
        struct.pack_into("<Q", self._mm, SETTINGS_ACK_ID_OFFSET, ack_id)

    def read_ack(self, request_id: int, generation: int) -> dict | None:
        magic = struct.unpack_from("<I", self._mm, SETTINGS_MAGIC_OFFSET)[0]
        layout = struct.unpack_from("<I", self._mm, SETTINGS_VERSION_OFFSET)[0]
        if magic != SETTINGS_MAGIC or layout != SETTINGS_LAYOUT_VERSION:
            return None
        ack_id = struct.unpack_from("<Q", self._mm, SETTINGS_ACK_ID_OFFSET)[0]
        if ack_id == 0 or int(ack_id) != int(request_id):
            return None
        stored_generation = struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0]
        if int(stored_generation) != int(generation):
            return None
        state = struct.unpack_from("<I", self._mm, SETTINGS_ACK_STATE_OFFSET)[0]
        if state == SETTINGS_ACK_PENDING:
            return None
        error_code = struct.unpack_from("<I", self._mm, SETTINGS_ACK_ERROR_OFFSET)[0]
        count = struct.unpack_from("<I", self._mm, SETTINGS_ACK_COUNT_OFFSET)[0]
        if count > SETTINGS_MAX_REQUEST_ENTRIES:
            return None
        entries = []
        for index in range(count):
            offset = SETTINGS_ACK_OFFSET + index * SETTINGS_ENTRY_SIZE
            entries.append(SettingsEntry.from_buffer_copy(bytes(self._mm[offset : offset + SETTINGS_ENTRY_SIZE])))
        ack_id2 = struct.unpack_from("<Q", self._mm, SETTINGS_ACK_ID_OFFSET)[0]
        generation2 = struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0]
        if ack_id2 != ack_id or generation2 != stored_generation:
            return None
        return {
            "ack_id": int(ack_id),
            "generation": int(stored_generation),
            "state": int(state),
            "error_code": int(error_code),
            "count": int(count),
            "entries": entries,
        }

    def write_snapshot(self, generation: int, meta: dict, entries: list[SettingsEntry]) -> int:
        if len(entries) > SETTINGS_MAX_SNAPSHOT_ENTRIES:
            raise ValueError("snapshot settings melebihi 128 entry")
        for entry in entries:
            if not isinstance(entry, SettingsEntry):
                raise TypeError("entries harus SettingsEntry")
        seq = self.snapshot_seq()
        new_seq = (seq + 1) & 0xFFFFFFFFFFFFFFFF
        lock = struct.unpack_from("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET)[0]
        odd = (lock + 1) & 0xFFFFFFFF
        if odd % 2 == 0:
            odd = (odd + 1) & 0xFFFFFFFF
        struct.pack_into("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET, odd)
        self._zero(SETTINGS_SNAPSHOT_META_OFFSET, SETTINGS_SNAPSHOT_META_SIZE)
        self._zero(SETTINGS_SNAPSHOT_ENTRIES_OFFSET, SETTINGS_SNAPSHOT_ENTRIES_BYTES)
        meta_bytes = _settings_meta_bytes({**meta, "entry_count": len(entries)})
        self._mm[
            SETTINGS_SNAPSHOT_META_OFFSET : SETTINGS_SNAPSHOT_META_OFFSET + SETTINGS_SNAPSHOT_META_SIZE
        ] = meta_bytes
        for index, entry in enumerate(entries):
            offset = SETTINGS_SNAPSHOT_ENTRIES_OFFSET + index * SETTINGS_ENTRY_SIZE
            self._mm[offset : offset + SETTINGS_ENTRY_SIZE] = bytes(entry)
        struct.pack_into("<Q", self._mm, SETTINGS_SNAPSHOT_SEQ_OFFSET, new_seq)
        struct.pack_into("<Q", self._mm, SETTINGS_GENERATION_OFFSET, int(generation) & 0xFFFFFFFFFFFFFFFF)
        struct.pack_into("<I", self._mm, SETTINGS_SNAPSHOT_COUNT_OFFSET, len(entries))
        even = (odd + 1) & 0xFFFFFFFF
        struct.pack_into("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET, even)
        return int(new_seq)

    def read_snapshot(self) -> dict | None:
        magic = struct.unpack_from("<I", self._mm, SETTINGS_MAGIC_OFFSET)[0]
        layout = struct.unpack_from("<I", self._mm, SETTINGS_VERSION_OFFSET)[0]
        if magic != SETTINGS_MAGIC or layout != SETTINGS_LAYOUT_VERSION:
            return None
        lock1 = struct.unpack_from("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET)[0]
        if lock1 == 0 or lock1 % 2 == 1:
            return None
        seq = struct.unpack_from("<Q", self._mm, SETTINGS_SNAPSHOT_SEQ_OFFSET)[0]
        generation = struct.unpack_from("<Q", self._mm, SETTINGS_GENERATION_OFFSET)[0]
        count = struct.unpack_from("<I", self._mm, SETTINGS_SNAPSHOT_COUNT_OFFSET)[0]
        if count > SETTINGS_MAX_SNAPSHOT_ENTRIES:
            return None
        meta_raw = bytes(
            self._mm[SETTINGS_SNAPSHOT_META_OFFSET : SETTINGS_SNAPSHOT_META_OFFSET + SETTINGS_SNAPSHOT_META_SIZE]
        )
        entries = []
        for index in range(count):
            offset = SETTINGS_SNAPSHOT_ENTRIES_OFFSET + index * SETTINGS_ENTRY_SIZE
            entries.append(SettingsEntry.from_buffer_copy(bytes(self._mm[offset : offset + SETTINGS_ENTRY_SIZE])))
        lock2 = struct.unpack_from("<I", self._mm, SETTINGS_SNAPSHOT_SEQLOCK_OFFSET)[0]
        seq2 = struct.unpack_from("<Q", self._mm, SETTINGS_SNAPSHOT_SEQ_OFFSET)[0]
        if lock2 != lock1 or lock2 % 2 == 1 or seq2 != seq:
            return None
        meta = _settings_meta_dict(meta_raw)
        return {
            "generation": int(generation),
            "seq": int(seq),
            "meta": meta,
            "count": int(count),
            "entries": entries,
        }
