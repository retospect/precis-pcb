"""A host in memory, for tests without a database.

``MemoryHost`` satisfies :class:`precis_pcb.host.Host`: one memory store of
documents for its life, the things of the designs counted from 1, a
catalogue in dicts, a queue in a list, and prepared answers of a model.
The host's own double replaces it when the host has one.

One rule here is this double's own and not yet the host's: a design that
is described again under the slug of a retired thing gets that thing's
number back, so that the restore of a removed ``board.json`` brings the
design back as it was.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Any

from precis_pcb.docstore import (
    Delete,
    Document,
    DocumentMissing,
    MemoryStore,
    Restore,
    Write,
)
from precis_pcb.host import NAMESPACE, Answer, Described, Namespace


class _Designs(MemoryStore):
    def __init__(self, namespace: Namespace, by: str | None) -> None:
        super().__init__(by=by)
        self._namespace = namespace
        self._numbers: dict[str, int] = {}
        self._slugs: dict[int, str] = {}
        self._descriptions: dict[int, Described | None] = {}

    def thing(self, slug: str) -> int | None:
        with self._lock:
            return self._numbers.get(slug)

    def slug_of(self, number: int) -> str | None:
        with self._lock:
            return self._slugs.get(number)

    def described(self, number: int) -> Described | None:
        with self._lock:
            return self._descriptions.get(number)

    def retired(self, number: int) -> bool:
        with self._lock:
            return number in self._descriptions and self._descriptions[number] is None

    def _read_current(self, name: str) -> Document | None:
        try:
            return self.read(name)
        except DocumentMissing:
            return None

    def apply(
        self, changes: Iterable[Write | Delete | Restore]
    ) -> dict[str, str | None]:
        # All four single-document mutations go through MemoryStore.apply.
        with self._lock:
            before = self._docs.copy()
            made = super().apply(changes)
            slugs = dict.fromkeys(
                self._namespace.design_of(name)
                for name, revision in made.items()
                if revision != before.get(name)
            )
            descriptions = {
                slug: self._namespace.describe(slug, self._read_current)
                for slug in slugs
                if slug is not None
            }
            for slug, description in descriptions.items():
                number = self._numbers.get(slug)
                if number is None:
                    if description is None:
                        continue
                    number = len(self._numbers) + 1
                    self._numbers[slug] = number
                    self._slugs[number] = slug
                self._descriptions[number] = description
            return made


class _Catalog:
    def __init__(self) -> None:
        self.parts: dict[str, Mapping[str, Any]] = {}
        self.footprints: dict[str, Mapping[str, Any]] = {}
        self.refreshes: dict[str, str] = {}

    def part(self, number: str) -> Mapping[str, Any] | None:
        return deepcopy(self.parts.get(number))

    def footprint(self, number: str) -> Mapping[str, Any] | None:
        return deepcopy(self.footprints.get(number))

    def put_footprint(self, number: str, footprint: Mapping[str, Any]) -> None:
        self.footprints[number] = deepcopy(dict(footprint))

    def refresh(self, number: str) -> str:
        return self.refreshes.get(number, "miss")


@dataclass
class _Queued:
    body: str


class _Jobs:
    def __init__(self) -> None:
        self.queued: list[dict[str, Any]] = []
        self._answers: dict[str, _Queued] = {}
        self._lock = Lock()

    def queue(
        self,
        *,
        job_type: str,
        executor: str,
        parent_id: int,
        params: Mapping[str, Any],
        idem_key: str,
    ) -> _Queued:
        with self._lock:
            if idem_key not in self._answers:
                self.queued.append(
                    dict(
                        job_type=job_type,
                        executor=executor,
                        parent_id=parent_id,
                        params=deepcopy(dict(params)),
                        idem_key=idem_key,
                    )
                )
                self._answers[idem_key] = _Queued(
                    f"Queued {job_type} under {parent_id}"
                )
            return self._answers[idem_key]


class _Models:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests: list[dict[str, Any]] = []

    def ask(
        self,
        *,
        tier: str,
        source: str,
        prompt: str,
        ref_id: int | None = None,
        **options: Any,
    ) -> Answer:
        self.requests.append(
            dict(
                tier=tier,
                source=source,
                prompt=prompt,
                ref_id=ref_id,
                **deepcopy(options),
            )
        )
        return self.answers.pop(0)

    def embed(self, text: str) -> tuple[float, ...]:
        return (0.25, 0.75)


class MemoryHost:
    def __init__(self, namespace: Namespace = NAMESPACE, by: str | None = None) -> None:
        self._documents = _Designs(namespace, by)
        self.catalog = _Catalog()
        self.jobs = _Jobs()
        self.models = _Models()

    def documents(self, *, tx: Any = None) -> _Designs:
        return self._documents

    def described(self, number: int) -> Described | None:
        return self._documents.described(number)

    def retired(self, number: int) -> bool:
        return self._documents.retired(number)
