"""Inventory the database calls in src/precis_pcb without loading the package.

Count calls to .pcb_* on any receiver, and calls whose immediate receiver
is a name or attribute ending in "store", including ctx.store and self._store.
Calls on store.chunks or store.pool have a different immediate receiver.
Skip store_ops.py (the implementation) and the four document-side modules.
Handler reachability follows calls on self and the handler returned by _read_target.

The following apparent store calls are functions on imported modules:

* bom_nudge.pcb_footer formats a BOM hint and pcb_jlc_order.pcb_param builds
  an order parameter.
* pcb_session_store.load_snapshot assembles a snapshot using a store argument.
* _runstore.footprint_shas, _runstore.manifest, _runstore.manifest_parts,
  _runstore.manifest_run_hash, _runstore.run_files, _runstore.shove_row and
  _runstore.write_run build or write placement run artifacts.

No store calls are added by hand.

An operation of the handler is marked true when design_ops.OPS has one of
that name or design_ops.run dispatches it to undo. "check" is marked true as well: design_ops.apply runs it apart
from the table. The views are listed and not yet marked: the handler picks
a view inside get, so the source does not say which store methods one view
reaches.
"""

import argparse
import ast
import json
from pathlib import Path

_EXCLUDED = {
    "store_ops.py",
    "design_reader.py",
    "docstore.py",
    "design_files.py",
    "design_ops.py",
}
_MODULE_CALLS = {
    ("bom_nudge", "pcb_footer"),
    ("pcb_jlc_order", "pcb_param"),
    ("pcb_session_store", "load_snapshot"),
    ("_runstore", "footprint_shas"),
    ("_runstore", "manifest"),
    ("_runstore", "manifest_parts"),
    ("_runstore", "manifest_run_hash"),
    ("_runstore", "run_files"),
    ("_runstore", "shove_row"),
    ("_runstore", "write_run"),
}
_VERBS = {"put", "get", "delete", "link", "search"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def inventory(root: Path) -> dict:
    """Return the port inventory for a repository root."""
    src = Path(root) / "src" / "precis_pcb"

    def parse(path: Path) -> ast.Module:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def class_methods(tree: ast.Module, name: str) -> dict:
        cls = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name
        )
        return {n.name: n for n in cls.body if isinstance(n, _FUNCTIONS)}

    def calls(tree: ast.AST):
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                yield node.func

    def store_call(call: ast.Attribute) -> bool:
        receiver = call.value
        if isinstance(receiver, ast.Name):
            name = receiver.id
            if (name, call.attr) in _MODULE_CALLS:
                return False
        elif isinstance(receiver, ast.Attribute):
            name = receiver.attr
        else:
            name = ""
        return call.attr.startswith("pcb_") or name.endswith("store")

    handler = parse(src / "handler.py")
    callers: dict[str, set[str]] = {}
    for path in sorted(src.rglob("*.py")):
        module = path.relative_to(src).as_posix()
        if module in _EXCLUDED:
            continue
        tree = handler if module == "handler.py" else parse(path)
        for call in calls(tree):
            if store_call(call):
                callers.setdefault(call.attr, set()).add(module)

    methods = class_methods(handler, "PcbHandler")
    direct: dict[str, set[str]] = {}
    helpers: dict[str, set[str]] = {}
    for name, method in methods.items():
        direct[name] = set()
        helpers[name] = set()
        receivers = {"self"}
        # _read_target returns (handler, ref). Calls on that handler still
        # reach PcbHandler methods on the database path.
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "_read_target"
                and isinstance(pair := node.targets[0], ast.Tuple)
                and isinstance(receiver := pair.elts[0], ast.Name)
            ):
                receivers.add(receiver.id)
        for call in calls(method):
            if store_call(call):
                direct[name].add(call.attr)
            if (
                isinstance(call.value, ast.Name)
                and call.value.id in receivers
                and call.attr in methods
            ):
                helpers[name].add(call.attr)

    handler_methods = {}
    for entry in sorted(methods):
        if entry not in _VERBS and not entry.startswith("_op_"):
            continue
        reached = set()
        visited = set()
        pending = [entry]
        while pending:
            name = pending.pop()
            if name in visited:
                continue
            visited.add(name)
            reached.update(direct[name])
            pending.extend(helpers[name] - visited)
        handler_methods[entry] = sorted(reached)

    def assignments(tree: ast.Module) -> dict[str, ast.expr]:
        bindings = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = node.value
        return bindings

    tuples = assignments(handler)

    def tuple_names(name: str) -> list[str]:
        values = []
        items = tuples[name]
        if not isinstance(items, ast.Tuple):
            raise ValueError(f"Expected a tuple for {name}")
        for item in items.elts:
            if isinstance(item, ast.Starred) and isinstance(item.value, ast.Name):
                values.extend(tuple_names(item.value.id))
            else:
                values.append(ast.literal_eval(item))
        return values

    ops = tuple_names("_OPS")
    if len(ops) != len(set(ops)):
        raise ValueError("Duplicate operation in the handler's _OPS")

    design_ops = parse(src / "design_ops.py")
    apply = next(
        n
        for n in design_ops.body
        if isinstance(n, ast.FunctionDef) and n.name == "apply"
    )
    # apply admits OP_NAMES, then runs check in its own branch.
    bindings = assignments(design_ops)
    admitted = bindings["OP_NAMES"]
    check_listed = isinstance(admitted, ast.Tuple) and any(
        isinstance(item, ast.Constant) and item.value == "check"
        for item in admitted.elts
    )
    check_branch = any(
        isinstance(node, ast.IfExp)
        and ast.unparse(node.test) == "op == 'check'"
        and isinstance(node.body, ast.Call)
        and isinstance(node.body.func, ast.Name)
        and node.body.func.id == "_op_check"
        for node in ast.walk(apply)
    )
    document_table = bindings.get("OPS")
    if not isinstance(document_table, ast.Dict):
        raise ValueError("Expected the dictionary design_ops.OPS")
    keys = {ast.literal_eval(key) for key in document_table.keys}
    coverage = {name: name in keys for name in sorted(ops)}
    if check_listed and check_branch and "check" in coverage:
        coverage["check"] = True

    run = next(
        n for n in design_ops.body if isinstance(n, ast.FunctionDef) and n.name == "run"
    )
    if "undo" in coverage:
        coverage["undo"] = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "undo"
            for n in ast.walk(run)
        )

    reader = class_methods(parse(src / "design_reader.py"), "DesignReader")
    return {
        "store_methods": {name: sorted(callers[name]) for name in sorted(callers)},
        "handler_methods": handler_methods,
        "ops": coverage,
        "views": sorted(tuple_names("_VIEWS")),
        "reader_methods": sorted(name for name in reader if not name.startswith("_")),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--write", action="store_true", help="refresh port_inventory.json"
    )
    args = parser.parse_args()
    script = Path(__file__).resolve()
    data = inventory(script.parents[1])
    if args.write:
        script.with_suffix(".json").write_text(
            json.dumps(data, sort_keys=True, indent=1) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    else:
        modules = set().union(*data["store_methods"].values())
        print(
            f"Store methods: {len(data['store_methods'])} across {len(modules)} calling modules"
        )
        print(f"Handler methods: {len(data['handler_methods'])}")
        coverage = list(data["ops"].values())
        print(
            f"Handler operations: {len(coverage)} "
            f"({coverage.count(True)} on documents, "
            f"{coverage.count(False)} on the database alone)"
        )
        print(f"Handler views: {len(data['views'])}")
        print(f"Public DesignReader methods: {len(data['reader_methods'])}")
