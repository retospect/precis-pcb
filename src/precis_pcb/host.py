"""What the kind asks of its host once a design is documents.

A design is documents in a store (:mod:`precis_pcb.docstore`), each named
``<slug>/...``. Everything else the kind needs is the host's: the record of
the design with its number, its tags, its links and the search, the parts
catalogue, the queue of jobs, the language models. This module says what
the kind asks of each, as a Protocol. The host gives the objects; a test
gives doubles (``tests/host_memory.py``).

The kind keeps no record of a design beside the documents. The host keeps
one, the thing, and learns of a design from the documents alone: the kind
hands it :data:`NAMESPACE`, and after every unit of changes the host asks
which design each changed document belongs to (``design_of``) and how that
design is to be described (``describe``). The kind never writes the thing.

Nothing in the package calls this module yet.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import precis_pcb.design_files as files
from precis_pcb.docstore import BadName, Document, DocumentStore, check_name


@dataclass(frozen=True)
class Described:
    """A design as the host's record shows it: the title, the text the
    host's search reads, and the small facts a list of designs shows."""

    title: str
    text: str
    data: Mapping[str, Any]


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
class Things(Protocol):
    """The number of a design's thing, and the design of a number.

    A thing gets its number when its design is first described and keeps
    it. A retired thing keeps its number, its tags and its links, and
    answers both calls until another design takes the slug.
    """

    def thing(self, slug: str) -> int | None:
        """The number of the thing of ``slug``, None when the slug never
        had one."""
        ...

    def slug_of(self, number: int) -> str | None:
        """The slug of the thing ``number``, None when the number is no
        thing of this namespace."""
        ...


@runtime_checkable
class Designs(DocumentStore, Things, Protocol):
    """The documents of one namespace and the things of its designs: what
    :meth:`Host.documents` gives."""


@runtime_checkable
class Catalog(Protocol):
    """The parts catalogue. ``number`` is the part number by which
    ``parts.json`` and ``footprints.json`` name a catalogue part."""

    def part(self, number: str) -> Mapping[str, Any] | None:
        """What the catalogue holds of one part, None when it has no part
        of that number."""
        ...

    def footprint(self, number: str) -> Mapping[str, Any] | None:
        """The footprint stored for the part, None when none is stored."""
        ...

    def put_footprint(self, number: str, footprint: Mapping[str, Any]) -> None:
        """Store ``footprint`` for the part, in place of the one stored."""
        ...

    def refresh(self, number: str) -> str:
        """Ask the supplier about the part now: ``"hit"``, ``"miss"`` or
        ``"error: ..."``."""
        ...


@runtime_checkable
class Queued(Protocol):
    """The answer to a queued job. ``body`` is the text to show the
    caller."""

    body: str


@runtime_checkable
class Jobs(Protocol):
    """The queue of jobs."""

    def queue(
        self,
        *,
        job_type: str,
        executor: str,
        parent_id: int,
        params: Mapping[str, Any],
        idem_key: str,
    ) -> Queued:
        """Queue one job under the record ``parent_id``, for a design the
        number :meth:`Things.thing` answers. A second request with the
        same ``idem_key`` queues nothing."""
        ...


@runtime_checkable
class Answer(Protocol):
    """What a language model answered: the text, the data read from it,
    and the error when the question failed."""

    text: str
    data: Any
    error: str | None


@runtime_checkable
class Models(Protocol):
    """The language models."""

    def ask(
        self,
        *,
        tier: str,
        source: str,
        prompt: str,
        ref_id: int | None = None,
        **options: Any,
    ) -> Answer:
        """One question to a language model. ``tier`` says how strong a
        model, ``source`` what asks; the spend is booked on ``source`` and
        on ``ref_id``."""
        ...

    def embed(self, text: str) -> Sequence[float]:
        """The vector of a search query."""
        ...


@runtime_checkable
class Host(Protocol):
    """Everything the kind asks of its host."""

    catalog: Catalog
    jobs: Jobs
    models: Models

    def documents(self, *, tx: Any = None) -> Designs:
        """The documents of this namespace. The author of a write is who
        acts. ``tx`` is the host's own unit of work, given when a document
        and a record of the host must change together."""
        ...


class _PcbNamespace:
    """The namespace of this kind. Every document ``<slug>/...`` is of the
    design ``<slug>``; a name of one segment is of no design. A design is
    there while it has its ``board.json``."""

    name = "pcb"

    def design_of(self, name: str) -> str | None:
        try:
            check_name(name)
        except BadName:
            return None
        slug, slash, _ = name.partition("/")
        return slug if slash else None

    def describe(
        self, slug: str, read: Callable[[str], Document | None]
    ) -> Described | None:
        doc = read(f"{slug}/{files.BOARD}")
        if doc is None:
            return None
        # A document store accepts any JSON value. Even an incomplete board
        # has an identity while its board.json exists.
        board = doc.json if isinstance(doc.json, dict) else {}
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
