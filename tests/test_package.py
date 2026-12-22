import ast
import importlib
from importlib.util import resolve_name
from pathlib import Path

import pytest

import showrunner

LAYERS = ["core", "tools", "stages", "app", "ui", "cli"]


@pytest.mark.parametrize("layer", LAYERS)
def test_layer_imports_with_docstring(layer: str) -> None:
    module = importlib.import_module(f"showrunner.{layer}")
    assert module.__doc__


# The window and the command line share the top: neither imports the other.
RANK = {"core": 0, "tools": 1, "stages": 2, "app": 3, "ui": 4, "cli": 4}


def _upward_imports(source: str, package: str) -> list[str]:
    """The modules `source`, a file of `package`, imports from a layer that is not below its own."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            names += [f"{module}.{alias.name}" for alias in node.names]
    own = package.split(".")[1]
    found = []
    for name in names:
        root, _, rest = name.partition(".")
        layer = rest.split(".")[0]
        if root == "showrunner" and layer in RANK and layer != own and RANK[layer] >= RANK[own]:
            found.append(name)
    return found


@pytest.mark.parametrize("layer", LAYERS)
def test_a_layer_imports_only_from_the_layers_below_it(layer: str) -> None:
    root = Path(showrunner.__file__).parent
    files = sorted((root / layer).rglob("*.py"))
    assert files
    found = {}
    for path in files:
        package = ".".join(("showrunner", *path.parent.relative_to(root).parts))
        if upward := _upward_imports(path.read_text(encoding="utf-8"), package):
            found[path.relative_to(root).as_posix()] = upward
    assert found == {}


@pytest.mark.parametrize(
    ("source", "package"),
    [
        ("from showrunner.app import jobs", "showrunner.core"),
        ("from showrunner import ui", "showrunner.app.jobs"),
        ("import showrunner.stages.mux", "showrunner.tools"),
        ("from ...ui import theme", "showrunner.app.jobs"),
        ("from showrunner.ui import app", "showrunner.cli"),
    ],
)
def test_an_import_from_a_layer_above_is_found(source: str, package: str) -> None:
    assert _upward_imports(source, package)


def test_version_is_set() -> None:
    assert showrunner.__version__
