"""Placement run records stored on terminal job refs.

Each record carries the schema and placer versions, input and result
digests, outcome and placement payload or refusal.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

log = logging.getLogger(__name__)

#: ``meta.run_record``'s schema tag — bump on any shape change.
RUN_RECORD_SCHEMA = "precis_pcb-run/1"
#: The record-format version replay validates against. Bump when a stored
#: record's meaning changes; older records are SKIPPED, never migrated
#: (the event store refits, it does not pickle).
RUN_RECORD_CODE_VERSION = 1


def placer_code_version(placer: str) -> int | None:
    """The placer's OWN code version as this build knows it — the topo
    kernel's ``topoplace.runstore.CODE_VERSION`` for ``'topo'``, the
    anneal's ``optimize.ANNEAL_CODE_VERSION`` for ``'anneal'``. NOT the
    record-format :data:`RUN_RECORD_CODE_VERSION`: a placer-code change
    invalidates stored poses even when the record shape is unchanged.
    ``None`` = a placer name this build does not know — the record is
    unreadable either way. Imported lazily: this module is store-side
    while both versions live kernel-side."""
    if placer == "topo":
        from precis_pcb.topoplace.runstore import CODE_VERSION

        return int(CODE_VERSION)
    if placer == "anneal":
        from precis_pcb.optimize import ANNEAL_CODE_VERSION

        return int(ANNEAL_CODE_VERSION)
    return None


def _part_meta(i: dict[str, Any]) -> dict[str, Any]:
    part = i.get("part")
    return part if isinstance(part, dict) else {}


def footprint_fingerprint(graph: dict[str, Any]) -> str:
    """The part-identity half of the lookup key — a digest over the
    sorted ``(refdes, part, footprint, value)`` tuples. ``content_hash``
    deliberately does not cover them (gr512900 fix 2): a footprint or
    part swap on the same refdes leaves the pose digest unchanged but
    must NOT hit the old record — the stored poses were computed for
    different geometry. ``part`` is the catalog SKU (``part_lcsc``,
    falling back to the epro part blob's mpn); ``value`` the part blob's
    value, else the component label — the de-facto value string for
    non-catalog parts (``"100nF 0402"``). Stored on the record and
    compared in :func:`lookup`; a mismatch — or a record written before
    the field existed — is a miss, never a wrong replay."""
    rows = sorted(
        (
            str(i.get("refdes") or ""),
            str(
                i.get("part_lcsc")
                or _part_meta(i).get("mpn")
                or _part_meta(i).get("name")
                or ""
            ),
            str(i.get("footprint") or ""),
            str(_part_meta(i).get("value") or i.get("label") or ""),
        )
        for i in graph.get("instances") or []
    )
    return hashlib.blake2b(
        json.dumps(rows, default=str).encode("utf-8"), digest_size=12
    ).hexdigest()


def committed_record(
    *,
    op: str,
    placer: str,
    params: dict[str, Any],
    input_digest: str,
    result_digest: str,
    footprint_digest: str,
    poses: dict[str, dict[str, Any]],
    scores: dict[str, Any],
    ripped_fixed_ids: list[int],
    placement_only: bool,
    elites: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The record a gate-clean run leaves. ``poses`` is
    ``{refdes: {x, y, rot, side}}``; ``scores`` the run's
    ``meta.last_place`` payload verbatim; ``elites`` a pointer at the
    placer's stored elite set (topo's ``meta.topo_run.files``
    ``elites.json``) — S2's warm-start reads it, replay never does.
    ``placement_only`` flags a run that had no route stage (the anneal
    always; topo without ``route=True``) so replay can say
    "placement replayed; route not replayed" — a routed run's record is
    stamped only after that stage SUCCEEDED (gr512900 fix 4)."""
    record: dict[str, Any] = {
        "schema": RUN_RECORD_SCHEMA,
        "code_version": RUN_RECORD_CODE_VERSION,
        "op": op,
        "placer": placer,
        "placer_code_version": placer_code_version(placer),
        "params": dict(params),
        "input_digest": str(input_digest),
        "result_digest": str(result_digest),
        "footprint_digest": str(footprint_digest),
        "outcome": "committed",
        "poses": poses,
        "scores": dict(scores),
        "ripped_fixed_ids": [int(i) for i in ripped_fixed_ids],
        "placement_only": bool(placement_only),
    }
    if elites is not None:
        record["elites"] = dict(elites)
    return record


def refused_record(
    *,
    op: str,
    placer: str,
    params: dict[str, Any],
    input_digest: str,
    footprint_digest: str,
    verdict: str,
    failure_class: str | None,
) -> dict[str, Any]:
    """The record a refused run leaves — evidence of what did NOT work.
    Carries the gate verdict so a resubmit on the same input replays the
    refusal instead of paying for the same anneal."""
    return {
        "schema": RUN_RECORD_SCHEMA,
        "code_version": RUN_RECORD_CODE_VERSION,
        "op": op,
        "placer": placer,
        "placer_code_version": placer_code_version(placer),
        "params": dict(params),
        "input_digest": str(input_digest),
        "result_digest": None,
        "footprint_digest": str(footprint_digest),
        "outcome": "refused",
        "refusal": {"verdict": verdict, "failure_class": failure_class},
    }


def _validate(
    job_id: int, record: Any, op: str, matched: str, footprint: str
) -> dict[str, Any] | None:
    """The record iff this build can read it AND its part identity still
    matches the resubmit's, else ``None`` with a logged reason — a
    corrupt, stale-version or BOM-drifted record costs the hit, never
    the resubmit."""
    if not isinstance(record, dict):
        log.warning("run_record: job %d record is %r, not an object", job_id, record)
        return None
    if record.get("schema") != RUN_RECORD_SCHEMA:
        log.warning(
            "run_record: job %d record schema %r unreadable (want %r); skipped",
            job_id,
            record.get("schema"),
            RUN_RECORD_SCHEMA,
        )
        return None
    if record.get("code_version") != RUN_RECORD_CODE_VERSION:
        log.warning(
            "run_record: job %d record code_version %r unreadable (want %r); skipped",
            job_id,
            record.get("code_version"),
            RUN_RECORD_CODE_VERSION,
        )
        return None
    if record.get("op") != op or record.get("outcome") not in ("committed", "refused"):
        log.warning(
            "run_record: job %d record op/outcome corrupt (%r/%r); skipped",
            job_id,
            record.get("op"),
            record.get("outcome"),
        )
        return None
    # The placer's OWN code version, not the record format's: an anneal or
    # kernel change invalidates stored poses even when the record still
    # parses — replay it and the "verbatim" result was computed by code
    # that no longer exists.
    want_placer = placer_code_version(str(record.get("placer") or ""))
    if want_placer is None or record.get("placer_code_version") != want_placer:
        log.warning(
            "run_record: job %d record placer %r code version %r "
            "(this build: %r); skipped",
            job_id,
            record.get("placer"),
            record.get("placer_code_version"),
            want_placer,
        )
        return None
    # Part identity rides alongside the pose digest (gr512900 fix 2): a
    # footprint/part/value swap on the same refdes does NOT change
    # ``content_hash``, but the stored poses were computed for the old
    # part's geometry — replaying them is the wrong-result failure this
    # key exists to prevent. Records predating the field miss the same
    # way.
    if record.get("footprint_digest") != footprint:
        log.warning(
            "run_record: job %d record footprint digest %r != resubmit "
            "%r (part/footprint/value changed); skipped",
            job_id,
            record.get("footprint_digest"),
            footprint,
        )
        return None
    if matched == "input" and record.get("input_digest") is None:
        log.warning("run_record: job %d record has no input_digest; skipped", job_id)
        return None
    if record["outcome"] == "committed" and not isinstance(record.get("poses"), dict):
        log.warning(
            "run_record: job %d committed record has no pose map; skipped", job_id
        )
        return None
    return record


__all__ = [
    "RUN_RECORD_CODE_VERSION",
    "RUN_RECORD_SCHEMA",
    "committed_record",
    "footprint_fingerprint",
    "placer_code_version",
    "refused_record",
]
