"""Errors that tell a client which rule a request broke."""

from __future__ import annotations


class RequestError(ValueError):
    """A refused request with a stable code besides its readable message.

    It stays a ``ValueError``, so the actions, the WebSocket commands and the
    notification handler treat it like every other refused request.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
