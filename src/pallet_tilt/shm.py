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

DEFAULT_RESULT_PATH = "/dev/shm/pallet_tilt_result"
DEFAULT_PREVIEW_PATH = "/dev/shm/pallet_tilt_preview"
DEFAULT_CAPTURE_PATH = "/dev/shm/pallet_tilt_capture"


def result_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_RESULT", DEFAULT_RESULT_PATH)


def preview_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_PREVIEW", DEFAULT_PREVIEW_PATH)


def capture_path_from_env() -> str:
    return os.environ.get("PALLET_SHM_CAPTURE", DEFAULT_CAPTURE_PATH)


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
