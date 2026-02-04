from __future__ import annotations

import traceback
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.pipeline import dub_local_video, dub_youtube_video


class DubWorker(QObject):
    log = Signal(str)
    error = Signal(str)
    done = Signal(str)

    def __init__(
        self,
        url: str,
        local_video: Path | None,
        cookies_file: Path | None,
        out_dir: Path,
        max_minutes: int,
        use_chrome_cookies: bool,
    ) -> None:
        super().__init__()
        self.url = url
        self.local_video = local_video
        self.cookies_file = cookies_file
        self.out_dir = out_dir
        self.max_minutes = max_minutes
        self.use_chrome_cookies = use_chrome_cookies

    def run(self) -> None:
        try:
            if self.local_video is not None:
                output = dub_local_video(
                    video_path=self.local_video,
                    out_dir=self.out_dir,
                    hf_token=None,
                    max_minutes=self.max_minutes,
                    log=self.log.emit,
                )
            else:
                output = dub_youtube_video(
                    url=self.url,
                    out_dir=self.out_dir,
                    hf_token=None,
                    max_minutes=self.max_minutes,
                    use_chrome_cookies=self.use_chrome_cookies,
                    cookies_file=self.cookies_file,
                    log=self.log.emit,
                )
            self.done.emit(str(output))
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            msg_l = msg.lower()

            if "http error 403" in msg_l or "403: forbidden" in msg_l or "403 forbidden" in msg_l:
                self.error.emit(
                    "YouTube download failed (HTTP 403).\n\n"
                    "This usually means the video requires logged-in cookies (age-restricted, region-locked, or anti-bot).\n"
                    "Fix: export a cookies.txt from a browser where you are signed in to YouTube, then select it in the app (Cookies file).\n\n"
                    f"Details: {msg}"
                )
                return

            detail = "".join(traceback.format_exception(exc))
            self.error.emit(detail)
