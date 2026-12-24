from collections import defaultdict

from orchestrator.tickets import Ticket, state_id


class FakeLinear:
    """In-memory LinearAPI: tickets live in lists keyed by (project, state)."""

    def __init__(self, tickets: dict[tuple[str, str], list[Ticket]]):
        self.lists = defaultdict(list, {k: list(v) for k, v in tickets.items()})
        self.comments: list[tuple[str, str]] = []
        self.moves: list[tuple[str, str]] = []

    def issues(self, project: str, state: str) -> list[Ticket]:
        return list(self.lists[(project, state)])

    def set_state(self, ticket: Ticket, state: str) -> None:
        state_id(ticket, state)
        key = next(k for k, v in self.lists.items() if any(t is ticket for t in v))
        self.lists[key] = [t for t in self.lists[key] if t is not ticket]
        self.lists[(key[0], state)].append(ticket)
        self.moves.append((ticket.identifier, state))

    def comment(self, ticket: Ticket, body: str) -> None:
        self.comments.append((ticket.identifier, body))
