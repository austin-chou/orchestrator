"""Linear access: the three operations the runner needs."""

import json
import urllib.error
import urllib.request
from typing import Protocol

from .tickets import Comment, Ticket, state_id

API_URL = "https://api.linear.app/graphql"

ISSUES = """
query($project: String!, $state: String!) {
  issues(first: 50, filter: {
      project: {name: {eq: $project}}, state: {name: {eq: $state}},
      labels: {some: {or: [{name: {startsWith: "agent:"}}, {parent: {name: {eq: "agent"}}}]}}}) {
    nodes { id identifier title description url branchName createdAt
      labels(first: 25) { nodes { name parent { name } } }
      comments(first: 50) { nodes { body createdAt user { name } } }
      inverseRelations(first: 25) { nodes { type issue { identifier state { type } } } }
      team { states(first: 50) { nodes { id name } } } } } }
"""
SET_STATE = """
mutation($id: String!, $stateId: String!) {
  issueUpdate(id: $id, input: {stateId: $stateId}) { success } }
"""
COMMENT = """
mutation($id: String!, $body: String!) {
  commentCreate(input: {issueId: $id, body: $body}) { success } }
"""


class LinearError(Exception):
    pass


class LinearAPI(Protocol):
    def issues(self, project: str, state: str) -> list[Ticket]: ...

    def set_state(self, ticket: Ticket, state: str) -> None: ...  # raises StateNotFound

    def comment(self, ticket: Ticket, body: str) -> None: ...


def _label_name(label: dict) -> str:
    """A label in a group comes back as its short name plus parent; read it as "group:name"."""
    parent = label.get("parent")
    return f"{parent['name']}:{label['name']}" if parent else label["name"]


def ticket_from_node(node: dict) -> Ticket:
    comments = [
        Comment((c.get("user") or {}).get("name", "unknown"), c["createdAt"], c["body"])
        for c in node["comments"]["nodes"]
    ]
    return Ticket(
        id=node["id"],
        identifier=node["identifier"],
        title=node["title"],
        description=node.get("description") or "",
        url=node["url"],
        branch=node["branchName"],
        created_at=node["createdAt"],
        labels=[_label_name(label) for label in node["labels"]["nodes"]],
        comments=sorted(comments, key=lambda c: c.created_at),
        blockers=[
            (r["issue"]["identifier"], r["issue"]["state"]["type"])
            for r in node["inverseRelations"]["nodes"] if r["type"] == "blocks"
        ],
        states={s["name"]: s["id"] for s in node["team"]["states"]["nodes"]},
    )


class Linear:
    def __init__(self, api_key: str, url: str = API_URL):
        self.api_key = api_key
        self.url = url

    def _gql(self, query: str, variables: dict) -> dict:
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={"Authorization": self.api_key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.load(resp)
        except urllib.error.HTTPError as e:
            raise LinearError(f"Linear API HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from e
        except urllib.error.URLError as e:
            raise LinearError(f"Linear API unreachable: {e.reason}") from e
        if body.get("errors"):
            raise LinearError("Linear API error: " + "; ".join(e.get("message", "") for e in body["errors"]))
        return body["data"]

    def issues(self, project: str, state: str) -> list[Ticket]:
        data = self._gql(ISSUES, {"project": project, "state": state})
        return [ticket_from_node(n) for n in data["issues"]["nodes"]]

    def set_state(self, ticket: Ticket, state: str) -> None:
        data = self._gql(SET_STATE, {"id": ticket.id, "stateId": state_id(ticket, state)})
        if not data["issueUpdate"]["success"]:
            raise LinearError(f"moving {ticket.identifier} to {state!r} failed")

    def comment(self, ticket: Ticket, body: str) -> None:
        data = self._gql(COMMENT, {"id": ticket.id, "body": body})
        if not data["commentCreate"]["success"]:
            raise LinearError(f"commenting on {ticket.identifier} failed")
