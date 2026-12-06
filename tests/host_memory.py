"""A host in memory, for tests without a database.

``MemoryHost`` satisfies :class:`precis_pcb.host.Host`: one memory store of
documents for its life, the things of the designs counted from 1, a
catalogue in dicts, a queue in a list, and prepared answers of a model.
The host's own double replaces it when the host has one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import RLock
from typing import Any

from mcp_dispatch_store import (
    Delete,
    Document,
    DocumentMissing,
    MemoryStore,
    Restore,
    Write,
)

from precis_pcb.host import NAMESPACE, Answer, Described, Found, Namespace


@dataclass
class _Thing:
    slug: str
    identity: str | None
    description: Described | None


@dataclass
class _Found:
    slug: str
    title: str
    score: float


class _Designs(MemoryStore):
    def __init__(
        self, namespace: Namespace, by: str | None, first_number: int, allocate=None
    ) -> None:
        super().__init__(by=by)
        self._first_number = first_number
        self.allocate = allocate or (
            lambda: max(self._things, default=self._first_number - 1) + 1
        )
        self.on_change = None
        self._namespace = namespace
        self.assigned_numbers: dict[str, list[int]] = {}
        self._numbers: dict[str, int] = {}
        self._things: dict[int, _Thing] = {}

    def thing(self, slug: str) -> int | None:
        with self._lock:
            return self._numbers.get(slug)

    def slug_of(self, number: int) -> str | None:
        with self._lock:
            thing = self._things.get(number)
            # A thing whose name went to a newer thing holds no slug.
            if thing is None or self._numbers.get(thing.slug) != number:
                return None
            return thing.slug

    def described(self, number: int) -> Described | None:
        with self._lock:
            thing = self._things.get(number)
            return thing.description if thing else None

    def seed_retired(self, slug: str, number: int) -> None:
        """A recorded retired thing whose design has no current documents."""
        assert number not in self._things and slug not in self._numbers
        self._things[number] = _Thing(slug, None, None)
        self._numbers[slug] = number

    def retired(self, number: int) -> bool:
        with self._lock:
            thing = self._things.get(number)
            return thing is not None and thing.description is None

    def search(self, query: str, *, limit: int) -> list[Found]:
        words = query.lower().split()
        if not words or limit <= 0:
            return []
        found: list[Found] = []
        with self._lock:
            for thing in self._things.values():
                description = thing.description
                if description is None:
                    continue
                text = f"{description.title} {description.text}".lower()
                score = sum(word in text for word in words) / len(words)
                if score > 0:
                    found.append(_Found(thing.slug, description.title, score))
        found.sort(key=lambda hit: (-hit.score, hit.slug))
        return found[:limit]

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
            # For PCB the namespace describes a live thing exactly while design.json exists.
            descriptions = {
                slug: self._namespace.describe(slug, self._read_current)
                for slug in slugs
                if slug is not None
            }
            changed = set()
            for slug, description in descriptions.items():
                number = self._numbers.get(slug)
                if number is not None:
                    changed.add(number)
                    thing = self._things[number]
                    live = thing.description is not None
                    # A live thing stays the design's while the identity
                    # is None or the one kept. A retired thing is revived
                    # only by the identity kept on it: None never is one.
                    if description is None or (
                        description.identity == thing.identity
                        if description.identity is not None
                        else live
                    ):
                        thing.description = description
                        continue
                    thing.description = None
                if description is not None:
                    assigned = self.assigned_numbers.get(slug)
                    number = assigned.pop(0) if assigned else self.allocate()
                    changed.add(number)
                    self._numbers[slug] = number
                    self._things[number] = _Thing(
                        slug, description.identity, description
                    )
            if self.on_change is not None:
                for number in sorted(changed):
                    self.on_change(number, self.slug_of(number), self.described(number))
            return made


class _Catalog:
    def __init__(self) -> None:
        self.parts: dict[str, Mapping[str, Any]] = {}
        self.records: dict[str, int] = {}
        self.footprints: dict[str, Mapping[str, Any]] = {}
        self.refreshes: dict[str, str] = {}

    def part(self, number: str) -> Mapping[str, Any] | None:
        return deepcopy(self.parts.get(number))

    def with_mpn(self, mpn: str) -> list[tuple[str, str]]:
        key = mpn.casefold()
        return [
            (number, part.get("mfr") or "")
            for number, part in self.parts.items()
            if isinstance(mfr_part := part.get("mfr_part"), str)
            and mfr_part.casefold() == key
        ]

    def in_package(self, package: str) -> list[tuple[str, Mapping[str, Any]]]:
        return [
            (number, deepcopy(part.get("params") or {}))
            for number, part in self.parts.items()
            if part.get("package") == package
        ]

    def record(self, number: str) -> int | None:
        return self.records.get(number)

    def footprint(self, number: str) -> Mapping[str, Any] | None:
        return deepcopy(self.footprints.get(number))

    def put_footprint(self, number: str, footprint: Mapping[str, Any]) -> None:
        self.footprints[number] = deepcopy(dict(footprint))

    def refresh(self, number: str) -> str:
        return self.refreshes.get(number, "miss")


@dataclass
class _Queued:
    body: str
    ref_id: int
    reused: bool


class _Jobs:
    def __init__(self, allocate=None, lock=None) -> None:
        self.allocate = allocate or (lambda: len(self.queued))
        self.on_queue = None
        self.queued: list[dict[str, Any]] = []
        self.assigned_numbers: list[int] = []
        self._answers: dict[str, _Queued] = {}
        self._lock = lock or RLock()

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
            if idem_key in self._answers:
                return replace(self._answers[idem_key], reused=True)
            self.queued.append(
                dict(
                    job_type=job_type,
                    executor=executor,
                    parent_id=parent_id,
                    params=deepcopy(dict(params)),
                    idem_key=idem_key,
                )
            )
            number = (
                self.assigned_numbers.pop(0)
                if self.assigned_numbers
                else self.allocate()
            )
            answer = _Queued(
                f"created job id={number} (STATUS:queued, job_type={job_type!r}, executor={executor!r}, origin='background'). "
                f'poll: get {{"path": "job/get", "id": {number}}}.',
                number,
                False,
            )
            self._answers[idem_key] = answer
            if self.on_queue is not None:
                self.on_queue(number, self.queued[-1])
            return answer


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


class MemoryHost:
    def __init__(
        self,
        namespace: Namespace = NAMESPACE,
        by: str | None = None,
        *,
        first_number: int = 1,
        allocate=None,
    ) -> None:
        self._documents = _Designs(namespace, by, first_number, allocate)
        self.catalog = _Catalog()
        self.jobs = _Jobs(allocate, self._documents._lock)
        self.models = _Models()

    def documents(self, *, tx: Any = None) -> _Designs:
        return self._documents

    def described(self, number: int) -> Described | None:
        return self._documents.described(number)

    def retired(self, number: int) -> bool:
        return self._documents.retired(number)
