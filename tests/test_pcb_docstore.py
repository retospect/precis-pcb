"""The document store is the package `mcp-dispatch-store`; its contract
test holds both stores this package uses to the interface."""

from itertools import count

import mcp_dispatch_store
from mcp_dispatch_store import DirectoryStore, MemoryStore
from mcp_dispatch_store.testing import check_store


def test_memory_store_keeps_the_contract():
    check_store(MemoryStore, mcp_dispatch_store)


def test_directory_store_keeps_the_contract(tmp_path):
    fresh = count(1)
    check_store(
        lambda: DirectoryStore(tmp_path / str(next(fresh)), create=True),
        mcp_dispatch_store,
    )
