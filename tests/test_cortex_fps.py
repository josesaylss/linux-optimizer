"""Pruebas del medidor de FPS y del HUD flotante de Cortex."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from cortex_engine.gaming import fps as fps_module  # noqa: E402
from cortex_engine.gaming import hud as hud_module  # noqa: E402
from cortex_engine.gaming.fps import (  # noqa: E402
    FpsSource,
    column_indices,
    parse_fps_csv,
    parse_fps_lines,
    resolve_fps_source,
)


# ----------------------------------------------------------------------------
# Fuentes de FPS
# ----------------------------------------------------------------------------

def test_parse_presentmon_csv():
    header = "Application,ProcessID,MsBetweenPresents,FPS"
    indices = column_indices(header)
    assert indices is not None
    result = parse_fps_lines([
        "game.exe,123,16.7,59.8",
        "game.exe,123,16.6,60.2",
    ], indices)
    assert result is not None
    assert result["app"] == "game.exe"
    assert result["frametime_ms"] == 16.6
    assert result["fps"] == pytest.approx(60.2)


def test_parse_frametime_only():
    indices = column_indices("Application,MsBetweenPresents")
    result = parse_fps_lines([
        "juego,20.0",
        "juego,10.0",
    ], indices)
    assert result is not None
    assert result["fps"] == pytest.approx(66.7, abs=0.2)
    assert result["frametime_ms"] == 10.0


def test_parse_mangohud_csv_file(tmp_path):
    path = tmp_path / "juego_2026-11-26_20-00-00.csv"
    path.write_text("# fps,frametime\n60,16.6\n58,17.2\n", encoding="utf-8")
    result = parse_fps_csv(path)
    assert result is not None
    assert result["fps"] == 58
    assert result["frametime_ms"] == 17.2


def test_resolve_fps_source_file_and_folder(tmp_path):
    folder = tmp_path / "PresentMon"
    folder.mkdir()
    first = folder / "old.csv"
    first.write_text("FPS\n30\n", encoding="utf-8")
    latest = folder / "new.csv"
    latest.write_text("FPS\n60\n", encoding="utf-8")
    os.utime(first, (1, 1))
    assert resolve_fps_source(str(latest)) == latest
    assert resolve_fps_source(str(folder)) == latest


def test_source_selection_by_platform(monkeypatch):
    monkeypatch.setattr(fps_module, "resolve_fps_source", lambda value: None)

    monkeypatch.setattr(fps_module.platform_info, "IS_WINDOWS", False)
    linux = FpsSource()
    assert linux.describe() == "MangoHud"
    assert len(linux._readers) == 2
    linux.stop()

    monkeypatch.setattr(fps_module.platform_info, "IS_WINDOWS", True)
    windows = FpsSource()
    assert windows.describe() == "sin fuente"
    assert windows._readers == []


# ----------------------------------------------------------------------------
# HUD flotante
# ----------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class FakeSource:
    """Emisor mínimo con la misma señal que FpsSource."""

    def __init__(self):
        from PySide6.QtCore import QObject, Signal

        class Emitter(QObject):
            metrics_updated = Signal(dict)

        self._emitter = Emitter()
        self.metrics_updated = self._emitter.metrics_updated

    def describe(self):
        return "MangoHud"

    def emit(self, payload):
        self._emitter.metrics_updated.emit(payload)


def test_hud_window_updates_metrics(app, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    monkeypatch.setattr(hud_module, "hud_state_path",
                        lambda: tmp_path / "fps-hud.json")
    source = FakeSource()
    hud = hud_module.FpsHudWindow(source)
    try:
        assert hud.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        assert hud._fps.text() == "—"
        source.emit({"fps": 61.4, "frametime_ms": 16.3, "app": "Cyberpunk_2077"})
        assert hud._fps.text() == "61"
        assert hud._frame.text() == "16.3 ms"
        assert hud._game.text() == "CYBERPUNK 2077"
        source.emit({"stale": True})
        assert hud._fps.text() == "—"

        hud._pin.setChecked(True)
        assert hud._locked is True
        hud._pin.setChecked(False)
        assert hud._locked is False
    finally:
        hud.close()


def test_hud_controller_command(monkeypatch):
    from cortex_engine.config import CortexConfig

    config = CortexConfig(path="/tmp/opencode/no-existe-cortex.json")
    controller = hud_module.CortexHudController(config)
    program, args = controller.command()
    assert program == sys.executable
    assert args == ["-m", "cortex_engine.fps_hud_app"]

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    program, args = controller.command()
    assert args == ["--fps-hud"]


def test_app_entry_handles_fps_hud_flag(monkeypatch):
    import cortex_engine.fps_hud_app as fps_app
    import linux_optimizer.app as app_module

    called = {}

    def fake_hud_main(argv):
        called["argv"] = argv
        return 7

    monkeypatch.setattr(fps_app, "main", fake_hud_main)
    monkeypatch.setattr(
        app_module, "MainWindow",
        lambda *args, **kwargs: pytest.fail("El HUD no debe abrir la ventana principal"))
    assert app_module.main(["--fps-hud"]) == 7
    assert called["argv"] == []
