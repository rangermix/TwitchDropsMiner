"""Utility modules for TwitchDropsMiner."""

from __future__ import annotations

# Async helpers
from .async_helpers import (
    AwaitableValue,
    first_to_complete,
    format_traceback,
    invalidate_cache,
    task_wrapper,
)

# Backoff
from .backoff import ExponentialBackoff

# Drop ignore policy
from .drop_ignore_policy import (
    DropIgnoreEvaluation,
    DropIgnorePolicy,
    DropIgnoreReason,
)

# JSON utilities
from .json_utils import (
    SERIALIZE_ENV,
    isonow,
    json_load,
    json_minify,
    json_save,
    merge_json,
)

# Proxy routing
from .proxy import proxy_connector, request_proxy, socks_proxy

# Rate limiting
from .rate_limiter import RateLimiter

# Schedule helpers
from .schedule import parse_minutes, window_status

# String utilities
from .string_utils import (
    CHARS_ASCII,
    CHARS_HEX_LOWER,
    CHARS_HEX_UPPER,
    PASSWORD_MASK,
    chunk,
    create_nonce,
    deduplicate,
    mask_url_password,
)


__all__ = [
    # String utilities
    "CHARS_ASCII",
    "CHARS_HEX_LOWER",
    "CHARS_HEX_UPPER",
    "PASSWORD_MASK",
    "create_nonce",
    "chunk",
    "deduplicate",
    "mask_url_password",
    # JSON utilities
    "json_minify",
    "isonow",
    "json_load",
    "json_save",
    "merge_json",
    "SERIALIZE_ENV",
    # Async helpers
    "first_to_complete",
    "format_traceback",
    "task_wrapper",
    "invalidate_cache",
    "AwaitableValue",
    # Proxy routing
    "proxy_connector",
    "request_proxy",
    "socks_proxy",
    # Rate limiting
    "RateLimiter",
    # Schedule helpers
    "parse_minutes",
    "window_status",
    # Backoff
    "ExponentialBackoff",
    # Drop ignore policy
    "DropIgnoreEvaluation",
    "DropIgnorePolicy",
    "DropIgnoreReason",
]
