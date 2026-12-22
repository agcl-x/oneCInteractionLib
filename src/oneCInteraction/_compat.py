"""Transition layer between the 1.x API (returns None / [] / "" / False on failure) and the strict API
(raises OneCError subclasses).

2.0: managers raise by default. `Connection(legacy_errors=True)` restores the 1.x empty return values, logs the
error and emits a DeprecationWarning for every fallback. The switch is removed in 3.0.
"""
import functools
import warnings

from .errors import OneCError
from .log import log_sys


class ReadOnlyWarning(FutureWarning):
    """Kept for import compatibility with 1.6 (no longer emitted: 2.0 raises ReadOnlyError instead)."""


def legacy_result(empty_factory):
    """Decorator for legacy public manager methods.

    The wrapped body raises OneCError / NotFoundError / ValidationError. In legacy mode the error is logged,
    a DeprecationWarning is emitted and `empty_factory()` is returned, exactly like the pre-1.6 code did."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            try:
                return fn(self, *args, **kwargs)
            except OneCError as e:
                c_conn = getattr(self, "c_connection", None)
                if not getattr(c_conn, "legacy_errors", False):
                    raise
                log_sys(f"{type(self).__name__}.{fn.__name__}: {e}", 1)
                warnings.warn(
                    f"{type(self).__name__}.{fn.__name__} returned an empty value instead of raising "
                    f"{type(e).__name__} ({e}) because Connection(legacy_errors=True). The switch is removed "
                    f"in oneCInteraction 3.0: handle NotFoundError / ValidationError / OneCError instead.",
                    DeprecationWarning, stacklevel=2)
                return empty_factory()
        wrapper.__legacy_empty__ = empty_factory
        return wrapper
    return deco
