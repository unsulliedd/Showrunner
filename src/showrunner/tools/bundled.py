"""Python libraries that come inside the app's own downloads (bundles) rather than its environment, imported from the
bundle's folder.

A compiled library imports itself by its own name, so a process holds one copy. Two bundles may carry the same pinned
library (onnxruntime, for Silero and for the meaning model): the first to load it imports its own copy, and the other
takes the one already loaded, as long as it came from a bundle beside its own and is the version both pin.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

# The onnxruntime every bundle pins; the wheels themselves are in `dependencies.specs`.
ONNXRUNTIME = "onnxruntime"
ONNXRUNTIME_VERSION = "1.32.0"


class BundledError(Exception):
    """A library of a bundle could not be imported from it."""


def import_from(
    name: str,
    folder: Path,
    version: str,
    importer: Callable[[str], Any] = importlib.import_module,
    modules: Mapping[str, ModuleType] = sys.modules,
) -> Any:
    """`name` imported from the bundle in `folder`, or the copy already loaded from another bundle in the same tools
    folder where it is `version`. Raises `BundledError` with the reason otherwise."""
    loaded: Any = modules.get(name)
    if loaded is None:
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        try:
            loaded = importer(name)
        except Exception as error:  # a broken native library raises more than ImportError
            raise BundledError(f"{name} does not load: {error}") from error
    where = Path(getattr(loaded, "__file__", "") or "")
    if where.is_relative_to(folder):
        return loaded
    if where.is_relative_to(folder.parent) and getattr(loaded, "__version__", None) == version:
        return loaded
    raise BundledError(f"another {name} is loaded, from {where.parent}")
