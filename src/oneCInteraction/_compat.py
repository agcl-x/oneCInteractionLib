"""Compatibility layer between the legacy API (returns None / [] / "" / False on failure) and the
strict API (raises OneCError subclasses).

1.6.x: `Connection(legacy_errors=True)` is the default, so the old managers keep returning their empty
values. Every such fallback logs the error and emits a DeprecationWarning, because 2.0 flips the default
and the same call will raise. Pass `legacy_errors=False` to get the 2.0 behaviour today.
"""
import functools
import warnings

from .errors import OneCError
from .log import log_sys


class ReadOnlyWarning(FutureWarning):
    """A legacy write method was called on a read_only connection. 1.6 still writes; 2.0 raises ReadOnlyError."""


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
                    f"{type(e).__name__} ({e}). In oneCInteraction 2.0 it raises; pass "
                    f"Connection(..., legacy_errors=False) to switch now.",
                    DeprecationWarning, stacklevel=2)
                return empty_factory()
        wrapper.__legacy_empty__ = empty_factory
        return wrapper
    return deco
