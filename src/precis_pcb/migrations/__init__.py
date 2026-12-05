"""Migration root of the ``precis_pcb`` ledger namespace.

precis-mcp's migrator resolves the ``precis.migrations`` entry point
(``precis_pcb = "precis_pcb.migrations"``) to this package's directory and
applies the ``NNNN_name.sql`` files in it, forward-only, under the namespace
``precis_pcb``.

There are none yet. The fifteen migrations that created the ``pcb_*`` tables
were applied while the kind was part of precis-mcp; they are sealed and stay
in its ``src/precis/migrations``. The first schema change made here is
``0001_<name>.sql`` in this directory.
"""
