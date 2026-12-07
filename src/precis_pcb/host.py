"""The host binds the PCB namespace to its document store. The hub and job
context supply records for cross-kind links, part facts and checklists.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from mcp_dispatch_store import BadName, Document, DocumentStore, check_name

import precis_pcb.design_files as files


@dataclass(frozen=True)
class Described:
    """A design as the host's record shows it: the title, the text the
    host's search reads, and the small facts a list of designs shows.

    An identity stays the same over the life of a design. The host keeps
    it on the thing. For a live thing, None means the same design, as
    does a matching identity. A retired thing is revived by a put only
    for the same identity, and None is no identity: never revived by a
    put. A different string at the same slug gives the design a new thing
    and leaves the old one retired.
    """

    title: str
    text: str
    data: Mapping[str, Any]
    identity: str | None = None


@runtime_checkable
class Namespace(Protocol):
    """What a kind hands the host with its documents.

    ``name`` is the scope of the document names and the type of the thing
    (``"pcb"``).
    """

    name: str

    def design_of(self, name: str) -> str | None:
        """The slug of the design the document ``name`` belongs to, None
        for a document of no design."""
        ...

    def describe(
        self, slug: str, read: Callable[[str], Document | None]
    ) -> Described | None:
        """The design ``slug`` as the host's record is to show it.

        The host calls it once for each design that a unit of changes
        touched, after the unit. ``read(name)`` gives a document as the
        unit left it, None when there is none. The answer None says that
        the design is gone, and the host retires the thing.
        """
        ...


@runtime_checkable
class Found(Protocol):
    """A design the host's search found."""

    slug: str
    title: str
    score: float


@runtime_checkable
class Things(Protocol):
    """The number of a design's thing, and the design of a number.

    One thing holds a slug at a time. ``thing(slug)`` is the thing that
    holds it now, live or retired. A thing gets its number when its design
    is first described. A design described at the slug of a retired thing
    revives it, with its number, tags and links, only when it gives the
    identity kept on that thing. Identity None: never revived by a put.
    The design is then a new thing with a new number that takes the name,
    and no tag or link of the retired one comes back with it. If a
    described identity is a string different from the one kept on a live
    thing, the host retires the old thing and gives the slug to a new one.
    A thing that lost its name keeps its number, and ``slug_of`` of that
    number is None.
    """

    def thing(self, slug: str) -> int | None:
        """The number of the thing that holds ``slug`` now, live or
        retired, None when the slug never had one."""
        ...

    def slug_of(self, number: int) -> str | None:
        """The slug the thing ``number`` holds, None when it holds none
        or the number is no thing of this namespace."""
        ...

    def search(self, query: str, *, limit: int) -> list[Found]:
        """Up to ``limit`` live things of this namespace that match the
        query, best first."""
        ...


@runtime_checkable
class Designs(DocumentStore, Things, Protocol):
    """The documents of one namespace and the things of its designs: what
    :meth:`Host.documents` gives."""


@runtime_checkable
class Host(Protocol):
    """Everything the kind asks of its host."""

    def documents(self, *, tx: Any = None) -> Designs:
        """The documents of this namespace. The author of a write is who
        acts. ``tx`` is the host's own unit of work, given when a document
        and a record of the host must change together."""
        ...


class _PcbNamespace:
    """The namespace of this kind. Outside pcb-catalog, every document ``<slug>/...`` is of the
    design ``<slug>``; a name of one segment is of no design. A design is
    there while it has its ``design.json``. Its identity is None, so a
    design put under the slug of a removed design is a new thing."""

    name = "pcb"

    def design_of(self, name: str) -> str | None:
        try:
            check_name(name)
        except BadName:
            return None
        slug, slash, _ = name.partition("/")
        return slug if slash and slug != files.CATALOG_SLUG else None

    def describe(
        self, slug: str, read: Callable[[str], Document | None]
    ) -> Described | None:
        if slug == files.CATALOG_SLUG:
            return None
        doc = read(f"{slug}/{files.DESIGN}")
        if doc is None:
            return None
        # A document store accepts any JSON value. Even an incomplete board
        # describes a design while its design.json exists.
        board = doc.json.get("board") if isinstance(doc.json, dict) else None
        board = board if isinstance(board, dict) else {}
        title = str(board.get("title") or slug)
        batch = board.get("batch")
        batch = batch if isinstance(batch, dict) else {}
        parts = _rows(batch.get("components"))
        labels = sorted(
            {str(p.get("label") or p.get("refdes") or "part") for p in parts}
        )
        nets = sorted(
            {str(n["name"]) for n in _rows(batch.get("nets")) if n.get("name")}
        )
        text = (
            f"{title} (PCB design). {len(parts)} parts: {', '.join(labels)}. "
            f"Nets: {', '.join(nets[:8])}."
        )
        data: dict[str, Any] = {"parts": len(parts), "nets": len(nets)}
        if isinstance(board.get("phase"), str):
            data["phase"] = board["phase"]
        return Described(title, text, data)


def _rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, dict)]


NAMESPACE: Namespace = _PcbNamespace()


def require_host(host: Host | None) -> Host:
    if host is None:
        from precis.errors import BadInput

        raise BadInput(
            "pcb: this server gives the pcb kind no document store; "
            "precis-pcb 0.4 keeps designs only as documents"
        )
    return host
