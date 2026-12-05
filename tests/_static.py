"""Where the page scripts and templates are, for tests that read them as files.

The pcb pages' own scripts and templates are in this repository
(``src/precis_pcb/web``). ``viewport.js`` and ``pane-split.js`` are the precis
web app's: they are read from the installed ``precis_web`` package.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: The pcb page scripts (served at ``/ext/pcb``).
PCB_STATIC = REPO / "src" / "precis_pcb" / "web" / "static"

#: The pcb templates (``pcb/*.html.j2``, ``refs/_quest_board.html.j2``).
PCB_TEMPLATES = REPO / "src" / "precis_pcb" / "web" / "templates"


def core_static() -> Path:
    """The ``static`` directory of the installed precis web app."""
    import precis_web

    return Path(precis_web.__file__).resolve().parent / "static"


def static_file(name: str) -> Path:
    """A page script by file name: ``pcb-*.js`` is this package's, any
    other name is the precis web app's."""
    return (PCB_STATIC if name.startswith("pcb-") else core_static()) / name


def node_env() -> dict[str, str]:
    """The environment for the node smoke scripts in ``scripts/``: they
    read the precis web app's scripts from ``PRECIS_WEB_STATIC``."""
    return {**os.environ, "PRECIS_WEB_STATIC": str(core_static())}
