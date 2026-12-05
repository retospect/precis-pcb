#!/usr/bin/env bash
# scripts/lib/pytest-inner.sh — the part of scripts/test that runs inside the
# precis-dev container, under ONE `uv run --no-sync [--with …]` of the
# precis-mcp checkout at /app. One `uv run`, because every `uv run --with`
# builds its own overlay environment: an install made in another one is not
# the environment pytest runs in.
#
# Not for the host: it installs into the running Python environment.
set -uo pipefail

PLUGIN="${PRECIS_PLUGIN_DIR:-/plugin}"
[[ -f /app/scripts/lib/check-entry-points.py && -f "${PLUGIN}/pyproject.toml" ]] || {
    echo "pytest-inner.sh: runs in the test container only (scripts/test)" >&2
    exit 2
}

# 1. precis-mcp's entry points as its pyproject declares them now: the image
#    was baked from an older tree, and importlib.metadata reads the baked
#    table. The heal redoes the editable install in this container only.
_ep_out="$(cd /app && python3 scripts/lib/check-entry-points.py --heal 2>&1)" || {
    printf '%s\n' "${_ep_out:-}" >&2
    exit 2
}

# 2. This repository, editable and without dependencies: its entry points
#    (handler, job types, migrations, skills, commands, web) and the
#    precis_geom/pcb*.py files on the extended package path.
uv pip install --python "$(python3 -c 'import sys; print(sys.executable)')" \
    --no-deps -q -e "$PLUGIN" || {
    echo "pytest-inner.sh: the editable install of ${PLUGIN} failed" >&2
    exit 2
}

# 3. Every dependency this package declares imports.
python3 "${PLUGIN}/scripts/lib/check-deps.py" || exit 2

cd "$PLUGIN" || exit 2
exec python3 -P -m pytest --no-header --tb=short -p no:warnings "$@"
