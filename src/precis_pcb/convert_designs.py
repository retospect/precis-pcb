"""Convert 0.3 directory exports without replaying their head history."""

from collections.abc import Iterable

from mcp_dispatch_store import DirectoryStore, DocumentStore, Write, is_json_name

from precis_pcb.design_files import (
    ARCHIVE,
    CATALOG_SLUG,
    CHECKS,
    DESIGN,
    FORM,
    LOG,
    NOTES,
    ORDER,
    PROFILE,
    SNAPSHOTS,
    DesignError,
    _lines,
    _numbered,
    _slug,
    append_log,
    content_hash,
    design_revision,
    join_batch,
    validate,
)

_MEMBERS = {
    "board.json": "board",
    "placement.json": "placement",
    "main.py": "script",
    "trace.json": "trace",
    "routes.json": "routes",
    "footprints.json": "footprints",
    "parts.json": "parts",
}


def _check_head(source, prefix, names, revision):
    name = prefix + "head.json"
    head = source.read_json(name)
    validate(head, "legacy_head", name)
    n = head["n"]
    if n < 1 or not 0 <= head["state"] <= n:
        raise DesignError(f"{name}: invalid change or state number")
    if min(head["checks"], head["snapshots"]) < 0:
        raise DesignError(f"{name}: negative document count")
    if (head["previous"] is None) != (n == 1) or (n != 1 and "base" in head):
        raise DesignError(f"{name}: invalid previous revision or base")
    for filename, digest in head["documents"].items():
        if filename not in names:
            raise DesignError(f"head.json names missing {filename}")
        if source.revision(prefix + filename) != digest:
            raise DesignError(f"head.json names a different revision of {filename}")
    for family in ("checks", "snapshots"):
        for number in range(1, head[family] + 1):
            filename = f"{family}/{number:04d}.json"
            if filename not in names:
                raise DesignError(f"head.json names missing {filename}")
    if head["revision"] != revision:
        raise DesignError("head.json names a different design revision")


def convert_design(source: DocumentStore, dest: DocumentStore, slug: str) -> None:
    prefix = _slug(slug) + "/"
    names = {name[len(prefix) :] for name in source.names(prefix)}
    if DESIGN in names:
        raise DesignError("source already contains design.json")
    if dest.names(prefix):
        raise DesignError("destination already contains documents for this design")

    value = {"form": FORM}
    for filename, key in _MEMBERS.items():
        if filename in names:
            doc = source.read(prefix + filename)
            value[key] = doc.data.decode("utf-8") if key == "script" else doc.json
    if "board" not in value:
        raise DesignError("missing board.json")
    value.setdefault("placement", {"form": FORM, "poses": {}, "fixed_copper": []})
    validate(value, "design", prefix + DESIGN)
    join_batch(value["board"]["batch"], value["placement"]["poses"])
    revision = design_revision(value["board"], value["placement"], value.get("trace"))
    if "head.json" in names:
        _check_head(source, prefix, names, revision)

    changes = [Write(prefix + DESIGN, value, expect=None)]
    kinds = {ORDER: "order", PROFILE: "profile"}
    for family, kind in ((CHECKS, "check"), (SNAPSHOTS, "snapshot")):
        kinds.update(
            {
                name[len(prefix) :]: kind
                for _, name in _numbered(source, prefix + family)
            }
        )
    for local in sorted(names):
        if (
            local not in kinds
            and local != NOTES
            and not local.startswith(("runs/", ARCHIVE))
        ):
            continue
        name = prefix + local
        doc = source.read(name)
        if local == NOTES:
            _lines(doc.data, "note", name)
        elif local in kinds:
            validate(doc.json, kinds[local], name)
        elif local.startswith(ARCHIVE):
            validate(doc.json, "archive", name)
        changes.append(
            Write(name, doc.json if is_json_name(name) else doc.data, expect=None)
        )
    name = prefix + LOG
    raw = source.read_bytes(name) if LOG in names else b""
    _lines(raw, "change", name)
    entry = dict(
        op="convert", at=None, before=None, after=revision, version=content_hash(value)
    )
    changes.append(Write(name, append_log(raw, entry, name), expect=None))
    dest.apply(changes)


def convert_designs(
    source: DocumentStore, dest: DocumentStore, slugs: Iterable[str] | None = None
) -> int:
    if slugs is None:
        slugs = sorted(
            {
                name.split("/")[0]
                for name in source.names()
                if not name.startswith(CATALOG_SLUG + "/")
                and name.count("/") == 1
                and name.split("/")[1] in {*_MEMBERS, "head.json"}
            }
        )
    failed = False
    for slug in slugs:
        try:
            convert_design(source, dest, slug)
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            print(f"FAIL {slug}: {exc}")
            failed = True
        else:
            print(f"PASS {slug}")
    return int(failed)


def run(args) -> None:
    source, dest = args.source.resolve(), args.dest.resolve()
    if dest.is_relative_to(source):
        raise SystemExit("source and destination must be separate directory stores")
    status = convert_designs(
        DirectoryStore(source), DirectoryStore(dest, create=True), args.slugs or None
    )
    if status:
        raise SystemExit(status)
