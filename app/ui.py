import os
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.worker import DubWorker


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("DubTube")
        self.resize(1100, 750)

        self._thread: QThread | None = None
        self._worker: DubWorker | None = None

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste a YouTube video URL…")

        self.local_video = QLineEdit()
        self.local_video.setPlaceholderText("Or pick a local video file (mp4/mkv/webm)…")
        self.video_browse = QPushButton("Choose video…")
        self.video_browse.clicked.connect(self._choose_video)

        self.max_minutes = QSpinBox()
        self.max_minutes.setRange(0, 240)
        self.max_minutes.setValue(0)

        self.use_chrome_cookies = QCheckBox("Use browser cookies (Chrome/Edge/Firefox; helps with YouTube 403)")
        self.use_chrome_cookies.setChecked(True)

        self.cookies_file = QLineEdit()
        self.cookies_file.setPlaceholderText("Optional: cookies.txt path (strongest fix for YouTube 403)")
        self.cookies_browse = QPushButton("Choose cookies.txt…")
        self.cookies_browse.clicked.connect(self._choose_cookies)

        self.out_dir = QLineEdit(str(Path.cwd() / "work"))
        self.out_browse = QPushButton("Browse…")
        self.out_browse.clicked.connect(self._choose_out_dir)

        self.start_btn = QPushButton("Dub & Play")
        self.start_btn.clicked.connect(self._start)

        self.log = QTextEdit()
        self.log.setReadOnly(True)

        self.video_widget = QVideoWidget()
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(1.0)
        self.player.setAudioOutput(self.audio_output)
        self.player.setVideoOutput(self.video_widget)

        self.player.errorOccurred.connect(self._on_player_error)
        self.player.mediaStatusChanged.connect(self._on_player_status)
        self.player.playbackStateChanged.connect(self._on_playback_state)

        self.preview_play_btn = QPushButton("Play")
        self.preview_play_btn.clicked.connect(self._toggle_play_pause)

        self.preview_back_btn = QPushButton("<< 5s")
        self.preview_back_btn.clicked.connect(lambda: self._seek_relative(-5000))

        self.preview_fwd_btn = QPushButton("5s >>")
        self.preview_fwd_btn.clicked.connect(lambda: self._seek_relative(5000))

        self.preview_open_btn = QPushButton("Open externally")
        self.preview_open_btn.clicked.connect(self._open_externally)

        self.preview_slider = QSlider(Qt.Orientation.Horizontal)
        self.preview_slider.setRange(0, 0)
        self.preview_slider.sliderPressed.connect(self._on_slider_pressed)
        self.preview_slider.sliderReleased.connect(self._on_slider_released)
        self.preview_slider.sliderMoved.connect(self._on_slider_moved)

        self.preview_time = QLabel("00:00 / 00:00")
        self._is_slider_dragging = False
        self._last_output_video: Path | None = None

        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)

        controls = QGroupBox("Input")
        grid = QGridLayout(controls)
        grid.addWidget(QLabel("YouTube URL"), 0, 0)
        grid.addWidget(self.url_input, 0, 1, 1, 3)

        grid.addWidget(QLabel("Local video"), 1, 0)
        grid.addWidget(self.local_video, 1, 1, 1, 2)
        grid.addWidget(self.video_browse, 1, 3)

        grid.addWidget(QLabel("Max minutes (0 = full video)"), 2, 0)
        grid.addWidget(self.max_minutes, 2, 1)

        grid.addWidget(self.use_chrome_cookies, 2, 2, 1, 2)

        grid.addWidget(QLabel("Cookies file"), 3, 0)
        grid.addWidget(self.cookies_file, 3, 1, 1, 2)
        grid.addWidget(self.cookies_browse, 3, 3)

        grid.addWidget(QLabel("Output folder"), 4, 0)
        grid.addWidget(self.out_dir, 4, 1, 1, 2)
        grid.addWidget(self.out_browse, 4, 3)

        grid.addWidget(self.start_btn, 5, 0, 1, 4)

        left = QVBoxLayout()
        left.addWidget(controls)
        left.addWidget(QLabel("Logs"))
        left.addWidget(self.log, 1)

        right = QVBoxLayout()
        right.addWidget(QLabel("Preview"))
        right.addWidget(self.video_widget, 1)

        preview_controls = QHBoxLayout()
        preview_controls.addWidget(self.preview_back_btn)
        preview_controls.addWidget(self.preview_play_btn)
        preview_controls.addWidget(self.preview_fwd_btn)
        preview_controls.addWidget(self.preview_open_btn)
        right.addLayout(preview_controls)

        preview_seek = QHBoxLayout()
        preview_seek.addWidget(self.preview_slider, 1)
        preview_seek.addWidget(self.preview_time)
        right.addLayout(preview_seek)

        root = QHBoxLayout()
        root.addLayout(left, 1)
        root.addLayout(right, 1)

        container = QWidget()
        container.setLayout(root)
        self.setCentralWidget(container)

    def _choose_out_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select output folder", self.out_dir.text())
        if path:
            self.out_dir.setText(path)

    def _choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select a video",
            str(Path.home()),
            "Video files (*.mp4 *.mkv *.webm *.mov *.m4v *.avi);;All files (*.*)",
        )
        if path:
            self.local_video.setText(path)

    def _choose_cookies(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select cookies.txt",
            str(Path.home()),
            "Cookies (*.txt);;All files (*.*)",
        )
        if path:
            self.cookies_file.setText(path)

    def _append_log(self, text: str) -> None:
        self.log.append(text)

    def _set_busy(self, busy: bool) -> None:
        self.start_btn.setEnabled(not busy)
        self.start_btn.setText("Working…" if busy else "Dub & Play")

    def _start(self) -> None:
        url = self.url_input.text().strip()
        local_path = self.local_video.text().strip()
        cookies_path = self.cookies_file.text().strip()

        if not url and not local_path:
            QMessageBox.warning(self, "Missing input", "Paste a YouTube URL or choose a local video file.")
            return

        out_dir = Path(self.out_dir.text().strip() or "work")
        out_dir.mkdir(parents=True, exist_ok=True)

        max_minutes = int(self.max_minutes.value())
        use_cookies = bool(self.use_chrome_cookies.isChecked())

        self.log.clear()
        self._set_busy(True)

        self._thread = QThread(self)
        self._worker = DubWorker(
            url=url,
            local_video=Path(local_path) if (local_path and not url) else None,
            cookies_file=Path(cookies_path) if cookies_path else None,
            out_dir=out_dir,
            max_minutes=max_minutes,
            use_chrome_cookies=use_cookies,
        )
        self._worker.moveToThread(self._thread)

        self._thread.started.connect(self._worker.run)
        self._worker.log.connect(self._append_log)
        self._worker.error.connect(self._on_error)
        self._worker.error.connect(self._thread.quit)
        self._worker.done.connect(self._on_done)
        self._worker.done.connect(self._thread.quit)
        self._worker.done.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.finished.connect(self._thread.deleteLater)

        self._thread.start()

    def _on_error(self, message: str) -> None:
        self._append_log(f"ERROR: {message}")
        QMessageBox.critical(self, "Error", message)
        self._set_busy(False)

    def _on_done(self, output_video_path: str) -> None:
        self._append_log(f"Done: {output_video_path}")
        self._set_busy(False)

        # Play the rendered file
        self._last_output_video = Path(output_video_path)
        self.player.setSource(QUrl.fromLocalFile(str(self._last_output_video)))
        self.player.setPosition(0)
        self.player.play()

    def _toggle_play_pause(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _seek_relative(self, delta_ms: int) -> None:
        dur = int(self.player.duration() or 0)
        if dur <= 0:
            return
        new_pos = int(self.player.position() or 0) + int(delta_ms)
        new_pos = max(0, min(dur, new_pos))
        self.player.setPosition(new_pos)

    def _open_externally(self) -> None:
        if not self._last_output_video:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_output_video)))

    def _on_slider_pressed(self) -> None:
        self._is_slider_dragging = True

    def _on_slider_released(self) -> None:
        self._is_slider_dragging = False
        self.player.setPosition(int(self.preview_slider.value()))

    def _on_slider_moved(self, value: int) -> None:
        # Update label while scrubbing
        self._update_time_label(pos=value, dur=int(self.player.duration() or 0))

    def _on_position_changed(self, pos: int) -> None:
        if not self._is_slider_dragging:
            self.preview_slider.setValue(int(pos))
        self._update_time_label(pos=int(pos), dur=int(self.player.duration() or 0))

    def _on_duration_changed(self, dur: int) -> None:
        self.preview_slider.setRange(0, max(0, int(dur)))
        self._update_time_label(pos=int(self.player.position() or 0), dur=int(dur))

    def _on_playback_state(self, state: QMediaPlayer.PlaybackState) -> None:
        self.preview_play_btn.setText("Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play")

    def _on_player_status(self, status: QMediaPlayer.MediaStatus) -> None:
        # Helpful for debugging black-preview issues
        self._append_log(f"Preview status: {status.name}")

    def _on_player_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._append_log(f"Preview error: {error.name} - {error_string}")

    def _update_time_label(self, *, pos: int, dur: int) -> None:
        def fmt(ms: int) -> str:
            ms = max(0, int(ms))
            s = ms // 1000
            m = s // 60
            s = s % 60
            h = m // 60
            m = m % 60
            if h:
                return f"{h:02d}:{m:02d}:{s:02d}"
            return f"{m:02d}:{s:02d}"

        self.preview_time.setText(f"{fmt(pos)} / {fmt(dur)}")

    def _on_thread_finished(self) -> None:
        # The underlying C++ QThread can be deleted after finished+deleteLater.
        # Clear Python references to avoid calling methods on a deleted object.
        self._thread = None
        self._worker = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        # Ensure we don't exit while a worker QThread is still running.
        try:
            thread = self._thread
            if thread and thread.isRunning():
                self._append_log("Stopping background work…")
                thread.quit()
                thread.wait(3000)
        except RuntimeError:
            # Thread object was already deleted by Qt.
            pass
        super().closeEvent(event)
