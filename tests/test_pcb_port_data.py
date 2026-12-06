"""The frozen answers of the database path: complete, unchanged, public."""

import re

from tests.port_data import MANIFEST, RECORDINGS, ROOT, files, manifest_text


def test_the_files_are_the_manifest():
    # An extra, missing or changed file fails. A deliberate change of an
    # answer rewrites MANIFEST in the same commit (README.md).
    assert manifest_text() == MANIFEST.read_text(encoding="utf-8"), (
        "tests/data/port differs from its MANIFEST; after a deliberate change "
        "run python tests/port_data.py --write"
    )


def test_every_case_is_recorded():
    from tests.port_hooks import HOOKS
    from tests.port_jobs import JOBS
    from tests.port_ops import OPS
    from tests.port_puts import PUTS
    from tests.port_reads import DESIGNS
    from tests.port_web import WEB
    from tests.port_writes import WRITES

    cases = {
        "reads": set(DESIGNS),
        "writes": {c.name for c in WRITES},
        "puts": {c.name for c in PUTS},
        "ops": {c.name for c in OPS},
        "jobs": {c.name for c in JOBS},
        "web": {c.name for c in WEB},
        "hooks": {c.name for c in HOOKS},
    }
    assert cases.keys() == RECORDINGS.keys()
    assert {p.name for p in ROOT.iterdir() if p.is_dir()} == set(RECORDINGS)
    for name, expected in cases.items():
        assert {p.name for p in (ROOT / name).iterdir()} == expected, name


#: What a public repository must not hold. The recordings are made from
#: test fixtures; this keeps it so.
_PRIVATE = {
    "home or temporary path": r"/(?:Users|home)/[A-Za-z]|[A-Za-z]:\\\\Users\\\\"
    r"|/private/(?:tmp|var)/|/var/folders/",
    "IPv4 address": r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])",
    "IPv6 address": r"\b(?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{1,4}\b",
    "host name": r"\b[a-z0-9-]+\.(?:local|lan|internal|home|corp|ts\.net)\b(?![.\w])",
    "address of a host": r"\b(?:https?|ssh|ftp)://(?!(?:www\.w3\.org|example\.(?:com|org)"
    r"|localhost|testserver)[/:\"'\s])[^\s\"'<>/]+",
    "database address": r"\b(?:postgres(?:ql)?|mysql|redis)://",
    "token or key": r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "email address": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    "credential": r"(?i)\b(?:password|passwd|api[_-]?key)\s*[=:]\s*\S+",
}


def test_no_private_text():
    found = []
    for rel in files():
        text = (ROOT / rel).read_bytes().decode("utf-8", "replace")
        for what, pattern in _PRIVATE.items():
            match = re.search(pattern, text)
            if match:
                found.append(f"{rel}: {what}: {match.group(0)[:40]!r}")
    assert not found, "\n".join(found)
