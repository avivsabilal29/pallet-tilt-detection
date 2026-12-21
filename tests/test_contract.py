"""Test kontrak FrameResult v1: layout golden, seqlock, preview slot, reason code."""

from __future__ import annotations

import mmap
import struct

import pytest

from pallet_tilt import settings, shm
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


def test_settings_control_layout_and_request_ack_snapshot_roundtrip(tmp_path):
    path = tmp_path / "settings.shm"
    with shm.SettingsControl(path, reset=True) as control:
        control.initialize(77)
        assert control.generation() == 77
        assert control.request_id() == 0
        assert control.ack_id() == 0
        assert control.snapshot_seq() == 0
        assert control.read_request() is None
        assert control.read_snapshot() is None

        entries = [
            settings.make_entry("exposure_us", 36000.0),
            settings.make_entry("gain_raw", 239),
            settings.make_entry("balance_ratio_abs", 1.75, "Red"),
        ]
        control.write_request(4242, 77, shm.SETTINGS_MODE_LIVE, entries)
        assert control.request_id() == 4242
        request = control.read_request()
        assert request is not None
        assert request["request_id"] == 4242
        assert request["generation"] == 77
        assert request["mode"] == shm.SETTINGS_MODE_LIVE
        assert request["count"] == 3
        assert request["entries"][0].field_id == settings.FieldId.EXPOSURE_US
        assert request["entries"][0].value_f64 == pytest.approx(36000.0)
        assert request["entries"][2].selector_id == settings.SelectorId.RED

        # Ack belum dipublikasikan: state pending dan ack_id nol.
        assert control.read_ack(4242, 77) is None
        ack_entries = [settings.make_entry("exposure_us", 36000.0)]
        control.write_ack(4242, 77, shm.SETTINGS_ACK_APPLIED, 0, ack_entries)
        assert control.ack_id() == 4242
        ack = control.read_ack(4242, 77)
        assert ack is not None
        assert ack["state"] == shm.SETTINGS_ACK_APPLIED
        assert ack["error_code"] == 0
        assert ack["count"] == 1
        assert ack["entries"][0].value_f64 == pytest.approx(36000.0)
        assert control.read_ack(4243, 77) is None
        assert control.read_ack(4242, 78) is None

        meta = {
            "device_model": "acA1920-40gc",
            "device_serial": "24173813",
            "device_firmware": "107761-06;U;acA1920_40g;V1.5-4;1",
            "captured_at_ns": 123456789,
        }
        assert control.write_snapshot(77, meta, entries) == 1
        assert control.snapshot_seq() == 1
        snapshot = control.read_snapshot()
        assert snapshot is not None
        assert snapshot["generation"] == 77
        assert snapshot["seq"] == 1
        assert snapshot["meta"]["device_model"] == "acA1920-40gc"
        assert snapshot["meta"]["device_serial"] == "24173813"
        assert snapshot["meta"]["entry_count"] == 3
        assert snapshot["meta"]["captured_at_ns"] == 123456789
        assert snapshot["count"] == 3
        assert snapshot["entries"][1].value_i64 == 239

    with open(path, "r+b") as handle:
        mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
        try:
            assert struct.unpack_from("<I", mm, 0)[0] == shm.SETTINGS_MAGIC
            assert struct.unpack_from("<I", mm, 4)[0] == shm.SETTINGS_LAYOUT_VERSION
            assert struct.unpack_from("<Q", mm, 8)[0] == 77
            assert struct.unpack_from("<Q", mm, 16)[0] == 4242
            assert struct.unpack_from("<I", mm, 24)[0] == shm.SETTINGS_MODE_LIVE
            assert struct.unpack_from("<I", mm, 28)[0] == 3
            assert struct.unpack_from("<Q", mm, 32)[0] == 4242
            assert struct.unpack_from("<I", mm, 40)[0] == shm.SETTINGS_ACK_APPLIED
            assert struct.unpack_from("<I", mm, 44)[0] == 0
            assert struct.unpack_from("<Q", mm, 56)[0] == 1
            assert struct.unpack_from("<I", mm, 64)[0] % 2 == 0
        finally:
            mm.close()


def test_settings_torn_request_ack_and_snapshot_rejected(tmp_path):
    path = tmp_path / "settings_torn.shm"
    entry = settings.make_entry("gain_raw", 240)
    with shm.SettingsControl(path, reset=True) as control:
        control.initialize(7)
        entry_bytes = bytes(entry)

        # Request payload dan metadata sudah ditulis, request_id belum.
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                mm[shm.SETTINGS_REQUEST_OFFSET : shm.SETTINGS_REQUEST_OFFSET + len(entry_bytes)] = entry_bytes
                struct.pack_into("<Q", mm, shm.SETTINGS_GENERATION_OFFSET, 7)
                struct.pack_into("<I", mm, shm.SETTINGS_REQUEST_MODE_OFFSET, shm.SETTINGS_MODE_LIVE)
                struct.pack_into("<I", mm, shm.SETTINGS_REQUEST_COUNT_OFFSET, 1)
            finally:
                mm.close()
        assert control.read_request() is None
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                struct.pack_into("<Q", mm, shm.SETTINGS_REQUEST_ID_OFFSET, 77)
            finally:
                mm.close()
        request = control.read_request()
        assert request is not None and request["request_id"] == 77
        assert request["entries"][0].value_i64 == 240

        # Ack payload dan state sudah ditulis, ack_id belum.
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                mm[shm.SETTINGS_ACK_OFFSET : shm.SETTINGS_ACK_OFFSET + len(entry_bytes)] = entry_bytes
                struct.pack_into("<Q", mm, shm.SETTINGS_GENERATION_OFFSET, 7)
                struct.pack_into("<I", mm, shm.SETTINGS_ACK_STATE_OFFSET, shm.SETTINGS_ACK_APPLIED)
                struct.pack_into("<I", mm, shm.SETTINGS_ACK_ERROR_OFFSET, 0)
                struct.pack_into("<I", mm, shm.SETTINGS_ACK_COUNT_OFFSET, 1)
            finally:
                mm.close()
        assert control.read_ack(77, 7) is None
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                struct.pack_into("<Q", mm, shm.SETTINGS_ACK_ID_OFFSET, 77)
            finally:
                mm.close()
        ack = control.read_ack(77, 7)
        assert ack is not None and ack["state"] == shm.SETTINGS_ACK_APPLIED
        assert ack["entries"][0].value_i64 == 240

        meta = {"device_model": "acA1920-40gc"}
        control.write_snapshot(7, meta, [entry])
        assert control.read_snapshot() is not None
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                struct.pack_into("<I", mm, shm.SETTINGS_SNAPSHOT_SEQLOCK_OFFSET, 1)
            finally:
                mm.close()
        assert control.read_snapshot() is None
        with open(path, "r+b") as handle:
            mm = mmap.mmap(handle.fileno(), shm.SETTINGS_SHM_SIZE)
            try:
                struct.pack_into("<I", mm, shm.SETTINGS_SNAPSHOT_SEQLOCK_OFFSET, 2)
            finally:
                mm.close()
        assert control.read_snapshot() is not None
