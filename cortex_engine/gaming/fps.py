"""Fuentes de FPS para el HUD flotante de Cortex.

Linux aprovecha los lectores de MangoHud que ya trae Linux Optimizer (socket
``/tmp/mangoapp`` y registros CSV). Windows no expone FPS nativamente, así que
se lee el CSV de PresentMon/RTSS cuando está disponible. En ambos sistemas se
puede forzar un archivo CSV concreto desde los ajustes de Cortex.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from linux_optimizer.core import platform_info

log = logging.getLogger("LinuxOptimizer.cortex.fps")

POLL_SECS = 0.5
STALE_SECS = 10.0
TAIL_BYTES = 96 * 1024
MAX_LINES = 400

# Nombres de columna aceptados (PresentMon, RTSS y MangoHud).
FPS_COLUMNS = ("fps", "fpsavg", "fps_avg")
FRAME_COLUMNS = ("msbetweenpresents", "frametime", "frametime_ms", "frametime ms")
APP_COLUMNS = ("application", "app", "process", "processname", "name")


def _columns(line: str) -> list[str]:
    return [cell.strip().lstrip("#").strip().lower()
            for cell in line.split(",")]


def column_indices(header: str) -> dict[str, int | None] | None:
    """Localiza las columnas útiles en la cabecera de un CSV de FPS."""
    cols = _columns(header)
    fps = next((cols.index(name) for name in FPS_COLUMNS if name in cols), None)
    frame = next((cols.index(name) for name in FRAME_COLUMNS if name in cols), None)
    app = next((cols.index(name) for name in APP_COLUMNS if name in cols), None)
    if fps is None and frame is None:
        return None
    return {"fps": fps, "frame": frame, "app": app}


def _number(cell: str) -> float | None:
    try:
        value = float(cell.strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def parse_fps_lines(lines: list[str] | str,
                    indices: dict[str, int | None]) -> dict | None:
    """Convierte las últimas filas de un CSV en métricas de FPS.

    Acepta tanto una columna ``fps`` directa como tiempos de frame en
    milisegundos (``MsBetweenPresents`` de PresentMon, ``frametime`` de
    MangoHud), promediando las últimas muestras para evitar saltos bruscos.
    """
    if isinstance(lines, str):
        lines = lines.splitlines()
    fps_values: list[float] = []
    frame_values: list[float] = []
    app = ""
    fps_idx = indices.get("fps")
    frame_idx = indices.get("frame")
    app_idx = indices.get("app")
    for line in lines:
        cells = line.split(",")
        if app_idx is not None and app_idx < len(cells):
            candidate = cells[app_idx].strip()
            if candidate:
                app = candidate
        if fps_idx is not None and fps_idx < len(cells):
            value = _number(cells[fps_idx])
            if value is not None:
                fps_values.append(value)
        if frame_idx is not None and frame_idx < len(cells):
            value = _number(cells[frame_idx])
            if value is not None:
                frame_values.append(value)
    if fps_values:
        fps = fps_values[-1]
    elif frame_values:
        recent = frame_values[-30:]
        fps = 1000.0 / (sum(recent) / len(recent))
    else:
        return None
    frametime = (frame_values[-1] if frame_values else 1000.0 / fps)
    return {"fps": round(fps, 1), "frametime_ms": round(frametime, 2),
            "app": app}


def parse_fps_csv(path: Path) -> dict | None:
    """Lee un CSV de FPS completo (útil para pruebas y archivos pequeños)."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for index, line in enumerate(lines[:20]):
        indices = column_indices(line)
        if indices is not None:
            return parse_fps_lines(lines[index + 1:], indices)
    return None


def resolve_fps_source(configured: str = "") -> Path | None:
    """Resuelve el CSV de FPS configurado o uno de los predeterminados."""
    def usable(path: Path) -> Path | None:
        try:
            if path.is_file() and path.suffix.lower() == ".csv":
                return path
            if path.is_dir():
                files = [item for item in path.glob("*.csv") if item.is_file()]
                if files:
                    return max(files, key=lambda item: item.stat().st_mtime)
        except OSError:
            pass
        return None

    if configured:
        expanded = Path(os.path.expandvars(os.path.expanduser(configured)))
        found = usable(expanded)
        if found is not None:
            return found

    candidates = [
        Path.home() / "Documents" / "PresentMon",
        Path.home() / "Documents" / "RTSS",
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "PresentMon")
    program_files = os.environ.get("ProgramFiles(x86)")
    if program_files:
        candidates.append(Path(program_files) / "MSI Afterburner" / "RTSS" / "Stats")
    for folder in candidates:
        found = usable(folder)
        if found is not None:
            return found
    return None


class CsvFpsReader(QThread):
    """Sigue un CSV de FPS (PresentMon/RTSS/MangoHud) sin bloquear la UI."""

    metrics_updated = Signal(dict)

    def __init__(self, path: Path | None = None, parent=None):
        super().__init__(parent)
        self._path = path
        self._stop_event = threading.Event()

    def set_path(self, path: Path | None) -> None:
        self._path = path

    def run(self) -> None:  # pragma: no cover - hilo
        self._stop_event.clear()
        fh = None
        current: str | None = None
        indices: dict[str, int | None] | None = None
        was_fresh = False
        while not self._stop_event.is_set():
            path = self._path
            if path is None or not path.exists():
                if fh is not None:
                    fh.close()
                    fh = None
                    current = None
                    indices = None
                if was_fresh:
                    self.metrics_updated.emit({"stale": True})
                    was_fresh = False
                self._stop_event.wait(POLL_SECS)
                continue
            if str(path) != current:
                if fh is not None:
                    fh.close()
                try:
                    fh = open(path, encoding="utf-8", errors="replace")
                except OSError:
                    fh = None
                    self._stop_event.wait(POLL_SECS)
                    continue
                current = str(path)
                indices = None
                for _ in range(20):
                    line = fh.readline()
                    if not line:
                        break
                    indices = column_indices(line)
                    if indices is not None:
                        break
                if indices is None:
                    log.warning("FPS: %s no tiene columnas de FPS", path.name)
                else:
                    try:
                        size = os.fstat(fh.fileno()).st_size
                        fh.seek(max(fh.tell(), size - TAIL_BYTES))
                    except OSError:
                        pass
            if fh is None or indices is None:
                self._stop_event.wait(POLL_SECS)
                continue
            batch: list[str] = []
            for _ in range(MAX_LINES):
                line = fh.readline()
                if not line:
                    break
                batch.append(line)
            last = parse_fps_lines(batch, indices)
            if last and not last.get("app"):
                last["app"] = path.stem
            try:
                fresh = (time.time() - path.stat().st_mtime) < STALE_SECS
            except OSError:
                fresh = False
            if last and fresh:
                self.metrics_updated.emit(last)
                was_fresh = True
            elif was_fresh:
                self.metrics_updated.emit({"stale": True})
                was_fresh = False
            self._stop_event.wait(POLL_SECS)
        if fh is not None:
            fh.close()

    def request_stop(self) -> None:
        self._stop_event.set()

    def stop(self) -> None:
        self.request_stop()
        self.wait(3000)


class FpsSource(QObject):
    """Unifica las fuentes de FPS y emite métricas con la misma señal."""

    metrics_updated = Signal(dict)

    def __init__(self, configured_path: str = "", parent=None):
        super().__init__(parent)
        self.configured_path = configured_path
        self._readers: list[QObject] = []
        self._last: dict = {}
        path = resolve_fps_source(configured_path)
        if path is not None:
            self._kind = f"CSV: {path.name}"
            reader = CsvFpsReader(path, self)
            reader.metrics_updated.connect(self._on_metrics)
            self._readers.append(reader)
        elif not platform_info.IS_WINDOWS:
            # Reutiliza los lectores de MangoHud de Linux Optimizer.
            from linux_optimizer.core.gamehud import MangoAppReader, MangoLogReader
            self._kind = "MangoHud"
            for reader_class in (MangoAppReader, MangoLogReader):
                reader = reader_class(self)
                reader.metrics_updated.connect(self._on_metrics)
                self._readers.append(reader)
        else:
            self._kind = "sin fuente"

    def describe(self) -> str:
        return self._kind

    def start(self) -> None:
        for reader in self._readers:
            if hasattr(reader, "start"):
                reader.start()

    def stop(self) -> None:
        for reader in self._readers:
            if hasattr(reader, "isRunning") and reader.isRunning():
                if hasattr(reader, "request_stop"):
                    reader.request_stop()
                if hasattr(reader, "wait"):
                    reader.wait(3000)

    def _on_metrics(self, payload: dict) -> None:
        if payload.get("stale"):
            self._last = {}
            self.metrics_updated.emit({"stale": True})
            return
        if not payload.get("fps"):
            return
        self._last = dict(payload)
        self.metrics_updated.emit(self._last)

    def last(self) -> dict:
        return dict(self._last)
