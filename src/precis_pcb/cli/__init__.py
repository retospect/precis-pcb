"""The ``precis`` subcommands this package adds: ``precis pcb`` and
``precis door``.

The ``precis.cli`` entry point resolves to :data:`COMMANDS`. Each row names
its module as a string; precis imports that module only when the command (or
its ``--help``) is asked for, so importing this package costs nothing. Each
``help`` equals the ``help=`` the module passes to ``add_parser``
(``tests/test_plugin_registration.py`` compares them).
"""

from __future__ import annotations

from precis.cli.registry import Command

COMMANDS: tuple[Command, ...] = (
    Command("pcb", "precis_pcb.cli.pcb", "PCB board import and catalog maintenance."),
    Command(
        "door",
        "precis_pcb.cli.door",
        "Upload a file through a signed precis_web door (pcb batch JSON).",
    ),
)

__all__ = ["COMMANDS"]
