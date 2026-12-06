"""The pcb pages of the precis web app.

``register`` is the ``precis.web`` entry point: the precis web app calls it
once with the FastAPI app, after its own routers. It adds

- the routes under ``/pcb`` (:mod:`precis_pcb.web.routes`);
- the templates in ``templates/`` (``pcb/*.html.j2`` and the quest page's
  ``refs/_quest_board.html.j2``), searched after the core's own;
- the Jinja filter ``pcb_handle`` (an argue handle in its user-facing
  spelling);
- the page scripts in ``static/``, served at ``/ext/pcb/``.

The pages still use what the core's web app provides: its base layout and
macros, the shared chat panel ``_design_chat.html.j2``, ``/static/viewport.js``
and ``/static/pane-split.js``, and the helpers in ``precis_web.deps``.

Nothing is imported at package import: ``precis_pcb.web.quest_board`` is also
read by the worker through the handler's ``quest_board_panel`` hook, in a
process with no FastAPI.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

_HERE = Path(__file__).resolve().parent

#: The directory of Jinja templates this package adds to the web app.
TEMPLATES_DIR = _HERE / "templates"

#: The directory of page scripts, served at :data:`STATIC_URL`.
STATIC_DIR = _HERE / "static"

#: The name under ``/ext`` the page scripts are served at.
STATIC_NAME = "pcb"
STATIC_URL = f"/ext/{STATIC_NAME}"


def register(app: FastAPI, host=None) -> None:
    """Add the pcb routes, templates, filter and scripts to ``app``."""
    # The store operations the routes call.
    import precis_pcb.plugin  # noqa: F401
    from precis_pcb.argue import display_handle
    from precis_pcb.web import routes
    from precis_web.plugins import (
        add_static_dir,
        add_template_dir,
        add_template_filter,
    )

    add_template_dir(TEMPLATES_DIR)
    add_template_filter("pcb_handle", display_handle)
    add_static_dir(app, STATIC_NAME, STATIC_DIR)
    app.include_router(routes.make_router(host=host))


__all__ = ["STATIC_DIR", "STATIC_NAME", "STATIC_URL", "TEMPLATES_DIR", "register"]
