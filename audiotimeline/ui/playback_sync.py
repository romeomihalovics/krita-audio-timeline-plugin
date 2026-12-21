"""PlaybackSync: keeps the timeline widget's current frame/fps/total_frames
in sync with whichever Krita document is active, both on document/view
switches (canvas_changed) and continuously during playback (poll, since
Krita doesn't emit a signal for animation-range edits or per-frame
playback). Owned by AudioTimelineDocker as `docker.playback`."""

from .frame_register import FrameRegisterReader


class PlaybackSync:
    def __init__(self, docker):
        self.docker = docker
        self._last_doc_frame = None
        self._last_total_frames = None
        self._last_fps = None
        # Document.currentTime() is frozen for the whole of a playback run;
        # Krita's own timeline docker's frame register isn't. See
        # frame_register.py.
        self.frame_register = FrameRegisterReader()

    def active_document(self):
        from krita import Krita
        return Krita.instance().activeDocument()

    def document_is_open(self, doc):
        """False once `doc` has been closed. A libkis Document wrapper
        outlives the KisDocument it points to, and several of its methods
        (setAudioTracks, audioTracks, ...) dereference that pointer without
        a null check -- calling them on a closed document segfaults Krita
        (issue #12). Document == compares the underlying KisDocument
        pointers, so membership in documents() is a safe liveness check.
        If the check itself fails, assume open (the pre-fix behavior)."""
        if doc is None:
            return False
        try:
            from krita import Krita
            return any(doc == open_doc for open_doc in Krita.instance().documents())
        except Exception:
            return True

    def canvas_changed(self, canvas):
        # Required DockWidget override. Called when the active document/
        # view changes.
        docker = self.docker
        self.frame_register.invalidate()
        doc = self.active_document()
        if doc is None:
            return
        self._last_fps = doc.framesPerSecond()
        self._last_total_frames = doc.fullClipRangeEndTime()
        docker.timeline.set_fps(self._last_fps)
        docker.timeline.set_total_frames(self._last_total_frames)
        self._show_clip_end(self._last_total_frames)
        doc_id = docker.state_store.doc_id(doc)
        if doc_id != docker.state_store._loaded_doc_id:
            docker.state_store.sync_active_doc_state()
            docker.state_store.load_state(doc)
            docker.state_store.note_loaded(doc_id)

    def poll(self):
        docker = self.docker
        doc = self.active_document()
        if doc is None:
            return

        self._show_playing_state(self.frame_register.is_playing())
        frame = self.current_frame(doc)
        frame_changed = frame != self._last_doc_frame
        if frame_changed:
            previous_frame = self._last_doc_frame
            self._last_doc_frame = frame
            docker.timeline.set_current_frame(frame, emit=False)
            moving_forward = previous_frame is None or frame >= previous_frame
            self.ensure_playhead_visible(moving_forward)

        # canvasChanged only fires on view/document switches, not when the
        # user edits the animation range on Krita's own timeline -- poll
        # for that too so it doesn't take a reopen to notice.
        total_frames = doc.fullClipRangeEndTime()
        if total_frames != self._last_total_frames:
            self._last_total_frames = total_frames
            docker.timeline.set_total_frames(total_frames)
            self._show_clip_end(total_frames)
            # The mixdown WAV is deliberately rendered out to only the end
            # frame's length (see render_mixdown's total_samples), not the
            # full clip content, to avoid mixing down audio that isn't part
            # of the animation at its current length -- Krita itself would
            # happily keep playing/scrubbing past the end frame if the
            # mixdown had more audio in it. So shortening/lengthening the
            # animation range changes what the correct mixdown even is, the
            # same as an actual clip edit. Nothing else observes this
            # change (it's not a timeline.contentChanged edit), so
            # re-render here explicitly rather than leaving the mixdown
            # stale until some unrelated clip edit happens to trigger one.
            # render_and_apply already cancels/coalesces overlapping
            # renders, so dragging the end frame handle (which fires this
            # every ~40ms poll tick while held) doesn't queue up redundant
            # work.
            docker.mixdown.render_and_apply(doc)

        fps = doc.framesPerSecond()
        if fps != self._last_fps:
            self._last_fps = fps
            docker.timeline.set_fps(fps)

    def current_frame(self, doc):
        """The frame Krita is showing. Outside playback that's
        doc.currentTime(); during playback currentTime() doesn't move, so
        read the live value off Krita's timeline frame register instead
        (when it can be found -- otherwise fall back to currentTime())."""
        if self.frame_register.is_playing():
            live = self.frame_register.frame()
            if live is not None:
                return live
        return doc.currentTime()

    def _show_playing_state(self, playing):
        from .docker_ui import show_playing_state
        if hasattr(self.docker, "_play_btn"):
            show_playing_state(self.docker, playing)

    def _show_clip_end(self, value):
        from .docker_ui import show_clip_end
        if hasattr(self.docker, "_clip_end_spin"):
            show_clip_end(self.docker, value)

    def ensure_playhead_visible(self, moving_forward):
        """Auto-scrolls the docker's QScrollArea horizontally so the
        playhead stays on screen during Krita playback -- otherwise it
        would just run off the edge of whatever's currently scrolled into
        view with nothing following it.

        Landing spot depends on playback direction so the user always sees
        the playhead sweep across the viewport rather than snapping to the
        same edge it just vanished past: moving forward, it reappears at
        the *left* edge (revealing upcoming waveform to the right); moving
        backward, it reappears at the *right* edge (revealing upcoming
        waveform to the left).
        """
        docker = self.docker
        scroll_area = getattr(docker, 'scroll_area', None)
        if scroll_area is None:
            return
        hbar = scroll_area.horizontalScrollBar()
        viewport_width = scroll_area.viewport().width()
        if viewport_width <= 0:
            return

        x = docker.timeline.frame_to_x(docker.timeline.current_frame)
        left = hbar.value()
        right = left + viewport_width
        if left <= x <= right:
            return
        new_left = x if moving_forward else x - viewport_width
        hbar.setValue(max(0, new_left))

    def on_timeline_scrubbed(self, frame):
        doc = self.active_document()
        if doc is not None:
            # Seeking through Krita's frame register plays the frame's
            # audio (see FrameRegisterReader.seek); setCurrentTime() only
            # moves the frame silently, so it's just the fallback.
            if not self.frame_register.seek(frame):
                doc.setCurrentTime(frame)
            self._last_doc_frame = frame
