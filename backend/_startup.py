"""Bound one-time CPython collection work during synchronous startup imports."""

import gc
import sys
import threading
from contextlib import contextmanager


@contextmanager
def dependency_imports():
    """Avoid scanning the growing model registry on every import burst.

    CPython's cyclic collector remains enabled. Only batch allocations during
    the main thread's initial dependency imports, before serving requests.
    Respect host settings, including changes made by an imported module.
    """
    default = (700, 10, 10)
    if (
        sys.implementation.name != "cpython"
        or threading.current_thread() is not threading.main_thread()
        or not gc.isenabled()
        or gc.get_threshold() != default
    ):
        yield
        return
    # A larger nursery cuts repeated scans of long-lived schema objects.
    # The older generations retain the interpreter's normal thresholds.
    during_import = (default[0] * 10, *default[1:])
    gc.set_threshold(*during_import)
    try:
        yield
    finally:
        if gc.get_threshold() == during_import:
            gc.set_threshold(*default)
