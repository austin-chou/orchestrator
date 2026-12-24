"""Linear access: the three operations the runner needs."""

from typing import Protocol

from .tickets import Ticket


class LinearAPI(Protocol):
    def issues(self, project: str, state: str) -> list[Ticket]: ...

    def set_state(self, ticket: Ticket, state: str) -> None: ...  # raises StateNotFound

    def comment(self, ticket: Ticket, body: str) -> None: ...
