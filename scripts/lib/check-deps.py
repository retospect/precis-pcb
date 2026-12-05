"""scripts/lib/check-deps.py: every dependency of precis-pcb imports.

``scripts/test`` runs against the Python environment baked into precis-mcp's
dev image. A dependency this package declares and the image lacks would show
up as a ``ModuleNotFoundError`` in whichever test file is collected first.
This check names it before pytest starts.

``--with-flags`` prints the ``uv run`` flags that cover the gap (one line,
nothing else) and is what ``scripts/test`` adds to the run by itself.

``precis-mcp`` is not in the answer of ``--with-flags``: the tests run against
the checkout mounted in the container, never against a release.
"""

from __future__ import annotations

import importlib
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

PYPROJECT_PATH = Path(__file__).resolve().parents[2] / "pyproject.toml"

# Distributions whose import name is not ``name.lower().replace("-", "_")``.
IMPORT_NAME_OVERRIDES = {
    "precis-mcp": "precis",
}

# Never bridged from an index.
_NOT_BRIDGED = {"precis-mcp"}


def _missing(deps: list[str]) -> list[tuple[str, str]]:
    """``(distribution, import name)`` of every dependency that does not
    import here."""
    missing: list[tuple[str, str]] = []
    for raw in deps:
        req = Requirement(raw)
        if req.marker is not None and not req.marker.evaluate():
            continue
        key = req.name.lower()
        mod = IMPORT_NAME_OVERRIDES.get(key, key.replace("-", "_"))
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append((req.name, mod))
    return missing


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    missing = _missing(data["project"]["dependencies"])

    if "--with-flags" in argv:
        print(
            " ".join(
                f"--with {name}"
                for name, _ in missing
                if name.lower() not in _NOT_BRIDGED
            )
        )
        return 0 if not missing else 1

    if missing:
        print(
            "precis-pcb: dependencies that do not import in this environment: "
            + ", ".join(f"{name} (import {mod})" for name, mod in missing),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
