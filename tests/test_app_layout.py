"""The shape docs/CODING_STANDARDS.md describes, held in place: endpoints live in routers, routers share through deps.

Splitting one 1,100-line module into routers is only worth it if it stays split. Each rule here is one a quiet edit
would otherwise break: an endpoint added back to main, a router reaching into another, a second copy of the rate
limits, or a router whose SQL the checker never reads.
"""
import ast
import importlib
import pkgutil
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "api" / "app"


def router_names() -> list[str]:
    import app.routers as pkg
    return sorted(m.name for m in pkgutil.iter_modules(pkg.__path__))


def test_main_holds_start_up_and_middleware_and_no_endpoint():
    src = (APP / "main.py").read_text(encoding="utf-8")
    assert not re.search(r"^@app\.(get|post|put|delete|patch)\(", src, re.M)
    assert "app.include_router(" in src


def test_every_router_module_is_registered_once():
    from app import routers
    mods = [importlib.import_module(f"app.routers.{n}") for n in router_names()]
    assert mods and all(hasattr(m, "router") for m in mods)
    assert sorted(id(r) for r in routers.ROUTERS) == sorted(id(m.router) for m in mods)


def test_a_router_imports_neither_main_nor_another_router():
    names = set(router_names())
    for n in names:
        tree = ast.parse((APP / "routers" / f"{n}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not (node.level == 2 and mod == "main"), n                       # from ..main import
                assert not (node.level == 2 and not mod and any(a.name == "main" for a in node.names)), n      # from .. import main
                assert not (node.level == 1 and (mod in names or any(a.name in names for a in node.names))), n  # from .other import / from . import other
            elif isinstance(node, ast.Import):
                assert not any(a.name.startswith(("app.main", "app.routers")) for a in node.names), n


def test_the_brakes_on_public_route_searches_exist_once():
    from app import deps
    from app.routers import packs, trips
    assert packs._public_compute is deps._public_compute and trips._public_compute is deps._public_compute
    for mod in (packs, trips):
        assert not hasattr(mod, "_PUBLIC_RATE") and not hasattr(mod, "_COMPUTE")          # read through deps, never copied


def test_the_sql_checker_reads_every_router():
    checker = (ROOT / "scripts" / "check_sql.py").read_text(encoding="utf-8")
    for n in router_names():
        assert f"routers.{n}" in checker, f"scripts/check_sql.py does not scan app/routers/{n}.py"


def test_every_relative_import_in_a_router_resolves_even_one_written_inside_a_function():
    """`from .channels import reports` inside a handler meant app/channels before the split and app/routers/channels
    after it. Nothing fails until that handler runs, so walk every import, at any depth, and resolve it."""
    for path in [APP / "deps.py", *sorted((APP / "routers").glob("*.py"))]:
        package = "app.routers" if path.parent.name == "routers" else "app"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom) or node.level == 0:
                continue
            base = importlib.import_module("." * node.level + (node.module or ""), package) if node.module else importlib.import_module(package.rsplit(".", node.level - 1)[0] if node.level > 1 else package)
            for a in node.names:
                if not hasattr(base, a.name):
                    importlib.import_module(f"{base.__name__}.{a.name}")          # a submodule not yet loaded; raises if absent
