"""Core constants, enums, and type definitions for Twitch Drops Miner."""

from __future__ import annotations

import logging
import sys
from copy import deepcopy
from datetime import timedelta
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Literal, NewType

from src.exceptions import RequestInvalid


if TYPE_CHECKING:
    from collections import abc  # noqa
    from typing import TypeAlias


# Logging special levels
CALL: int = logging.INFO - 1
logging.addLevelName(CALL, "CALL")

# Logging configuration
LOGGING_LEVELS = {
    0: logging.ERROR,
    1: logging.WARNING,
    2: logging.INFO,
    3: CALL,
    4: logging.DEBUG,
}
FILE_FORMATTER = logging.Formatter(
    "{asctime}:\t{levelname:>7}:\t{filename}:{lineno}:\t{message}",
    style="{",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)

# Type aliases
JsonType = dict[str, Any]
URLType = NewType("URLType", str)
TopicProcess: TypeAlias = "abc.Callable[[int, JsonType], Any]"
GQLRequest: TypeAlias = "GQLOperation | GQLQuery | GQLRawQuery"

# Core constants
MAX_INT = sys.maxsize
MAX_EXTRA_MINUTES = 15
BASE_TOPICS = 3  # User topics subscribed at login: Drops, CommunityPoints, Notifications
# A hold on a drop or reward goal Twitch did not credit through two extra-minute cutoffs
# ends after this, so a short crediting outage never locks it out for good.
UNCREDITED_RETRY = timedelta(hours=6)
MINING_LOOKAHEAD = timedelta(hours=1)
MAX_WEBSOCKETS = 8
WS_TOPICS_LIMIT = 50
TOPICS_PER_CHANNEL = 2
MAX_TOPICS = (MAX_WEBSOCKETS * WS_TOPICS_LIMIT) - BASE_TOPICS
MAX_CHANNELS = MAX_TOPICS // TOPICS_PER_CHANNEL

# Misc
DEFAULT_LANG = "English"

# Intervals and Delays
PING_INTERVAL = timedelta(minutes=3)
PING_TIMEOUT = timedelta(seconds=10)
ONLINE_DELAY = timedelta(seconds=120)
WATCH_INTERVAL = timedelta(seconds=59)


class State(Enum):
    """Application state machine states."""

    IDLE = auto()
    INVENTORY_FETCH = auto()
    GAMES_UPDATE = auto()
    CHANNELS_FETCH = auto()
    CHANNELS_CLEANUP = auto()
    CHANNEL_SWITCH = auto()
    EXIT = auto()


class GQLOperation(JsonType):
    """GraphQL operation with persisted query hash."""

    # Local transport policy on the operation copy. It is never part of the JSON body.
    single_attempt: bool = False
    dispatch_allowed: abc.Callable[[], bool] | None = None

    def __init__(self, name: str, sha256: str, *, variables: JsonType | None = None):
        super().__init__(
            operationName=name,
            extensions={
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": sha256,
                }
            },
        )
        if variables is not None:
            self.__setitem__("variables", variables)

    def with_variables(self, variables: JsonType) -> GQLOperation:
        """Create a copy with merged variables."""
        from .paths import _merge_vars

        modified = deepcopy(self)
        if "variables" in self:
            existing_variables: JsonType = modified["variables"]
            _merge_vars(existing_variables, variables)
        else:
            modified["variables"] = variables
        return modified


def gql_dispatch_guard(operations: GQLRequest | list[GQLRequest]) -> abc.Callable[[], None] | None:
    """Build a live check for requests that can be withdrawn before dispatch."""
    checks = [
        operation.dispatch_allowed
        for operation in (operations if isinstance(operations, list) else [operations])
        if isinstance(operation, (GQLOperation, GQLRawQuery)) and operation.dispatch_allowed is not None
    ]
    if not checks:
        return None

    def check() -> None:
        if not all(allowed() for allowed in checks):
            raise RequestInvalid()

    return check


class GQLQuery(JsonType):
    """Raw GraphQL query operation with gzip/base64 encoded spade events."""

    def __init__(self, query: str, g64data: str):
        super().__init__(
            query=query,
            variables={
                "input": {
                    "data": g64data,
                    "repository": "twilight",
                    "encoding": "GZIP_B64",
                }
            },
        )


class GQLRawQuery(JsonType):
    """Raw GraphQL query operation without persisted query hash."""

    # Local transport policy on the operation copy. It is never part of the JSON body.
    single_attempt: bool = False
    dispatch_allowed: abc.Callable[[], bool] | None = None

    def __init__(self, query: str, variables: JsonType | None = None, operation_name: str | None = None):
        super().__init__(query=query)
        if variables is not None:
            self.__setitem__("variables", variables)
        if operation_name is not None:
            # must match the name in the query; Twitch echoes it in error replies
            self.__setitem__("operationName", operation_name)


class WebsocketTopic:
    """Represents a websocket topic subscription."""

    def __init__(
        self,
        category: Literal["User", "Channel"],
        topic_name: str,
        target_id: int,
        process: TopicProcess,
    ):
        assert isinstance(target_id, int)
        self._id: str = self.as_str(category, topic_name, target_id)
        self._target_id = target_id
        self._process: TopicProcess = process

    @classmethod
    def as_str(cls, category: Literal["User", "Channel"], topic_name: str, target_id: int) -> str:
        return f"{WEBSOCKET_TOPICS[category][topic_name]}.{target_id}"

    def __call__(self, message: JsonType):
        return self._process(self._target_id, message)

    def __str__(self) -> str:
        return self._id

    def __repr__(self) -> str:
        return f"Topic({self._id})"

    def __eq__(self, other) -> bool:
        if isinstance(other, WebsocketTopic):
            return self._id == other._id
        elif isinstance(other, str):
            return self._id == other
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.__class__.__name__, self._id))


WEBSOCKET_TOPICS: dict[str, dict[str, str]] = {
    "User": {  # Using user_id
        "Presence": "presence",  # unused
        "Drops": "user-drop-events",
        "Notifications": "onsite-notifications",
        "CommunityPoints": "community-points-user-v1",
        "Predictions": "predictions-user-v1",  # idle watching, while predictions are on
    },
    "Channel": {  # Using channel_id
        "Drops": "channel-drop-events",  # unused
        "StreamState": "video-playback-by-id",
        "StreamUpdate": "broadcast-settings-update",
        "CommunityPoints": "community-points-channel-v1",  # unused
        # idle watching only, for live listed channels while the loop runs (src/services/points_events.py)
        "Predictions": "predictions-channel-v1",
        "Raid": "raid",
        "CommunityMoments": "community-moments-channel-v1",
    },
}
