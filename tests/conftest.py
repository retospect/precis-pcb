"""Test configuration of precis-pcb.

The database fixtures (``store``, ``hub``, ``hub_no_embedder``,
``runtime_with_store``, ``fresh_db``) and the environment pins come from the
pytest plugin precis ships, ``precis.testing``. It reads
``PRECIS_TEST_PG_URL`` (a database whose name starts with ``precis_test``).
Run the suite with ``scripts/test``.

The rest of this file is what the tests relied on in precis-mcp's own
``tests/conftest.py`` when they lived there: the markers, the autouse resets
and the stateless fixtures. The helper modules next to it (``_timing``,
``_script``, ``_canon``, ``_refs``, ``_fakes``, ``_network``, ``_node``,
``hintcheck``, ``workers/_helpers``, ``workspaces/_script`` and
``precis_web/conftest``) are copies of precis-mcp's.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

pytest_plugins = ["precis.testing", "tests.host_fixtures"]

# The pcb tests of the server surface were written against the typed verb
# tools; pin that profile before ``precis.server`` is first imported, as
# precis-mcp's own suite does.
os.environ.setdefault("PRECIS_MCP_PROFILE", "typed")

# The pcb_* store operations: attached to ``precis.store.Store`` on import.
import precis_pcb.plugin  # noqa: F401
from precis.config import PrecisConfig
from precis.dispatch import Hub, boot
from precis.hints import HintBus
from precis.runtime import PrecisRuntime
from precis.testing.db import (  # noqa: F401
    MIGRATIONS_DIR,
    PG_TEST_DSN,
    _active_dsn,
    chunk_handle,
    denonce,
    id_of,
    record_handle,
    unframe,
)
from tests._network import _no_outbound_network  # noqa: F401 (autouse fixture)
from tests._node import require_node  # noqa: F401 (fixture for needs_node)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "db_only(reason): behaviour requires the database path"
    )
    config.addinivalue_line(
        "markers",
        "allow_network: permit outbound Python sockets for an integration "
        "test; prefer injected transports.",
    )
    config.addinivalue_line(
        "markers",
        "db: the test needs a reachable PostgreSQL server at "
        "PRECIS_TEST_PG_URL. Set by itself on every test that uses a "
        "database fixture.",
    )
    config.addinivalue_line(
        "markers",
        "slow: heavy compute or end-to-end test (10 s and more). "
        "`scripts/test --fast` deselects it.",
    )
    config.addinivalue_line(
        "markers",
        "nightly: too heavy for a gate (30 s and more in CI). Tagged `slow` "
        "as well, so `-m 'not slow'` skips it.",
    )
    config.addinivalue_line(
        "markers",
        "no_cov: cannot run under a coverage tracer (a throughput assert the "
        "tracer inflates, or a native crash that takes the worker down).",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Tag every test that uses a database fixture ``db`` and every
    ``nightly`` test ``slow``."""
    db_fixtures = {
        "store",
        "hub",
        "hub_no_embedder",
        "runtime_with_store",
        "fresh_db",
    }
    for item in items:
        if db_fixtures.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.db)
        if item.get_closest_marker("nightly") is not None:
            item.add_marker(pytest.mark.slow)


@pytest.fixture(autouse=True)
def _reset_connection_scope() -> Iterator[None]:
    """Undo any read-scope signal a test leaves behind: the scope is
    process-global state, and a leak would scope every later test on the
    same xdist worker ``read``."""
    yield
    import precis.runtime.scope as _scope

    os.environ.pop(_scope.SERVE_READ_ONLY_ENV, None)
    _scope._serve_read_only = False
    _scope._boot_read_only = False


@pytest.fixture(autouse=True)
def _claim_any_job_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """The claim SQL leaves rows of a job type with no installed spec alone;
    tests queue invented types, so the suite lifts that restriction."""
    from precis.workers.executors import _common

    monkeypatch.setattr(_common, "installed_job_types", lambda: None)


@pytest.fixture(autouse=True)
def _gate_preflight_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs without the gate images or docker."""
    monkeypatch.setenv("PRECIS_GATE_PREFLIGHT", "off")


@pytest.fixture(autouse=True)
def _reset_bg_share_ticks() -> Iterator[None]:
    """Zero the per-process background-share tick so a claim test never
    lands on the reserved pick by accumulated count."""
    from precis.workers.executors import _common

    _common._bg_share_ticks.clear()
    yield


@pytest.fixture(autouse=True)
def _reset_design_tree_caches() -> Iterator[None]:
    """Clear ``design_tree``'s cached export reads around each test."""
    from precis import design_tree

    load_export, leaf_ids = design_tree.load_export, design_tree.leaf_ids
    load_export.cache_clear()
    leaf_ids.cache_clear()
    yield
    load_export.cache_clear()
    leaf_ids.cache_clear()


@pytest.fixture
def hints() -> HintBus:
    """Standalone HintBus for tests that exercise it directly."""
    return HintBus()


@pytest.fixture
def hub_stateless() -> Hub:
    """A hub with no store."""
    return boot(store=None)


@pytest.fixture
def runtime_stateless(hub_stateless: Hub) -> PrecisRuntime:
    """A runtime with no store."""
    return PrecisRuntime(config=PrecisConfig(), hub=hub_stateless)


@pytest.fixture
def registry(hub_stateless: Hub) -> Hub:
    return hub_stateless


@pytest.fixture
def runtime(runtime_stateless: PrecisRuntime) -> PrecisRuntime:
    return runtime_stateless
