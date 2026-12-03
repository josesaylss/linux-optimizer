"""HUD flotante de FPS de Cortex Gaming Engine.

Se ejecuta en un proceso aparte para poder ir siempre por encima del juego y,
en Linux/XWayland, recordar su posición real. Se muestra mientras el Game
Booster esté activo (o cuando el usuario lo abra manualmente).
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cortex_engine.config import state_dir
from linux_optimizer.core import platform_info

log = logging.getLogger("LinuxOptimizer.cortex.hud")

HUD_QSS = """
QWidget#cortexHudPanel {
    background: rgba(7, 17, 12, 205);
    border: 1px solid rgba(93, 226, 145, 150);
    border-radius: 10px;
}
QLabel#cortexHudGame { color: #7ce8a6; font-size: 10px; font-weight: 700; }
QLabel#cortexHudFps { color: #ffffff; font-size: 30px; font-weight: 800; }
QLabel#cortexHudUnit { color: #7ce8a6; font-size: 12px; font-weight: 700; }
QLabel#cortexHudFrame { color: #b6c9bd; font-size: 11px; }
QLabel#cortexHudStatus { color: #8fa99a; font-size: 9px; }
QPushButton#cortexHudButton {
    background: transparent; border: none; color: #86b99c;
    font-size: 12px; padding: 0px;
}
QPushButton#cortexHudButton:checked { color: #6ff09b; }
QPushButton#cortexHudClose {
    background: transparent; border: none; color: #9fb0a6; font-size: 11px;
}
QPushButton#cortexHudClose:hover { color: #ffffff; }
"""


def hud_state_path() -> Path:
    return state_dir() / "fps-hud.json"


def load_hud_state() -> dict:
    try:
        data = json.loads(hud_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_hud_state(data: dict) -> None:
    try:
        path = hud_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


class FpsHudWindow(QWidget):
    """Overlay compacto y arrastrable con FPS, frametime y fuente."""

    closed = Signal()

    def __init__(self, source, title: str = "Cortex FPS"):
        super().__init__()
        self.setWindowTitle(title)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setObjectName("cortexHud")
        self.setStyleSheet(HUD_QSS)

        self._state = load_hud_state()
        self._locked = bool(self._state.get("locked"))
        self._drag_offset = None
        self._positionable = not QApplication.instance(
            ).platformName().startswith("wayland")
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._persist)

        self._panel = QWidget(self)
        self._panel.setObjectName("cortexHudPanel")
        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self._outer_layout.addWidget(self._panel)
        layout = QVBoxLayout(self._panel)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self._game = QLabel("CORTEX")
        self._game.setObjectName("cortexHudGame")
        top.addWidget(self._game, 1)
        self._pin = QPushButton("📌")
        self._pin.setObjectName("cortexHudButton")
        self._pin.setCheckable(True)
        self._pin.setChecked(self._locked)
        self._pin.setToolTip("Fijar el HUD en esta posición")
        self._pin.toggled.connect(self._set_locked)
        top.addWidget(self._pin)
        close_btn = QPushButton("✕")
        close_btn.setObjectName("cortexHudClose")
        close_btn.setToolTip("Cerrar HUD")
        close_btn.clicked.connect(self._close)
        top.addWidget(close_btn)
        layout.addLayout(top)

        fps_row = QHBoxLayout()
        fps_row.setContentsMargins(0, 0, 0, 0)
        self._fps = QLabel("—")
        self._fps.setObjectName("cortexHudFps")
        fps_row.addWidget(self._fps)
        unit = QLabel("FPS")
        unit.setObjectName("cortexHudUnit")
        fps_row.addWidget(unit, 0, Qt.AlignmentFlag.AlignBottom)
        self._frame = QLabel("")
        self._frame.setObjectName("cortexHudFrame")
        fps_row.addWidget(self._frame, 0, Qt.AlignmentFlag.AlignBottom)
        fps_row.addStretch(1)
        layout.addLayout(fps_row)

        self._status = QLabel("Esperando FPS…")
        self._status.setObjectName("cortexHudStatus")
        layout.addWidget(self._status)

        source.metrics_updated.connect(self._on_metrics)
        if hasattr(source, "describe"):
            self._status.setText(f"Fuente: {source.describe()}")

    # ------------------------------------------------------------------
    # Métricas
    # ------------------------------------------------------------------

    def _on_metrics(self, payload: dict) -> None:
        if payload.get("stale"):
            self._fps.setText("—")
            self._frame.setText("")
            self._game.setText("CORTEX")
            return
        fps = payload.get("fps")
        if not fps:
            return
        self._fps.setText(f"{fps:.0f}")
        frametime = payload.get("frametime_ms")
        self._frame.setText(f"{frametime:.1f} ms" if frametime else "")
        app = payload.get("app")
        if app:
            self._game.setText(str(app).replace("_", " ")[:28].upper())

    # ------------------------------------------------------------------
    # Interacción
    # ------------------------------------------------------------------

    def _set_locked(self, locked: bool) -> None:
        self._locked = bool(locked)
        self._pin.setToolTip(
            "Posición fijada; pulsa para permitir arrastrar"
            if self._locked else "Fijar el HUD en esta posición")
        self._persist()

    def _close(self) -> None:
        self.closed.emit()
        self.close()

    def mousePressEvent(self, event):  # noqa: N802 (Qt)
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 (Qt)
        if (self._drag_offset is not None
                and event.buttons() & Qt.MouseButton.LeftButton
                and self._positionable):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._save_timer.start()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 (Qt)
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def showEvent(self, event):  # noqa: N802 (Qt)
        super().showEvent(event)
        x, y = self._state.get("x"), self._state.get("y")
        if self._positionable and x is not None and y is not None:
            self.move(int(x), int(y))

    def closeEvent(self, event):  # noqa: N802 (Qt)
        self._persist()
        super().closeEvent(event)

    def _persist(self) -> None:
        self._state.update({
            "x": self.x(), "y": self.y(), "locked": self._locked,
        })
        save_hud_state(self._state)


class CortexHudController(QObject):
    """Arranca y detiene el proceso del HUD flotante de Cortex."""

    started = Signal()
    hidden = Signal()

    def __init__(self, config, parent: QObject | None = None):
        super().__init__(parent)
        self.config = config
        self._stopping = False
        self._process = QProcess(self)
        self._process.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_error)
        self._process.started.connect(self.started)

    def command(self) -> tuple[str, list[str]]:
        if getattr(sys, "frozen", False):
            return sys.executable, ["--fps-hud"]
        return sys.executable, ["-m", "cortex_engine.fps_hud_app"]

    def _environment(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        env.insert("CORTEX_FPS_SOURCE", str(
            self.config.get("fps_source_path", "") or ""))
        env.insert("CORTEX_CONFIG_PATH", str(self.config.path))
        if not platform_info.IS_WINDOWS and env.value("DISPLAY"):
            # XWayland permite colocar y fijar la ventana con coordenadas reales.
            env.insert("QT_QPA_PLATFORM", "xcb")
        return env

    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    def show(self) -> None:
        if self.is_running():
            return
        self._stopping = False
        program, arguments = self.command()
        self._process.setProgram(program)
        self._process.setArguments(arguments)
        self._process.setEnvironment(self._environment())
        log.info("HUD Cortex: iniciando %s %s", program, " ".join(arguments))
        self._process.start()

    def hide(self) -> None:
        if not self.is_running():
            return
        self._stopping = True
        self._process.terminate()
        QTimer.singleShot(2500, self._kill_if_running)

    def toggle(self) -> None:
        self.hide() if self.is_running() else self.show()

    def shutdown(self) -> None:
        self.hide()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            if not self._process.waitForFinished(1500):
                self._process.kill()
                self._process.waitForFinished(500)

    def _kill_if_running(self) -> None:
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.kill()

    def _on_finished(self, code: int, status) -> None:
        log.info("HUD Cortex: terminado (%s, %s)", code, status)
        self._stopping = False
        self.hidden.emit()

    def _on_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            log.warning("HUD Cortex: no se pudo iniciar el proceso")
            self.hidden.emit()
