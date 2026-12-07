"""What the pcb kind needs from where it runs, declared in one light place.

The shape is the one the mcp-dispatch store proposal gives for a
package's needs (its section 7): a small module the package names, whose
objects are the handles the actions use, so each fact has one source.
mcp-dispatch's mechanism for needs is specified and not built; until it
is, the three kinds of need are defined here, each reading what it
reads today (the document store from the host, a setting or a secret
from the environment). When the mechanism lands, these classes give way
to it and the names below stay.

The module imports the standard library only: declaring the needs must
not load numpy, shapely, scipy or the rest of this package
(`tests/test_pcb_needs.py` holds it to that).
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Documents:
    """The kind's document store, handed in by the host
    (`precis_pcb.host.Host.documents`)."""

    namespace: str


@dataclass(frozen=True)
class Setting:
    """A value the person who runs the server sets. ``variable`` is where
    it is read from today."""

    name: str
    variable: str
    help: str

    def value(self) -> str | None:
        text = os.environ.get(self.variable, "").strip()
        return text or None


@dataclass(frozen=True)
class Secret(Setting):
    """A setting that is never written to a document or a log line."""


#: The designs, the catalogue's footprints and every derived document.
documents = Documents("pcb")

#: The directory of the user's own jlcparts download (`cache.sqlite3`).
#: Never shipped with the package.
jlcparts = Setting(
    "jlcparts-cache",
    "PRECIS_PCB_JLCPARTS",
    "the directory of your jlcparts download; see https://yaqwsx.github.io/jlcparts/",
)

#: The JLCPCB Open API credentials for live stock and price (`refresh`).
jlcpcb_app_id = Secret("jlcpcb-app-id", "JLCPCB_APP_ID", "your JLCPCB Open API app id")
jlcpcb_access_key = Secret(
    "jlcpcb-access-key", "JLCPCB_ACCESS_KEY", "your JLCPCB Open API access key"
)
jlcpcb_secret_key = Secret(
    "jlcpcb-secret-key", "JLCPCB_SECRET_KEY", "your JLCPCB Open API secret key"
)

__all__ = [
    "Documents",
    "Secret",
    "Setting",
    "documents",
    "jlcparts",
    "jlcpcb_access_key",
    "jlcpcb_app_id",
    "jlcpcb_secret_key",
]
