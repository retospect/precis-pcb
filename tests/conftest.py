"""PCB test fixtures and suite markers."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

pytest_plugins = ["tests.catalog_rows", "tests.host_fixtures"]

# The pcb tests of the server surface were written against the typed verb
# tools; pin that profile before ``precis.server`` is first imported, as
# precis-mcp's own suite does.
os.environ.setdefault("PRECIS_MCP_PROFILE", "typed")

from precis.config import PrecisConfig
from precis.dispatch import Hub, boot
from precis.hints import HintBus
from precis.runtime import PrecisRuntime
from tests._network import _no_outbound_network  # noqa: F401 (autouse fixture)
from tests._node import require_node  # noqa: F401 (fixture for needs_node)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "allow_network: permit outbound Python sockets for an integration "
        "test; prefer injected transports.",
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
    for item in items:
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
def _gate_preflight_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs without the gate images or docker."""
    monkeypatch.setenv("PRECIS_GATE_PREFLIGHT", "off")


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
