"""Share metadata requests within the current catalogue build."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps


_active_cache = ContextVar("catalogue_lookup_cache", default=None)


@contextmanager
def build_cache():
    token = _active_cache.set({})
    try:
        yield
    finally:
        _active_cache.reset(token)


def cached_lookup(lookup):
    """Cache a lookup with immutable positional arguments for this build only."""
    @wraps(lookup)
    def cached(*args):
        cache = _active_cache.get()
        if cache is None:
            return lookup(*args)
        key = (lookup, args)
        if key not in cache:
            cache[key] = lookup(*args)
        return cache[key]
    return cached
