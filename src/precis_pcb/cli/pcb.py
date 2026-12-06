"""Copy current PCB design documents between directory stores."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mcp_dispatch_store import Delete, DirectoryStore, Write, check_name, is_json_name

from precis_pcb.design_files import ARCHIVE, BOARD, _own


def add_parser(sub: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = sub.add_parser("pcb", help="Copy PCB design documents.")
    export = parser.add_subparsers(dest="pcb_cmd", required=True).add_parser(
        "export-files", help="Copy current designs from a directory store."
    )
    export.add_argument("root", type=Path, help="Destination directory.")
    export.add_argument(
        "slugs", nargs="*", metavar="SLUG", help="Designs to copy (default: all)."
    )
    export.add_argument(
        "--from",
        dest="source",
        type=Path,
        required=True,
        metavar="SOURCE",
        help="Source directory store.",
    )
    export.add_argument(
        "--force",
        "--overwrite",
        action="store_true",
        help="Replace an existing design.",
    )
    export.set_defaults(func=run)
    return parser


def _copy(source, destination, slug, force):
    check_name(slug)
    if "/" in slug:
        raise ValueError(f"expected a design slug, got {slug!r}")
    prefix = slug + "/"
    names = source.names(prefix)
    if prefix + BOARD not in names and not any(
        name.startswith(prefix + ARCHIVE) for name in names
    ):
        raise ValueError("no documents for this design")
    # Replace files of the design, preserving unrelated files in its directory.
    owned = {prefix + local for local in _own(destination, prefix)}
    incoming = set(names)
    previous = {
        name: destination.revision(name)
        for name in destination.names(prefix)
        if name in owned
        or name in incoming
        or name.startswith((prefix + ARCHIVE, prefix + "runs/"))
    }
    if previous and not force:
        raise ValueError("destination design exists (use --force to replace it)")
    changes = []
    for name in names:
        doc = source.read(name)
        changes.append(
            Write(
                name,
                doc.json if is_json_name(name) else doc.data,
                expect=previous.pop(name, None),
            )
        )
    changes.extend(Delete(name, expect=revision) for name, revision in previous.items())
    destination.apply(changes)


def run(args: argparse.Namespace) -> None:
    try:
        source = DirectoryStore(args.source)
        dest = DirectoryStore(args.root, create=True)
        slugs = args.slugs
        if not slugs:
            designs = set()
            for name in source.names():
                slug, _, local = name.partition("/")
                if local == BOARD or local.startswith(ARCHIVE):
                    designs.add(slug)
            slugs = sorted(designs)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"pcb export-files: {exc}") from exc
    failed = False
    for slug in slugs:
        try:
            _copy(source, dest, slug, args.force)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(f"pcb export-files: {slug}: {exc}", file=sys.stderr)
            failed = True
        else:
            print(slug)
    if failed:
        raise SystemExit(3)
