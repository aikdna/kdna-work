"""Self-test for the checkout-identity import guard in ``tests/conftest.py``.

The guard exists because the repo venv's editable installs of ``coworker`` /
``kdna`` point at the *main* checkout, so a bare ``pytest`` run inside a linked
worktree used to grade the main checkout's source instead of the worktree's.
These tests pin the two properties that make the guard trustworthy:

1. positive — ``coworker`` and the vendored ``kdna`` SDK resolve under THIS
   checkout's tree, no matter how pytest was started;
2. negative — the guard's checker really rejects a module resolved from a
   foreign tree (so ``KDNWORK_IMPORT_GUARD=assert-only`` is a genuine control,
   not a no-op).
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import types
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_KDNA_WORK_ROOT = _TESTS_DIR.parent  # <checkout>/kdna-work
_CHECKOUT_ROOT = _KDNA_WORK_ROOT.parent  # <checkout>
_KDNA_SDK_ROOT = _CHECKOUT_ROOT / "vendor" / "kdna-python-sdk"


def _load_guard_module() -> types.ModuleType:
    """Load ``tests/conftest.py`` by path, independent of pytest's module naming."""
    spec = importlib.util.spec_from_file_location(
        "_kdna_work_import_guard_under_test", _TESTS_DIR / "conftest.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_coworker_resolves_under_this_checkout() -> None:
    import coworker

    actual = Path(coworker.__file__).resolve()
    assert _KDNA_WORK_ROOT in actual.parents, (
        f"`import coworker` resolved to {actual}, which is outside this checkout "
        f"({_KDNA_WORK_ROOT}). The venv's editable install is shadowing this tree."
    )


def test_kdna_sdk_resolves_under_this_checkout() -> None:
    import kdna

    actual = Path(kdna.__file__).resolve()
    assert _KDNA_SDK_ROOT in actual.parents, (
        f"`import kdna` resolved to {actual}, which is outside this checkout's "
        f"vendored SDK ({_KDNA_SDK_ROOT})."
    )


def test_this_checkout_precedes_any_foreign_coworker_on_sys_path() -> None:
    local_index = sys.path.index(str(_KDNA_WORK_ROOT))
    foreign = [
        (i, entry)
        for i, entry in enumerate(sys.path)
        if entry
        and Path(entry) != _KDNA_WORK_ROOT
        and (Path(entry) / "coworker" / "__init__.py").is_file()
    ]
    assert not foreign or local_index < foreign[0][0], (
        f"a foreign `coworker` package is earlier on sys.path than this checkout's: {foreign}"
    )


def test_guard_checker_accepts_a_local_module() -> None:
    guard = _load_guard_module()
    # Must not raise: `coworker` is already imported from this checkout.
    guard._assert_module_is_local("coworker", _KDNA_WORK_ROOT)


def test_guard_checker_rejects_a_foreign_module() -> None:
    guard = _load_guard_module()
    probe_name = "_kdna_guard_probe_foreign_module"
    probe = types.ModuleType(probe_name)
    probe.__file__ = str(
        Path(tempfile.gettempdir()) / "some-other-checkout" / "kdna-work" / "coworker" / "__init__.py"
    )
    sys.modules[probe_name] = probe
    try:
        with pytest.raises(RuntimeError) as excinfo:
            guard._assert_module_is_local(probe_name, _KDNA_WORK_ROOT)
        message = str(excinfo.value)
        assert "resolved to a DIFFERENT checkout" in message
        assert "some-other-checkout" in message
        assert str(_KDNA_WORK_ROOT) in message
    finally:
        sys.modules.pop(probe_name, None)
