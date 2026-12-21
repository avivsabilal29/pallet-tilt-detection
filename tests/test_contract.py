"""Test kontrak FrameResult v1: layout golden, seqlock, preview slot, reason code."""

from __future__ import annotations

import mmap
import struct

import pytest

from pallet_tilt import shm
from pallet_tilt.decision import (
    REASON_FAILSAFE,
    REASON_NO_DETECTION,
    REASON_OFFSET_X,
    REASON_OFFSET_Y,
    REASON_TILT,
    evaluate,
    reason_code,
)


def _result(
    seq: int = 1,
    ts_capture_ns: int = 1000,
    ts_decision_ns: int = 2000,
    tilt_deg: float = 0.5,
    offset_x_px: float = 2.0,
    offset_y_px: float = -3.0,
    verdict: int = 0,
    reason: int = 0,
    latency_ms: float = 1.0,
) -> shm.FrameResultV1:
    return shm.FrameResultV1(
        version=shm.FRAME_RESULT_VERSION,
        seq=seq,
        ts_capture_ns=ts_capture_ns,
        ts_decision_ns=ts_decision_ns,
        tilt_deg=tilt_deg,
        offset_x_px=offset_x_px,
        offset_y_px=offset_y_px,
        verdict=verdict,
        reason=reason,
        latency_ms=latency_ms,
    )


def test_frame_result_golden_layout():
    assert shm.FRAME_RESULT_SIZE == 56
    assert shm.EXPECTED_FRAME_RESULT_SIZE == 56
    assert shm.FRAME_RESULT_OFFSETS == {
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
    assert shm.FRAME_RESULT_OFFSETS == shm.EXPECTED_FRAME_RESULT_OFFSETS
    assert shm.RESULT_SHM_SIZE == 64 + 2 * 56


def test_result_shared_memory_roundtrip(tmp_path):
    path = tmp_path / "result.shm"
    reader = shm.ShmResultReader(path)
    assert reader.read(timeout_ms=0) is None
    with shm.ShmResultWriter(path) as writer:
        assert reader.read(timeout_ms=0) is None
        writer.write(_result(seq=1, tilt_deg=0.25, offset_x_px=5.0, offset_y_px=-2.5))
        first = reader.read()
        assert first is not None
        assert int(first.version) == shm.FRAME_RESULT_VERSION
        assert int(first.seq) == 1
        assert first.tilt_deg == pytest.approx(0.25)
        assert first.offset_x_px == pytest.approx(5.0)
        assert first.offset_y_px == pytest.approx(-2.5)
        assert int(first.verdict) == 0

        writer.write(_result(seq=2, verdict=1, reason=int(REASON_TILT), latency_ms=3.3))
        second = reader.read()
        assert second is not None
        assert int(second.seq) == 2
        assert int(second.verdict) == 1
        assert int(second.reason) == int(REASON_TILT)
        assert second.latency_ms == pytest.approx(3.3)

    # File shared memory tetap bisa dibaca setelah writer close.
    assert int(reader.read().seq) == 2


def test_seqlock_reader_during_write(tmp_path):
    path = tmp_path / "result.shm"
    reader = shm.ShmResultReader(path)
    with shm.ShmResultWriter(path) as writer:
        writer.write(_result(seq=11))
        assert int(reader.read().seq) == 11
        # Simulasikan writer sedang menulis slot aktif: kunci menjadi ganjil.
        writer.set_active_slot_for_test(1)
        assert reader.read(timeout_ms=0) is None
        assert reader.read(timeout_ms=30) is None
        # Selesaikan tulisan (kunci genap) lewat header mmap langsung.
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.RESULT_SHM_SIZE)
            try:
                offset = shm.result_seqlock_offset(1)
                lock = struct.unpack_from("<I", mm, offset)[0]
                assert lock % 2 == 1
                struct.pack_into("<I", mm, offset, lock + 1)
            finally:
                mm.close()
        assert int(reader.read().seq) == 11


def test_result_health_header_roundtrip(tmp_path):
    path = tmp_path / "result.shm"
    reader = shm.ShmResultReader(path)
    assert reader.read_health() is None
    with shm.ShmResultWriter(path) as writer:
        defaults = reader.read_health()
        assert defaults is not None
        assert defaults["state_name"] == "RUNNING"
        assert defaults["missed"] == 0
        assert defaults["deadline_misses"] == 0
        assert defaults["writer_dropped"] == 0
        assert defaults["ring_depth"] == 0
        assert defaults["writer_queue"] == 0

        writer.write_health(
            state=shm.RESULT_STATE_DEGRADED,
            missed=2,
            deadline_misses=1,
            writer_dropped=4,
            ring_depth=2,
            writer_queue=5,
        )
        health = reader.read_health()
        assert health is not None
        assert health["state"] == shm.RESULT_STATE_DEGRADED
        assert health["state_name"] == "DEGRADED"
        assert health["missed"] == 2
        assert health["deadline_misses"] == 1
        assert health["writer_dropped"] == 4
        assert health["ring_depth"] == 2
        assert health["writer_queue"] == 5
    assert shm.RESULT_STATE_OFFSET == 20
    assert shm.RESULT_MISSED_OFFSET == 24
    assert shm.RESULT_DEADLINE_MISSES_OFFSET == 32
    assert shm.RESULT_WRITER_DROPPED_OFFSET == 40
    assert shm.RESULT_RING_DEPTH_OFFSET == 48
    assert shm.RESULT_WRITER_QUEUE_OFFSET == 52


def test_preview_slot_drop_oldest_and_heartbeat(tmp_path):
    path = tmp_path / "preview.shm"
    reader = shm.ShmPreviewReader(path)
    assert reader.read() is None
    assert reader.heartbeat_ns() is None

    with shm.ShmPreviewWriter(path) as writer:
        heartbeat = reader.heartbeat_ns()
        assert heartbeat is not None and heartbeat > 0
        writer.write(1, 100, b"\xff\xd8first\xff\xd9")
        frame = reader.read()
        assert frame is not None
        assert frame.seq == 1
        assert frame.ts_ns == 100
        assert frame.jpeg == b"\xff\xd8first\xff\xd9"
        assert frame.heartbeat_ns > 0

        for seq in range(2, 6):
            writer.write(seq, seq * 100, f"jpeg-{seq}".encode())
        latest = reader.read()
        assert latest is not None
        assert latest.seq == 5
        assert latest.ts_ns == 500
        assert latest.jpeg == b"jpeg-5"

        with pytest.raises(ValueError):
            writer.write(6, 600, b"x" * (shm.PREVIEW_JPEG_MAX + 1))


def test_reason_code_bitmask():
    thresholds = {"max_tilt_deg": 1.0, "max_offset_px": 20.0}
    assert reason_code(evaluate(0.5, (0.0, 0.0), thresholds), thresholds) == 0

    decision = evaluate(2.0, (25.0, -30.0), thresholds)
    code = reason_code(decision, thresholds)
    assert code & REASON_TILT
    assert code & REASON_OFFSET_X
    assert code & REASON_OFFSET_Y

    assert reason_code(evaluate(None, None, thresholds), thresholds) == REASON_NO_DETECTION
    assert (
        reason_code(evaluate(0.0, (0.0, 0.0), thresholds, failsafe=True), thresholds)
        == REASON_FAILSAFE
    )


def test_capture_control_layout_and_request_ack_roundtrip(tmp_path):
    assert shm.CAPTURE_MAGIC == 0x50544350
    assert shm.CAPTURE_LAYOUT_VERSION == 1
    assert shm.CAPTURE_SHM_SIZE == 32 + 256
    assert shm.CAPTURE_REQUEST_ID_OFFSET == 8
    assert shm.CAPTURE_ACK_ID_OFFSET == 16
    assert shm.CAPTURE_ACK_STATE_OFFSET == 24
    assert shm.CAPTURE_ACK_PATH_LENGTH_OFFSET == 28
    assert shm.CAPTURE_PATH_OFFSET == 32

    path = tmp_path / "capture.shm"
    with shm.CaptureControl(path, reset=True) as control:
        assert control.read_request() == 0
        ack = control.read_ack()
        assert ack is not None
        assert ack["ack_id"] == 0
        assert ack["state"] == shm.CAPTURE_ACK_PENDING
        assert ack["filename"] == ""

        control.set_request(424242)
        assert control.read_request() == 424242
        ack = control.read_ack()
        assert ack is not None and ack["ack_id"] == 0
        assert ack["state"] == shm.CAPTURE_ACK_PENDING

        filename = "capture_20261221_120000_123Z.png"
        control.write_ack(424242, True, filename)
        ack = control.read_ack()
        assert ack is not None
        assert ack["ack_id"] == 424242
        assert ack["state"] == shm.CAPTURE_ACK_SAVED
        assert ack["filename"] == filename

        control.set_request(424243)
        control.write_ack(424243, False)
        ack = control.read_ack()
        assert ack is not None
        assert ack["ack_id"] == 424243
        assert ack["state"] == shm.CAPTURE_ACK_ERROR
        assert ack["filename"] == ""

    with open(path, "r+b") as handle:
        mm = mmap.mmap(handle.fileno(), shm.CAPTURE_SHM_SIZE)
        try:
            assert struct.unpack_from("<I", mm, 0)[0] == shm.CAPTURE_MAGIC
            assert struct.unpack_from("<I", mm, 4)[0] == shm.CAPTURE_LAYOUT_VERSION
            assert struct.unpack_from("<Q", mm, 8)[0] == 424243
            assert struct.unpack_from("<Q", mm, 16)[0] == 424243
            assert struct.unpack_from("<I", mm, 24)[0] == shm.CAPTURE_ACK_ERROR
            assert struct.unpack_from("<I", mm, 28)[0] == 0
        finally:
            mm.close()
