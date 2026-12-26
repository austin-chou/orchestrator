import io
import json
import urllib.error

import pytest

from orchestrator import linear as linear_mod
from orchestrator.linear import Linear, LinearError, ticket_from_node

NODE = {
    "id": "uuid-1", "identifier": "ENG-7", "title": "Add thing", "description": None,
    "url": "https://linear.app/x/ENG-7", "branchName": "eng-7-add-thing", "createdAt": "2026-01-05T00:00:00Z",
    "labels": {"nodes": [{"name": "agent:claude"}, {"name": "bug"}]},
    "comments": {"nodes": [
        {"body": "later", "createdAt": "2026-01-07", "user": {"name": "Austin"}},
        {"body": "bot note", "createdAt": "2026-01-06", "user": None},
    ]},
    "inverseRelations": {"nodes": [
        {"type": "blocks", "issue": {"identifier": "ENG-6", "state": {"type": "started"}}},
        {"type": "related", "issue": {"identifier": "ENG-1", "state": {"type": "unstarted"}}},
    ]},
    "team": {"states": {"nodes": [{"id": "s-todo", "name": "Todo"}, {"id": "s-rev", "name": "In Review"}]}},
}


def test_ticket_from_node():
    t = ticket_from_node(NODE)
    assert (t.id, t.identifier, t.branch, t.description) == ("uuid-1", "ENG-7", "eng-7-add-thing", "")
    assert t.labels == ["agent:claude", "bug"]
    assert t.blockers == [("ENG-6", "started")]
    assert [(c.author, c.body) for c in t.comments] == [("unknown", "bot note"), ("Austin", "later")]
    assert t.states == {"Todo": "s-todo", "In Review": "s-rev"}


def test_grouped_labels_read_as_prefixed():
    # Linear returns a label in a group as its short name plus parent: {name: "sonnet", parent: {name: "agent"}}.
    node = {**NODE, "labels": {"nodes": [
        {"name": "kimi-k-3-1", "parent": {"name": "agent"}},
        {"name": "spike", "parent": {"name": "workflow"}},
        {"name": "agent:claude", "parent": None},
        {"name": "bug"},
    ]}}
    assert ticket_from_node(node).labels == ["agent:kimi-k-3-1", "workflow:spike", "agent:claude", "bug"]


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def calls(monkeypatch):
    sent, replies = [], []

    def urlopen(req, timeout=None):
        sent.append(req)
        return FakeResponse(json.dumps(replies.pop(0)).encode())

    monkeypatch.setattr(linear_mod.urllib.request, "urlopen", urlopen)
    return sent, replies


def test_issues_sends_key_and_filters(calls):
    sent, replies = calls
    replies.append({"data": {"issues": {"nodes": [NODE]}}})
    tickets = Linear("k").issues("Web App", "Todo")
    assert [t.identifier for t in tickets] == ["ENG-7"]
    req = sent[0]
    assert req.get_header("Authorization") == "k"
    body = json.loads(req.data)
    assert body["variables"] == {"project": "Web App", "state": "Todo"}
    query = " ".join(body["query"].split())
    assert ('labels: {some: {or: [{name: {startsWith: "agent:"}}, {parent: {name: {eq: "agent"}}}]}}'
            in query)
    assert "labels(first: 25) { nodes { name parent { name } } }" in query


def test_set_state_and_comment(calls):
    sent, replies = calls
    replies += [{"data": {"issueUpdate": {"success": True}}}, {"data": {"commentCreate": {"success": True}}}]
    client, t = Linear("k"), ticket_from_node(NODE)
    client.set_state(t, "In Review")
    client.comment(t, "hello")
    assert json.loads(sent[0].data)["variables"] == {"id": "uuid-1", "stateId": "s-rev"}
    assert json.loads(sent[1].data)["variables"] == {"id": "uuid-1", "body": "hello"}


def test_graphql_errors_raise(calls):
    calls[1].append({"errors": [{"message": "bad filter"}]})
    with pytest.raises(LinearError, match="bad filter"):
        Linear("k").issues("P", "Todo")


def test_unsuccessful_mutation_raises(calls):
    calls[1].append({"data": {"commentCreate": {"success": False}}})
    with pytest.raises(LinearError):
        Linear("k").comment(ticket_from_node(NODE), "x")


def test_http_error_raises(monkeypatch):
    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"errors":[{"message":"auth"}]}'))
    monkeypatch.setattr(linear_mod.urllib.request, "urlopen", urlopen)
    with pytest.raises(LinearError, match="401"):
        Linear("bogus").issues("P", "Todo")
