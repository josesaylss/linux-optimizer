"""Proceso del HUD flotante de FPS de Cortex.

Se lanza desde el Game Booster mientras el juego está priorizado. En el
ejecutable de Windows se invoca como ``LinuxOptimizer.exe --fps-hud``; desde
el código fuente, como ``python -m cortex_engine.fps_hud_app``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from cortex_engine.config import CortexConfig
from cortex_engine.gaming.fps import FpsSource
from cortex_engine.gaming.hud import FpsHudWindow


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    app = QApplication.instance() or QApplication(argv)

    configured = os.environ.get("CORTEX_FPS_SOURCE", "")
    config_path = os.environ.get("CORTEX_CONFIG_PATH", "")
    config = CortexConfig(Path(config_path) if config_path else None)
    if not configured:
        configured = str(config.get("fps_source_path", "") or "")

    source = FpsSource(configured)
    hud = FpsHudWindow(source)
    source.start()
    hud.show()
    app.aboutToQuit.connect(source.stop)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
