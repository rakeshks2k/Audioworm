"""Audioworm application entry point with security and single-instance guards."""

from __future__ import annotations

import logging
import multiprocessing
import sys

from app.core.security import install_no_network_guard


def _install_exception_hook(logger: logging.Logger) -> None:
    from PySide6.QtWidgets import QMessageBox

    from app.ui import strings

    def _handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.exception("Unhandled UI exception", exc_info=(exc_type, exc_value, exc_tb))
        QMessageBox.critical(None, strings.APP_NAME, strings.ERR_UNEXPECTED)

    sys.excepthook = _handle_exception


def main() -> int:
    multiprocessing.freeze_support()
    # Install no-network guard before loading Qt or application modules
    install_no_network_guard()

    from PySide6.QtCore import QSharedMemory
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.core.storage import BookStorage
    from app.ui import strings
    from app.ui.main_window import MainWindow
    from app.ui.theme import (
        install_app_style,
        install_focus_visible_filter,
        install_wheel_guard,
        load_app_icon,
    )

    app = QApplication(sys.argv)
    app.setApplicationName(strings.APP_NAME)
    app.setWindowIcon(load_app_icon())
    install_app_style(app)
    install_wheel_guard(app)
    install_focus_visible_filter(app)

    lock = QSharedMemory("AudiowormSingleInstanceLock")
    if not lock.create(1):
        QMessageBox.information(None, strings.APP_NAME, strings.ERR_ALREADY_RUNNING)
        return 0

    storage = BookStorage()
    _install_exception_hook(storage.logger)

    window = MainWindow(storage)
    window.show()
    try:
        return app.exec()
    finally:
        lock.detach()


if __name__ == "__main__":
    raise SystemExit(main())
