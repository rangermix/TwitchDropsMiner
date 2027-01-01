"""
GraphQL client for Twitch GQL API.

Handles GraphQL requests with rate limiting, error handling, and retry logic.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import chain
from typing import TYPE_CHECKING, overload

import aiohttp

from src.config.constants import GQLOperation, GQLRawQuery, gql_dispatch_guard
from src.exceptions import GQLException, GQLServerError
from src.utils import ExponentialBackoff, RateLimiter


if TYPE_CHECKING:
    from collections.abc import Iterator

    from src.api.http_client import HTTPClient
    from src.auth import _AuthState
    from src.config import ClientInfo, GQLRequest, JsonType


logger = logging.getLogger("TwitchDrops")
gql_logger = logging.getLogger("TwitchDrops.gql")

# top-level GQL error messages of a request that timed out or failed inside Twitch; retried for reads
TIMEOUT_ERRORS = ("service timeout", "service unavailable", "context deadline exceeded")
# the server-side errors after which a mutation may have run
SERVER_ERRORS = ("service error", "server error", "internal server error", *TIMEOUT_ERRORS)
_private_discovery = ContextVar("private_gql_discovery", default=False)


@contextmanager
def private_gql_discovery() -> Iterator[None]:
    """Suppress raw GraphQL logging for an account-specific discovery task and its children."""
    token = _private_discovery.set(True)
    try:
        yield
    finally:
        _private_discovery.reset(token)


class GQLClient:
    """
    GraphQL client for Twitch GQL API.

    This client provides:
    - Rate-limited GraphQL requests to prevent API bans
    - Automatic retry with exponential backoff on errors
    - Error handling for various GQL error types
    - Support for batched requests
    - Data merging utilities for campaign data
    """

    def __init__(
        self,
        http_client: HTTPClient,
        auth_state: _AuthState,
        client_type: ClientInfo,
    ):
        """
        Initialize the GraphQL client.

        Parameters
        ----------
        http_client : HTTPClient
            The HTTP client for making requests
        auth_state : _AuthState
            Authentication state manager
        client_type : ClientInfo
            Client type information (User-Agent, Client-ID, etc.)
        """
        self.http_client = http_client
        self._auth_state = auth_state
        self._client_type = client_type
        # NOTE: GQL is volatile and breaks everything if rate limited.
        # Do not modify these safe defaults.
        self._qgl_limiter = RateLimiter(capacity=5, window=1)

    @overload
    async def request(self, ops: GQLRequest) -> JsonType: ...

    @overload
    async def request(self, ops: list[GQLRequest]) -> list[JsonType]: ...

    async def request(self, ops: GQLRequest | list[GQLRequest]) -> JsonType | list[JsonType]:
        """
        Execute one or more GraphQL operations.

        Parameters
        ----------
        ops : GQLRequest | list[GQLRequest]
            Single operation or list of operations to execute

        Returns
        -------
        JsonType | list[JsonType]
            Response data for the operation(s)

        Raises
        ------
        GQLException
            If the GQL API returns an error that can't be handled
        RuntimeError
            If the retry loop is broken unexpectedly
        """
        single_attempt = any(
            isinstance(op, (GQLOperation, GQLRawQuery)) and op.single_attempt
            for op in (ops if isinstance(ops, list) else [ops])
        )
        check_dispatch = gql_dispatch_guard(ops)
        private = _private_discovery.get() or single_attempt
        if not private:
            gql_logger.debug("GQL Request: %s", ops)
        backoff = ExponentialBackoff(maximum=60)
        # Only these idempotent reads share the larger, bounded retry budget.
        inventory_read = all(
            isinstance(op, GQLOperation)
            and op["operationName"] in ("Inventory", "ViewerDropsDashboard", "DropCampaignDetails")
            for op in (ops if isinstance(ops, list) else [ops])
        )
        retries_left = 3 if inventory_read else 1

        for delay in backoff:
            async with self._qgl_limiter:
                auth_state = await self._auth_state.validate()
                if check_dispatch is not None:
                    check_dispatch()
                response_json: JsonType | list[JsonType]
                if auth_state.browser_active is True:
                    browser = auth_state._twitch._browser
                    assert browser is not None
                    if single_attempt:
                        response_json = await browser.gql(ops, single_attempt=True)
                    else:
                        response_json = await browser.gql(ops)
                else:
                    async with self.http_client.request(
                        "POST",
                        "https://gql.twitch.tv/gql",
                        json=ops,
                        single_attempt=single_attempt,
                        check_dispatch=check_dispatch,
                        headers=auth_state.headers(user_agent=self._client_type.USER_AGENT, gql=True),
                    ) as response:
                        try:
                            response_json = await response.json()
                        except (aiohttp.ContentTypeError, ValueError, LookupError, RecursionError):
                            # An HTML error page or a cut-off body: a failed request, not a crash.
                            # A mutation sent once may have run: only a plain GQLException is a refusal.
                            raise GQLServerError(f"Unreadable GraphQL response (HTTP {response.status})") from None

            if not private:
                gql_logger.debug("GQL Response: %s", response_json)
            orig_response = response_json

            # Normalize to list for unified error handling
            response_list = response_json if isinstance(response_json, list) else [response_json]

            if single_attempt:
                unconfirmed = [row for row in response_list
                               if not isinstance(row, dict) or row.get("errors") or row.get("error")]
                if not unconfirmed:
                    return orig_response
                # GQLException only when every error is a named refusal; a server-side error or
                # one without a readable message may come after the mutation ran
                if all(self._refusal(row) for row in unconfirmed):
                    raise GQLException("Mutation response was not confirmed")
                raise GQLServerError("Mutation response was not confirmed")

            force_retry: bool = False
            for response_json in response_list:
                # GQL error handling
                if not isinstance(response_json, dict):
                    raise GQLException("Invalid GraphQL response")
                if "errors" in response_json:
                    if not isinstance(response_json["errors"], list):
                        raise GQLException("Invalid GraphQL errors")
                    for error_dict in response_json["errors"]:
                        if isinstance(error_dict, dict) and "message" in error_dict:
                            if retries_left > 0 and error_dict["message"] in (
                                "service error",
                                "PersistedQueryNotFound",
                            ):
                                if private:
                                    logger.debug("Retrying account-specific discovery request")
                                else:
                                    logger.error("Retrying a %s", error_dict["message"])
                                retries_left -= 1
                                if delay < 5:
                                    # Overwrite delay if too short
                                    delay = 5
                                force_retry = True
                                break
                            elif error_dict["message"] == "server error":
                                if inventory_read:
                                    raise GQLException("Incomplete inventory response")
                                # Nullify the key only when the partial reply has a usable path.
                                path = error_dict.get("path")
                                if not isinstance(path, list) or not path:
                                    raise GQLException("Missing GraphQL error path")
                                try:
                                    data_dict = response_json["data"]
                                    for key in path[:-1]:
                                        data_dict = data_dict[key]
                                    data_dict[path[-1]] = None
                                except (KeyError, TypeError, IndexError):
                                    raise GQLException("Invalid GraphQL error path") from None
                                break
                            elif error_dict["message"] in TIMEOUT_ERRORS:
                                if inventory_read:
                                    # Recover brief timeouts in place; return longer outages
                                    # to the maintenance timer instead of blocking selection.
                                    if not retries_left:
                                        raise GQLException("Inventory service unavailable")
                                    retries_left -= 1
                                force_retry = True
                                break
                    else:
                        raise GQLException(str(response_json["errors"]))
                # Other error handling
                elif "error" in response_json:
                    raise GQLException(f"{response_json['error']}: {response_json.get('message', '')}")

                if force_retry:
                    break
            else:
                return orig_response

            await asyncio.sleep(delay)

        raise RuntimeError("Retry loop was broken")

    @staticmethod
    def _refusal(row: object) -> bool:
        """True for an error row in which Twitch named its refusal: an `error` string (an HTTP-style
        status such as Unauthorized, below 500), or `errors` whose messages are all non-empty; none of
        them in SERVER_ERRORS (compared without case and outer spaces)."""
        if not isinstance(row, dict):
            return False
        errors = row.get("errors")
        if not errors:
            error, status = row.get("error"), row.get("status")
            if not isinstance(error, str) or not error.strip():
                return False
            return not (type(status) is int and status >= 500) and error.strip().lower() not in SERVER_ERRORS
        if not isinstance(errors, list):
            return False
        messages = [error.get("message") if isinstance(error, dict) else None for error in errors]
        return all(isinstance(m, str) and m.strip() and m.strip().lower() not in SERVER_ERRORS for m in messages)

    @staticmethod
    def merge_data(primary_data: JsonType, secondary_data: JsonType) -> JsonType:
        """
        Recursively merge two JSON objects, preferring primary data.

        This is used to merge campaign data from inventory and general campaigns endpoints.

        Parameters
        ----------
        primary_data : JsonType
            Primary data source (takes precedence)
        secondary_data : JsonType
            Secondary data source (used when key missing in primary)

        Returns
        -------
        JsonType
            Merged data dictionary

        Raises
        ------
        GQLException
            If data types are inconsistent between sources
        """
        merged = {}
        for key in set(chain(primary_data.keys(), secondary_data.keys())):
            in_primary = key in primary_data
            if in_primary and key in secondary_data:
                vp = primary_data[key]
                vs = secondary_data[key]
                if not isinstance(vp, type(vs)) or not isinstance(vs, type(vp)):
                    raise GQLException("Inconsistent merge data")
                if isinstance(vp, dict):  # Both are dicts
                    merged[key] = GQLClient.merge_data(vp, vs)
                else:
                    # Use primary value
                    merged[key] = vp
            elif in_primary:
                merged[key] = primary_data[key]
            else:  # In secondary only
                merged[key] = secondary_data[key]
        return merged
