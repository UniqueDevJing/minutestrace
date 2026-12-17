"""The one validated Settings instance shared by the whole process.

config.get_settings() builds and validates a fresh object on every call,
which is what long-running workers want.  Request-path code, by contrast,
must all agree on the same values -- and tests must be able to patch them
in one place -- so the layers import this instance instead."""
from __future__ import annotations

from .config import get_settings

settings = get_settings()

__all__ = ["settings"]
