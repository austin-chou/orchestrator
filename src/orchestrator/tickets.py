"""Linear tickets as plain data, plus the pure rules for picking one."""

from dataclasses import dataclass

FINISHED = {"completed", "canceled"}


class LabelError(Exception):
    pass


class StateNotFound(Exception):
    pass


@dataclass
class Comment:
    author: str
    created_at: str
    body: str


@dataclass
class Ticket:
    id: str
    identifier: str
    title: str
    description: str
    url: str
    branch: str
    created_at: str
    labels: list[str]
    comments: list[Comment]
    blockers: list[tuple[str, str]]  # (identifier, state type)
    states: dict[str, str]  # team state name -> id


def _label_values(labels: list[str], prefix: str) -> str | None:
    values = [label[len(prefix):] for label in labels if label.startswith(prefix)]
    if len(values) > 1:
        raise LabelError(f"more than one {prefix} label: {', '.join(values)}")
    return values[0] if values else None


def parse_labels(labels: list[str]) -> tuple[str | None, str | None]:
    return _label_values(labels, "agent:"), _label_values(labels, "workflow:")


def has_agent_label(t: Ticket) -> bool:
    return any(label.startswith("agent:") for label in t.labels)


def waiting_on(t: Ticket) -> list[str]:
    return [ident for ident, state_type in t.blockers if state_type not in FINISHED]


def pick(tickets: list[Ticket]) -> Ticket | None:
    ready = [t for t in tickets if not waiting_on(t)]
    return min(ready, key=lambda t: t.created_at, default=None)


def state_id(t: Ticket, name: str) -> str:
    if name not in t.states:
        raise StateNotFound(f"state {name!r} not found in {t.identifier}'s team")
    return t.states[name]


def context(t: Ticket, branch: str, base: str) -> dict:
    comments = sorted(t.comments, key=lambda c: c.created_at)
    return {
        "ticket": {
            "identifier": t.identifier,
            "title": t.title,
            "description": t.description,
            "url": t.url,
            "comments": "\n".join(f"{c.author} ({c.created_at}): {c.body}" for c in comments),
        },
        "branch": branch,
        "base": base,
    }
