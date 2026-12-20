"""A separate, audio-only Qt player for approved focus music."""

from PyQt6.QtCore import QObject, QTimer, QUrl
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer


def ramp_volume(position_ms: int) -> float:
    return 0.25 + 0.25 * min(1, max(0, position_ms) / 20_000)


class FocusAudio(QObject):
    def __init__(self, parent, source, notify):
        super().__init__(parent)
        self.notify = notify
        self.started = False
        self.finished = False
        self.output = QAudioOutput(self)
        self.output.setMuted(False)
        self.output.setVolume(0.25)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.output)
        self.player.positionChanged.connect(self._volume)
        self.player.playbackStateChanged.connect(self._state)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._error)
        self.start_timeout = QTimer(self)
        self.start_timeout.setSingleShot(True)
        self.start_timeout.timeout.connect(self._error)
        self.source = QUrl(source)

    def play(self):
        self.start_timeout.start(18_000)
        self.player.setSource(self.source)
        self.player.play()

    def _volume(self, ms):
        self.output.setVolume(ramp_volume(ms))

    def _state(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState and not self.started and not self.finished:
            self.started = True
            self.start_timeout.stop()
            self.notify("playing")

    def _media_status(self, state):
        if state == QMediaPlayer.MediaStatus.EndOfMedia:
            QTimer.singleShot(0, lambda: self._finish("ended"))

    def _error(self, *_args):
        QTimer.singleShot(0, lambda: self._finish("error"))

    def _finish(self, state):
        if not self.finished:
            self.finished = True
            self.start_timeout.stop()
            self.player.stop()
            self.player.setSource(QUrl())
            self.notify(state)

    def stop(self):
        self._finish("ended")
