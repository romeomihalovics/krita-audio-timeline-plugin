"""frame_register.py: finding Krita's Animation Timeline "Frame register"
spin box in the Qt widget tree, and PlaybackSync reading the live playback
frame from it (Document.currentTime() is frozen while Krita plays). The
Krita widgets are stood in for by Python subclasses with the same class
names -- PyQt gives each its own QMetaObject, so metaObject().className()
matches what the real C++ classes report.
"""

from unittest.mock import MagicMock

from PyQt5.QtWidgets import QDockWidget, QMainWindow, QSpinBox, QWidget

from ..ui import frame_register
from ..ui.frame_register import FrameRegisterReader, find_frame_register
from .helpers import FakeAnnotatedDocument
from .test_playback_sync import make_playback


class KisAnimTimelineDocker(QDockWidget):
    pass


class KisIntParseSpinBox(QSpinBox):
    pass


def make_krita_window(qtbot, frame=0, prefix="#  ", docker_cls=KisAnimTimelineDocker):
    """A main window laid out like Krita's: a timeline docker whose title
    bar holds the frame register plus an unrelated spin box (the timing
    menu's Clip End field, also a KisIntParseSpinBox)."""
    window = QMainWindow()
    qtbot.addWidget(window)
    docker = docker_cls("Animation Timeline", window)
    titlebar = QWidget(docker)
    clip_end = KisIntParseSpinBox(titlebar)
    clip_end.setPrefix("Clip End: ")
    register = KisIntParseSpinBox(titlebar)
    register.setRange(0, 100000)
    register.setPrefix(prefix)
    register.setValue(frame)
    return window, register


# ---------------------------------------------------------------- finding it
def test_finds_frame_register_in_timeline_docker(qtbot):
    window, register = make_krita_window(qtbot)
    assert find_frame_register([window]) is register


def test_ignores_spin_boxes_without_hash_prefix(qtbot):
    window, _register = make_krita_window(qtbot, prefix="Speed: ")
    assert find_frame_register([window]) is None


def test_ignores_register_outside_timeline_docker(qtbot):
    window, _register = make_krita_window(qtbot, docker_cls=QDockWidget)
    assert find_frame_register([window]) is None


def test_ignores_plain_qspinbox_with_hash_prefix(qtbot):
    window = QMainWindow()
    qtbot.addWidget(window)
    docker = KisAnimTimelineDocker("Animation Timeline", window)
    spin = QSpinBox(docker)
    spin.setPrefix("#  ")
    assert find_frame_register([window]) is None


# -------------------------------------------------------------------- reader
def test_reader_reports_frame_and_playing_state(qtbot):
    _window, register = make_krita_window(qtbot, frame=12)
    reader = FrameRegisterReader(finder=lambda: register)
    assert reader.frame() == 12
    assert reader.is_playing() is False
    register.setEnabled(False)  # Krita disables it while playing
    assert reader.is_playing() is True


def test_reader_returns_none_when_not_found(qtbot):
    reader = FrameRegisterReader(finder=lambda: None)
    assert reader.frame() is None
    assert reader.is_playing() is None


def test_reader_caches_and_rate_limits_failed_lookups(qtbot):
    finder = MagicMock(return_value=None)
    reader = FrameRegisterReader(finder=finder)
    for _ in range(frame_register.RETRY_EVERY_N_POLLS + 1):
        reader.frame()
    assert finder.call_count == 1
    reader.frame()
    assert finder.call_count == 2


def test_reader_invalidate_forces_new_lookup(qtbot):
    finder = MagicMock(return_value=None)
    reader = FrameRegisterReader(finder=finder)
    reader.frame()
    reader.invalidate()
    reader.frame()
    assert finder.call_count == 2


class _DeletedWidget:
    """Behaves like a PyQt wrapper whose C++ object is gone."""

    def value(self):
        raise RuntimeError("wrapped C/C++ object has been deleted")

    isEnabled = value


def test_reader_refinds_register_after_it_is_deleted(qtbot):
    _window, replacement = make_krita_window(qtbot, frame=7)
    registers = [_DeletedWidget(), replacement]
    reader = FrameRegisterReader(finder=lambda: registers.pop(0))
    assert reader.frame() is None  # this poll falls back to currentTime()
    assert reader.frame() == 7     # next poll finds the new one


# ------------------------------------------------------------- PlaybackSync
def _playback_with_register(qtbot, register):
    docker, playback = make_playback(qtbot)
    playback.frame_register = FrameRegisterReader(finder=lambda: register)
    return docker, playback


def test_poll_follows_frame_register_during_playback(qtbot):
    _window, register = make_krita_window(qtbot)
    docker, playback = _playback_with_register(qtbot, register)
    doc = FakeAnnotatedDocument()
    playback.active_document = lambda: doc
    register.setEnabled(False)  # playing; doc.currentTime() stays at 0
    for frame in (5, 6, 7):
        register.setValue(frame)
        playback.poll()
        assert docker.timeline.current_frame == frame


def test_poll_uses_current_time_when_not_playing(qtbot):
    _window, register = make_krita_window(qtbot, frame=50)
    docker, playback = _playback_with_register(qtbot, register)
    doc = FakeAnnotatedDocument()
    doc.setCurrentTime(10)
    playback.active_document = lambda: doc
    playback.poll()
    assert docker.timeline.current_frame == 10


def test_poll_falls_back_to_current_time_without_register(qtbot):
    docker, playback = _playback_with_register(qtbot, None)
    doc = FakeAnnotatedDocument()
    doc.setCurrentTime(42)
    playback.active_document = lambda: doc
    playback.poll()
    assert docker.timeline.current_frame == 42


# ------------------------------------------------------- seeking (scrubbing)
def test_seek_sets_register_value(qtbot):
    _window, register = make_krita_window(qtbot, frame=0)
    seen = []
    register.valueChanged.connect(seen.append)  # Krita: -> playbackEngine.seek
    reader = FrameRegisterReader(finder=lambda: register)
    assert reader.seek(25) is True
    assert register.value() == 25
    assert seen == [25]


def test_seek_refused_while_playing(qtbot):
    _window, register = make_krita_window(qtbot, frame=0)
    register.setEnabled(False)
    reader = FrameRegisterReader(finder=lambda: register)
    assert reader.seek(25) is False
    assert register.value() == 0


def test_seek_without_register_returns_false(qtbot):
    reader = FrameRegisterReader(finder=lambda: None)
    assert reader.seek(25) is False


def test_scrub_seeks_through_register_not_set_current_time(qtbot):
    _window, register = make_krita_window(qtbot, frame=0)
    _docker, playback = _playback_with_register(qtbot, register)
    doc = FakeAnnotatedDocument()
    doc.setCurrentTime = MagicMock()
    playback.active_document = lambda: doc
    playback.on_timeline_scrubbed(30)
    assert register.value() == 30
    doc.setCurrentTime.assert_not_called()


def test_scrub_falls_back_to_set_current_time_without_register(qtbot):
    _docker, playback = _playback_with_register(qtbot, None)
    doc = FakeAnnotatedDocument()
    playback.active_document = lambda: doc
    playback.on_timeline_scrubbed(30)
    assert doc.currentTime() == 30
