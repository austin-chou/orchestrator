import pytest

from orchestrator.tickets import (
    Comment, LabelError, StateNotFound, Ticket, context, has_agent_label,
    parse_labels, pick, state_id, waiting_on,
)


def mk(identifier, created_at="2026-01-01", blockers=(), labels=("agent:claude",), comments=()):
    return Ticket(
        id=f"id-{identifier}", identifier=identifier, title=f"title {identifier}",
        description="desc", url=f"https://linear.app/x/{identifier}", branch=f"b-{identifier}",
        created_at=created_at, labels=list(labels), comments=list(comments),
        blockers=list(blockers), states={"Todo": "s1", "In Review": "s2"},
    )


def test_parse_labels():
    assert parse_labels(["bug", "agent:claude", "workflow:spike"]) == ("claude", "spike")
    assert parse_labels(["bug"]) == (None, None)
    with pytest.raises(LabelError):
        parse_labels(["agent:a", "agent:b"])
    with pytest.raises(LabelError):
        parse_labels(["agent:a", "workflow:x", "workflow:y"])


def test_has_agent_label():
    assert has_agent_label(mk("A"))
    assert not has_agent_label(mk("A", labels=["bug"]))


def test_chain_picks_unblocked_head():
    a = mk("A", "2026-01-03")
    b = mk("B", "2026-01-01", blockers=[("A", "unstarted")])
    c = mk("C", "2026-01-02", blockers=[("B", "unstarted")])
    assert pick([b, c, a]).identifier == "A"


def test_in_review_blocker_still_blocks():
    assert waiting_on(mk("B", blockers=[("A", "started")])) == ["A"]


def test_completed_or_canceled_unblocks():
    b = mk("B", blockers=[("A", "completed"), ("X", "canceled")])
    assert waiting_on(b) == []
    assert pick([b]).identifier == "B"


def test_pick_oldest_and_empty():
    assert pick([mk("N", "2026-02-01"), mk("O", "2026-01-01")]).identifier == "O"
    assert pick([]) is None
    assert pick([mk("B", blockers=[("A", "backlog")])]) is None


def test_state_id():
    assert state_id(mk("A"), "In Review") == "s2"
    with pytest.raises(StateNotFound, match="In Reveiw"):
        state_id(mk("A"), "In Reveiw")


def test_context_comments_oldest_first():
    t = mk("A", comments=[
        Comment("bo", "2026-01-02", "second"),
        Comment("al", "2026-01-01", "first"),
    ])
    ctx = context(t, "b-A", "main")
    assert ctx["ticket"]["comments"] == "al (2026-01-01): first\nbo (2026-01-02): second"
    assert ctx["ticket"]["identifier"] == "A"
    assert (ctx["branch"], ctx["base"]) == ("b-A", "main")


def test_context_no_comments():
    assert context(mk("A"), "b", "main")["ticket"]["comments"] == ""
