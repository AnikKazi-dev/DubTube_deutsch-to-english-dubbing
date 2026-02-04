import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.ui import MainWindow


def _ensure_workdirs() -> None:
    Path("work").mkdir(exist_ok=True)


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    _ensure_workdirs()

    app = QApplication(sys.argv)
    app.setApplicationName("DubTube")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
