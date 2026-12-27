"""Shared pytest fixtures for isolating Qt top-level widgets between tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _cleanup_qt_top_level_widgets():
    """Delete Qt top-level widgets created during a test so QSS updates stay fast."""
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    before = set(app.topLevelWidgets()) if isinstance(app, QApplication) else set()
    yield
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    for widget in list(app.topLevelWidgets()):
        if widget in before:
            continue
        try:
            widget.close()
            widget.deleteLater()
        except RuntimeError:
            pass
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
