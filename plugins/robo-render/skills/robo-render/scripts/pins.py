"""The format adapters' pinned releases, and the check each adapter makes before it converts.

Another release of an adapter's package can read or mesh the same file differently, so an
adapter converts only on the release it was validated on: anything else is refused with the
command that installs the pinned one.
"""

from __future__ import annotations

import importlib
import importlib.metadata
from typing import Any

from errors import refuse

PINS = {"cadquery-ocp": "8.0.1.1.0", "pycollada": "0.9.3", "usd-core": "26.8"}


def install(package: str) -> str:
    return f"python3 -m pip install '{package}=={PINS[package]}'"


def check_version(package: str, stage: str) -> None:
    """DEPENDENCY_VERSION unless the pinned release of `package` is the one installed."""
    try:
        installed = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        installed = f"a copy not installed as {package}"
    if installed != PINS[package]:
        refuse("DEPENDENCY_VERSION", stage, f"The {stage} converts only with {package}=={PINS[package]}; found {installed}.",
               f"Install exactly: {install(package)}")


def require(module: str, package: str, stage: str) -> Any:
    """Import `module` from the pinned release of `package`: DEPENDENCY_MISSING without it,
    DEPENDENCY_VERSION with another release."""
    try:
        loaded = importlib.import_module(module)
    except ImportError:
        refuse("DEPENDENCY_MISSING", stage, f"The {stage} needs {package}=={PINS[package]}.",
               f"Install it with: {install(package)}")
    check_version(package, stage)
    return loaded
