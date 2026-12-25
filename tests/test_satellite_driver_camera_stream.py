"""The camera stream's frames are cut by each part's Content-Length (core/devices/drivers/satellite.py)."""
import pytest

from core.devices.drivers import satellite


def _part(jpeg):
    return b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg) + jpeg + b"\r\n"


def test_frames_come_out_whole_however_the_stream_is_cut():
    a, b = b"\xff\xd8" + b"A" * 700 + b"\r\n\r\n--frame" + b"\xff\xd9", b"\xff\xd8" + b"B" * 90 + b"\xff\xd9"   # a frame may hold the boundary's own bytes
    raw = _part(a) + _part(b)
    for size in (1, 7, 64, len(raw)):
        chunks = [raw[k:k + size] for k in range(0, len(raw), size)]
        assert list(satellite.jpeg_parts(chunks)) == [a, b]


def test_a_stream_without_lengths_or_with_a_huge_frame_is_refused():
    with pytest.raises(satellite.Problem):
        list(satellite.jpeg_parts([b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8\xff\xd9"]))
    with pytest.raises(satellite.Problem):
        list(satellite.jpeg_parts([b"--frame\r\nContent-Length: %d\r\n\r\n" % (satellite.CAMERA_FRAME_MAX + 1)]))
