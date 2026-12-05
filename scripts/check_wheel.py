"""Check a built wheel of precis-pcb against pyproject.toml, without installing.

    python scripts/check_wheel.py dist/precis_pcb-<version>-py3-none-any.whl

Standard library only, so it runs before any dependency is resolved:

- the version in pyproject.toml has its heading in CHANGELOG.md;
- no line of pyproject.toml, CHANGELOG.md, README.md or SPLIT-NOTES.md is
  still marked ``TODO`` + ``(release)``;
- the requirement on precis-mcp has a lower bound;
- the wheel's name, version, requirements and entry points are those of
  pyproject.toml;
- the wheel holds every file of ``src/precis_pcb`` and the four
  ``precis_geom/pcb*.py`` modules, and nothing else: no
  ``precis_geom/__init__.py`` (precis-mcp owns that package), and the files
  that are not Python (guides, checklists, capability data, templates,
  page scripts) are there.

Prints one line per check and exits 1 when any fails.
"""

from __future__ import annotations

import configparser
import re
import sys
import tomllib
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = "precis_pcb"
#: The second import package of the wheel: modules that join precis-mcp's
#: ``precis_geom`` (see SPLIT-NOTES, "precis_geom").
JOINED = "precis_geom"
HOST = "precis-mcp"

#: A line with this text names something to settle before a release.
RELEASE_MARK = "TODO" + "(release)"
MARKED_FILES = ("pyproject.toml", "CHANGELOG.md", "README.md", "SPLIT-NOTES.md")

#: Files a working install needs that are not Python: (what, pattern).
DATA = (
    ("the guide of the kind", re.compile(r"^precis_pcb/skills/precis-pcb-help\.md$")),
    (
        "the row of the kind for the overview",
        re.compile(r"^precis_pcb/skills/overview-rows\.txt$"),
    ),
    ("a review checklist", re.compile(r"^precis_pcb/data/checklists/pcb-.+\.yaml$")),
    (
        "the fabricator capabilities",
        re.compile(r"^precis_pcb/data/pcb_capabilities\.json$"),
    ),
    (
        "the schema of the design files",
        re.compile(r"^precis_pcb/data/design-files\.schema\.json$"),
    ),
    ("a page template", re.compile(r"^precis_pcb/web/templates/.+\.j2$")),
    ("a page script", re.compile(r"^precis_pcb/web/static/.+\.js$")),
)


def _name(requirement: str) -> str:
    """The distribution a requirement string names, normalised."""
    found = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return re.sub(r"[-_.]+", "-", found.group(1)).lower() if found else ""


def _bare(requirement: str) -> str:
    """A requirement in the form in which pyproject.toml and the wheel's
    METADATA compare: no marker, spaces or quotes, lowercase, the version
    clauses sorted (a build backend writes them in its own order)."""
    text = re.sub(r"[\s\"']+", "", requirement.split(";", 1)[0]).lower()
    found = re.match(r"([a-z0-9][a-z0-9._-]*)(\[[^\]]*\])?(.*)", text)
    if found is None:
        return text
    name, extras, clauses = found.group(1), found.group(2) or "", found.group(3)
    name = re.sub(r"[-_.]+", "-", name)
    return name + extras + ",".join(sorted(c for c in clauses.split(",") if c))


def _clauses(requirement: str) -> list[str]:
    """The version clauses of a requirement (``>=1.2``, ``<2``)."""
    found = re.match(r"[a-z0-9-]+(\[[^\]]*\])?(.*)", _bare(requirement))
    return [c for c in (found.group(2) if found else "").split(",") if c]


def _has_lower_bound(requirement: str) -> bool:
    return any(c.startswith((">=", "==", "~=", ">")) for c in _clauses(requirement))


def _wheel_requirements(metadata: str) -> tuple[set[str], dict[str, set[str]]]:
    """(requirements without an extra, extra -> requirements) of a METADATA."""
    core: set[str] = set()
    extras: dict[str, set[str]] = {}
    for line in metadata.splitlines():
        if not line.strip():
            break  # the headers end at the first empty line
        if not line.startswith("Requires-Dist:"):
            continue
        value = line.split(":", 1)[1]
        requirement, _, marker = value.partition(";")
        extra = re.search(r"extra\s*==\s*[\"']([^\"']+)[\"']", marker)
        if extra:
            extras.setdefault(extra.group(1), set()).add(_bare(requirement))
        else:
            core.add(_bare(requirement))
    return core, extras


def _source_files() -> set[str]:
    """What the wheel must hold, as wheel paths: the tree under ``src``."""
    out: set[str] = set()
    for top in (PACKAGE, JOINED):
        for path in (REPO / "src" / top).rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix in (".pyc", ".pyo") or path.name == ".DS_Store":
                continue
            out.add(path.relative_to(REPO / "src").as_posix())
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    wheel = Path(argv[0])
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    version: str = project["version"]
    problems: list[str] = []

    def check(ok: bool, what: str, detail: str = "") -> None:
        print(f"{'ok  ' if ok else 'FAIL'} {what}")
        if not ok:
            problems.append(f"{what}: {detail}" if detail else what)

    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    check(
        re.search(rf"^## {re.escape(version)}(\s|$)", changelog, re.M) is not None,
        f"CHANGELOG.md has a heading for {version}",
        f"add `## {version} (<date>)` above the entries of this version",
    )

    left = [
        f"{name}:{number}"
        for name in MARKED_FILES
        for number, line in enumerate(
            (REPO / name).read_text(encoding="utf-8").splitlines(), 1
        )
        if RELEASE_MARK in line
    ]
    check(
        not left,
        f"no line is still marked {RELEASE_MARK}",
        f"{', '.join(left)}: each names something to settle before a release",
    )

    host = [r for r in project["dependencies"] if _name(r) == HOST]
    check(
        len(host) == 1 and _has_lower_bound(host[0]),
        f"the requirement on {HOST} has a lower bound",
        f"pyproject.toml names {host!r}. Every {HOST} release before the split "
        f"ships the pcb kind and its own `{JOINED}/pcb.py`, so a wheel without "
        "the bound installs beside one of them and both own the same files",
    )

    check(
        wheel.name == f"{PACKAGE}-{version}-py3-none-any.whl",
        f"the wheel is named for version {version}",
        f"got {wheel.name}",
    )
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if not n.endswith("/")]
        info = f"{PACKAGE}-{version}.dist-info"
        metadata = archive.read(f"{info}/METADATA").decode("utf-8")
        entry_text = archive.read(f"{info}/entry_points.txt").decode("utf-8")

    headers = dict(
        line.split(": ", 1)
        for line in metadata.split("\n\n", 1)[0].splitlines()
        if ": " in line and not line.startswith(("Requires-Dist", "Classifier"))
    )
    check(
        headers.get("Name") == project["name"] and headers.get("Version") == version,
        "the wheel's metadata carries the name and the version",
        f"Name: {headers.get('Name')}, Version: {headers.get('Version')}",
    )

    core, extras = _wheel_requirements(metadata)
    want_core = {_bare(r) for r in project["dependencies"]}
    want_extras = {
        extra: {_bare(r) for r in requirements}
        for extra, requirements in project.get("optional-dependencies", {}).items()
    }
    check(
        core == want_core and extras == want_extras,
        "the wheel's requirements are those of pyproject.toml",
        f"wheel {sorted(core)} {extras}; pyproject {sorted(want_core)} {want_extras}",
    )

    parser = configparser.ConfigParser(delimiters=("=",))
    parser.optionxform = str  # entry point names keep their case
    parser.read_string(entry_text)
    have_points = {
        group: {name: target.strip() for name, target in parser.items(group)}
        for group in parser.sections()
    }
    want_points = project.get("entry-points", {})
    check(
        have_points == want_points,
        f"the wheel's entry points are those of pyproject.toml "
        f"({sum(len(v) for v in want_points.values())} in {len(want_points)} groups)",
        f"wheel {have_points}; pyproject {want_points}",
    )

    held = {name for name in names if not name.startswith(f"{info}/")}
    want = _source_files()
    missing, extra_files = sorted(want - held), sorted(held - want)
    check(
        not missing and not extra_files,
        f"the wheel holds the {len(want)} files of src/{PACKAGE} and "
        f"src/{JOINED}, and nothing else",
        f"missing from the wheel: {missing[:8]}; not in src: {extra_files[:8]}",
    )
    joined = sorted(name for name in held if name.startswith(f"{JOINED}/"))
    check(
        bool(joined)
        and all(re.fullmatch(rf"{JOINED}/pcb\w*\.py", name) for name in joined),
        f"of `{JOINED}` the wheel holds only pcb modules ({len(joined)}), "
        "no `__init__.py`",
        f"got {joined}",
    )
    for what, pattern in DATA:
        check(
            any(pattern.match(name) for name in names),
            f"the wheel carries {what}",
            f"no file matches {pattern.pattern}",
        )

    if problems:
        print(f"\n{len(problems)} problem(s):", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
