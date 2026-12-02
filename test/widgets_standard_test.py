"""Tests for cola.widgets.standard helpers."""
from unittest.mock import MagicMock

from cola import qtutils
from cola.widgets.standard import MessageBox
from cola.widgets.standard import _clamp_geometry
from cola.widgets.standard import _strip_maximized_geometry_flag
from qtpy import QtCore

# Real saveGeometry() blob captured from a maximised git-cola main window on
# macOS 15 (recorded from ~/.config/git-cola/settings). The byte at offset 44
# is 0x02 ("maximized" flag). Qt does not always write 0x01 here.
_MAXIMIZED_BLOB_B64 = (
    b'AdnQywADAAAAAAAAAAAAJgAABecAAAPVAAAAAAAAAEIAAAXl'
    + b'AAAD0wAAAAACAAAABegAAAAAAAAAQgAABecAAAPV'
)

# Real saveGeometry() blob captured from a non-maximised window (byte 44 is 0).
_NORMAL_BLOB_B64 = (
    b'AdnQywADAAAAAAHgAAAAGQAAB38AAAQ1AAAB4AAAADUAAAd/'
    + b'AAAENQAAAAAAAAAAB4AAAAHgAAAANQAAB38AAAQ1'
)


def _maximized_byte(blob):
    """Return the byte at the well-known maximized-flag offset."""
    return bytes(blob)[44]


def test_strip_clears_the_maximized_flag():
    """A blob with the maximized flag set comes back with byte 44 zeroed."""
    blob_in = QtCore.QByteArray.fromBase64(_MAXIMIZED_BLOB_B64)
    assert _maximized_byte(blob_in) != 0

    blob_out, was_maximized = _strip_maximized_geometry_flag(blob_in)

    assert was_maximized is True
    assert _maximized_byte(blob_out) == 0


def test_strip_preserves_every_other_byte():
    """Only the maximized-flag byte changes; the rest is byte-identical."""
    blob_in = QtCore.QByteArray.fromBase64(_MAXIMIZED_BLOB_B64)
    blob_out, _ = _strip_maximized_geometry_flag(blob_in)

    raw_in = bytes(blob_in)
    raw_out = bytes(blob_out)
    assert len(raw_in) == len(raw_out)
    assert raw_in[:44] == raw_out[:44]
    assert raw_in[45:] == raw_out[45:]


def test_strip_passes_through_normal_geometry_unchanged():
    """A blob that is not maximized comes back as the same object."""
    blob_in = QtCore.QByteArray.fromBase64(_NORMAL_BLOB_B64)
    assert _maximized_byte(blob_in) == 0

    blob_out, was_maximized = _strip_maximized_geometry_flag(blob_in)

    assert was_maximized is False
    assert blob_out is blob_in


def test_strip_ignores_blobs_without_the_qwidget_geometry_magic():
    """Junk bytes that don't start with the QWidget magic are not modified."""
    junk = QtCore.QByteArray(b'\x00\x00\x00\x00not-a-geometry-blob' + b'\xff' * 60)
    out, was_maximized = _strip_maximized_geometry_flag(junk)
    assert was_maximized is False
    assert out is junk


def test_strip_ignores_truncated_blobs():
    """A blob shorter than the maximized-flag offset is left alone."""
    short = QtCore.QByteArray(b'\x01\xd9\xd0\xcb\x00\x00')
    out, was_maximized = _strip_maximized_geometry_flag(short)
    assert was_maximized is False
    assert out is short


def test_strip_treats_any_non_zero_byte_as_maximized():
    """Qt's saveGeometry() has been observed to write 0x02 at this offset,
    so the helper must accept any non-zero value as 'maximized'."""
    raw = bytearray(bytes(QtCore.QByteArray.fromBase64(_NORMAL_BLOB_B64)))
    raw[44] = 0x02
    blob_in = QtCore.QByteArray(bytes(raw))

    blob_out, was_maximized = _strip_maximized_geometry_flag(blob_in)

    assert was_maximized is True
    assert _maximized_byte(blob_out) == 0


def test_clamp_geometry_in_bounds():
    """In-bounds geometry is returned unchanged."""
    assert _clamp_geometry(300, 400, 500, 200, 1920, 1080) == (300, 400, 500, 200)


def test_clamp_geometry_off_right_and_bottom():
    """Coordinates beyond desktop_width - width or desktop_height - height clamp."""
    assert _clamp_geometry(1920, 1080, 500, 200, 1920, 1080) == (1420, 880, 500, 200)
    assert _clamp_geometry(2500, 1500, 500, 200, 1920, 1080) == (1420, 880, 500, 200)


def test_clamp_geometry_negative_coordinates():
    """Negative coordinates (e.g. from a disconnected left/top monitor) clamp to 0."""
    assert _clamp_geometry(-1200, -400, 500, 200, 1920, 1080) == (0, 0, 500, 200)


def test_clamp_geometry_oversized_window():
    """Windows larger than the desktop clamp to desktop dimensions at (0, 0)."""
    assert _clamp_geometry(100, 100, 3000, 2000, 1920, 1080) == (0, 0, 1920, 1080)


def test_messagebox_apply_state_clamps_offscreen_position(monkeypatch):
    """MessageBox.apply_state clamps coordinates to keep the dialog on-screen."""
    monkeypatch.setattr(qtutils, 'desktop_size', lambda: (1920, 1080))
    fake_mbox = MagicMock()

    result = MessageBox.apply_state(
        fake_mbox, {'width': 500, 'height': 200, 'x': 1920, 'y': 1080}
    )

    assert result is True
    fake_mbox.resize.assert_called_once_with(500, 200)
    fake_mbox.move.assert_called_once_with(1420, 880)


def test_messagebox_apply_state_clamps_negative_position(monkeypatch):
    """MessageBox.apply_state clamps negative coordinates to (0, 0)."""
    monkeypatch.setattr(qtutils, 'desktop_size', lambda: (1920, 1080))
    fake_mbox = MagicMock()

    result = MessageBox.apply_state(
        fake_mbox, {'width': 500, 'height': 200, 'x': -1000, 'y': -500}
    )

    assert result is True
    fake_mbox.resize.assert_called_once_with(500, 200)
    fake_mbox.move.assert_called_once_with(0, 0)


def test_messagebox_export_state_clamps_position(monkeypatch):
    """MessageBox.export_state clamps exported coordinates within desktop bounds."""
    monkeypatch.setattr(qtutils, 'desktop_size', lambda: (1920, 1080))
    fake_mbox = MagicMock()
    fake_mbox.width.return_value = 500
    fake_mbox.height.return_value = 200
    fake_mbox.x.return_value = 2200
    fake_mbox.y.return_value = -50

    state = MessageBox.export_state(fake_mbox)

    assert state == {'width': 500, 'height': 200, 'x': 1420, 'y': 0}
