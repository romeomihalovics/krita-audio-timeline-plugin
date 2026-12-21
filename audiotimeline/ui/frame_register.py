"""Reads the live playback frame from Krita's own Animation Timeline docker.

`Document.currentTime()` stays frozen at the frame playback started from for
as long as Krita is playing -- libkis only sees the new frame once playback
stops. Krita's Animation Timeline docker, however, updates its "Frame
register" spin box (the `#  12` field in its title bar) on every frame
during playback, straight from the canvas's animation state. That widget is
an ordinary QSpinBox subclass reachable through the Qt object tree, so
reading its value gives us the frame actually being shown.

This is a best-effort workaround that depends on Krita internals (class
names, the register's "#" prefix) rather than a public API. Every lookup is
guarded, and when the register can't be found (older/newer Krita layout,
timeline docker never created, ...) callers fall back to
`Document.currentTime()`, i.e. the previous behavior.

The register is also disabled by Krita while playback is running (see
KisAnimTimelineDocker's sigPlaybackStateChanged handler), which `is_playing`
exposes.

It works in the other direction too: Krita connects the register's
valueChanged(int) to KisPlaybackEngine::seek(int), whose default flags are
SEEK_FINALIZE | SEEK_PUSH_AUDIO -- the same seek Krita does when you click
or wheel-scroll on its own timeline's frames, which is what makes it play
the audio for that frame. `Document.setCurrentTime()` doesn't push audio,
so `seek` (setting the register's value) is how scrubbing this docker gets
audible scrubbing.
"""

from .. import qtcompat

QApplication = qtcompat.QtWidgets.QApplication
QDockWidget = qtcompat.QtWidgets.QDockWidget
QSpinBox = qtcompat.QtWidgets.QSpinBox

TIMELINE_DOCKER_CLASS = "KisAnimTimelineDocker"
REGISTER_CLASS = "KisIntParseSpinBox"
# How many failed lookups to skip between retries -- findChildren over the
# whole main window is not free, and poll() runs every ~40ms.
RETRY_EVERY_N_POLLS = 25


def _class_name(obj):
    try:
        return obj.metaObject().className()
    except RuntimeError:  # underlying C++ object already deleted
        return ""


def _is_frame_register(spin):
    if _class_name(spin) != REGISTER_CLASS:
        return False
    try:
        return spin.prefix().strip() == "#"
    except RuntimeError:
        return False


def _search_roots():
    """The active Krita main window first (the one whose timeline docker
    follows the active document), then every top-level widget as a
    fallback for floating dockers / unusual setups."""
    roots = []
    try:
        from krita import Krita
        window = Krita.instance().activeWindow()
        if window is not None:
            roots.append(window.qwindow())
    except Exception:
        pass
    app = QApplication.instance()
    if app is not None:
        roots.extend(app.topLevelWidgets())
    return [root for root in roots if root is not None]


def find_frame_register(roots=None):
    """Returns Krita's Animation Timeline frame-register spin box, or None."""
    for root in (_search_roots() if roots is None else roots):
        try:
            if _class_name(root) == TIMELINE_DOCKER_CLASS:
                dockers = [root]
            else:
                dockers = [d for d in root.findChildren(QDockWidget)
                           if _class_name(d) == TIMELINE_DOCKER_CLASS]
            for docker in dockers:
                for spin in docker.findChildren(QSpinBox):
                    if _is_frame_register(spin):
                        return spin
        except RuntimeError:
            continue
    return None


class FrameRegisterReader:
    """Caches the frame-register widget between polls and re-finds it when
    it disappears (window closed, docker recreated, ...)."""

    def __init__(self, finder=find_frame_register):
        self._finder = finder
        self._register = None
        self._polls_until_retry = 0

    def invalidate(self):
        """Forget the cached widget and look it up again on the next read
        (e.g. after the active window/view changed)."""
        self._register = None
        self._polls_until_retry = 0

    def _get(self):
        if self._register is not None:
            try:
                self._register.value()
                return self._register
            except RuntimeError:  # deleted on the C++ side
                self._register = None
        if self._polls_until_retry > 0:
            self._polls_until_retry -= 1
            return None
        self._register = self._finder()
        if self._register is None:
            self._polls_until_retry = RETRY_EVERY_N_POLLS
        return self._register

    def frame(self):
        """The frame Krita is currently showing, or None if unknown."""
        register = self._get()
        if register is None:
            return None
        try:
            return register.value()
        except RuntimeError:
            self._register = None
            return None

    def is_playing(self):
        """True while Krita is playing (Krita disables the register then),
        None if the register can't be found."""
        register = self._get()
        if register is None:
            return None
        try:
            return not register.isEnabled()
        except RuntimeError:
            self._register = None
            return None

    def seek(self, frame):
        """Seek Krita to `frame` through the frame register, so Krita plays
        that frame's audio. Returns False (caller should fall back to
        Document.setCurrentTime) if the register isn't available or is
        disabled (playing)."""
        register = self._get()
        if register is None:
            return False
        try:
            if not register.isEnabled():
                return False
            if register.value() != frame:
                register.setValue(frame)
            return register.value() == frame
        except RuntimeError:
            self._register = None
            return False
