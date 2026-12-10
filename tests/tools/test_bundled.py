"""Libraries imported from a bundle's folder, or taken from another bundle beside it that loaded them first."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from showrunner.tools.bundled import BundledError, import_from


@pytest.fixture(autouse=True)
def path_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))


def module_in(folder: Path, version: str = "1.0") -> Any:
    return SimpleNamespace(__file__=str(folder / "lib" / "__init__.py"), __version__=version)


def test_a_library_is_imported_from_the_bundle_first_on_the_path(tmp_path: Path) -> None:
    own = tmp_path / "meaning"
    found = import_from("lib", own, "1.0", lambda name: module_in(own), {})
    assert found.__file__.startswith(str(own))
    assert sys.path[0] == str(own)


def test_one_loaded_by_another_bundle_is_taken_where_it_is_the_pinned_version(tmp_path: Path) -> None:
    other = module_in(tmp_path / "silero")
    taken = import_from("lib", tmp_path / "meaning", "1.0", lambda name: pytest.fail("imported again"), {"lib": other})
    assert taken is other
    with pytest.raises(BundledError, match="another lib is loaded"):
        import_from("lib", tmp_path / "meaning", "2.0", lambda name: other, {"lib": other})


def test_one_from_outside_the_tools_folder_or_one_that_fails_is_refused(tmp_path: Path) -> None:
    outside = module_in(tmp_path.parent / "site-packages")
    with pytest.raises(BundledError, match="another lib is loaded"):
        import_from("lib", tmp_path / "meaning", "1.0", lambda name: outside, {"lib": outside})

    def broken(name: str) -> Any:
        raise OSError("DLL load failed")

    with pytest.raises(BundledError, match="lib does not load: DLL load failed"):
        import_from("lib", tmp_path / "meaning", "1.0", broken, {})
