import pytest

from conftest import agent_step, shell_step
from fakes import FakeLinear
from orchestrator.config import Project, States, Workflow
from orchestrator.runner import run
from orchestrator.tickets import StateNotFound


@pytest.fixture
def project(origin_and_clone):
    return Project("P", origin_and_clone[1], "main", "w")


def test_success_moves_to_review_and_comments(cfg_with, project, make_ticket, tmp_path):
    cfg = cfg_with([agent_step("do {{ticket.title}}"), shell_step("echo https://pr/1", save="pr_url")],
                   projects=[project], comment="PR: {{pr_url}}")
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert linear.moves == [("ENG-1", "In Progress"), ("ENG-1", "In Review")]
    assert linear.comments == [("ENG-1", "PR: https://pr/1")]
    assert not (tmp_path / "worktrees" / "ENG-1").exists()


def test_final_state_override(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project], final_state="Done")
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert linear.moves[-1] == ("ENG-1", "Done")


def test_failure_blocks_with_log_tail_and_keeps_worktree(cfg_with, project, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("echo kaboom; false")], projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert linear.moves == [("ENG-1", "In Progress"), ("ENG-1", "Blocked")]
    (ident, body), = linear.comments
    assert "step 1 (shell)" in body and "kaboom" in body and "Log: " in body
    assert (tmp_path / "worktrees" / "ENG-1").exists()


def test_git_failure_blocks(cfg_with, origin_and_clone, make_ticket):
    project = Project("P", origin_and_clone[1], "no-such-base", "w")
    cfg = cfg_with([shell_step("true")], projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert linear.moves[-1] == ("ENG-1", "Blocked")
    assert "no-such-base" in linear.comments[0][1]


def test_unknown_agent_label_blocks(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket(labels=["agent:ghost"])]})
    run(cfg, linear)
    assert linear.moves == [("ENG-1", "Blocked")]
    assert "ghost" in linear.comments[0][1]


def test_two_agent_labels_block(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket(labels=["agent:fake", "agent:other"])]})
    run(cfg, linear)
    assert linear.moves == [("ENG-1", "Blocked")]


def test_workflow_label_overrides_project_default(cfg_with, project, make_ticket):
    wfs = {"w": Workflow("w", [shell_step("true")], "default ran", None),
           "alt": Workflow("alt", [shell_step("true")], "alt ran", None)}
    cfg = cfg_with([], workflows=wfs, projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket(labels=["agent:fake", "workflow:alt"])]})
    run(cfg, linear)
    assert linear.comments == [("ENG-1", "alt ran")]


def test_stale_in_progress_reclaimed(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    linear = FakeLinear({("P", "In Progress"): [make_ticket(), make_ticket("ENG-9", labels=[])]})
    run(cfg, linear)
    assert linear.moves == [("ENG-1", "Blocked")]
    assert "Interrupted" in linear.comments[0][1]


def test_respects_blockers_and_round_robin(cfg_with, origin_and_clone, make_ticket):
    clone = origin_and_clone[1]
    cfg = cfg_with([shell_step("true")], projects=[Project("P1", clone, "main", "w"),
                                                   Project("P2", clone, "main", "w")])
    linear = FakeLinear({
        ("P1", "Todo"): [make_ticket("A", created_at="2026-01-01"),
                         make_ticket("A2", created_at="2026-01-02"),
                         make_ticket("B", created_at="2025-01-01", blockers=[("A", "unstarted")])],
        ("P2", "Todo"): [make_ticket("C", created_at="2026-01-03")],
    })
    run(cfg, linear)
    started = [i for i, s in linear.moves if s == "In Progress"]
    assert started == ["A", "C", "A2"]


def test_missing_state_aborts_run(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project],
                   states=States("Todo", "In Progress", "In Reveiw", "Blocked"))
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    with pytest.raises(StateNotFound, match="In Reveiw"):
        run(cfg, linear)
    assert linear.moves == [] and linear.comments == []


def test_missing_failed_state_posts_nothing(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    states = {"Todo": "s1", "In Progress": "s2", "In Review": "s3"}  # no Blocked
    linear = FakeLinear({("P", "Todo"): [make_ticket(labels=["agent:ghost"], states=states)]})
    with pytest.raises(StateNotFound, match="Blocked"):
        run(cfg, linear)
    assert linear.comments == []


def test_reclaim_with_missing_failed_state_posts_nothing(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    states = {"Todo": "s1", "In Progress": "s2", "In Review": "s3"}
    linear = FakeLinear({("P", "In Progress"): [make_ticket(states=states)]})
    with pytest.raises(StateNotFound):
        run(cfg, linear)
    assert linear.comments == []


def test_missing_final_state_runs_nothing(cfg_with, project, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("touch ran")], projects=[project], final_state="Shipped")
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    with pytest.raises(StateNotFound, match="Shipped"):
        run(cfg, linear)
    assert linear.moves == [] and linear.comments == []


def test_non_utf8_stderr_still_reports_failure(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("printf 'bad \\377\\n' >&2; false")], projects=[project])
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert linear.moves[-1] == ("ENG-1", "Blocked")
    assert "bad" in linear.comments[0][1]


def test_dry_run_touches_nothing(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("true")], projects=[project])
    linear = FakeLinear({
        ("P", "Todo"): [make_ticket("A"), make_ticket("B", blockers=[("A", "unstarted")]),
                        make_ticket("X", labels=["agent:ghost"], created_at="2026-02-01")],
        ("P", "In Progress"): [make_ticket("S")],
    })
    lines = []
    run(cfg, linear, dry_run=True, out=lines.append)
    assert "P: A agent=fake workflow=w" in lines
    assert "P: B waiting on A" in lines
    assert any(line.startswith("P: X invalid:") and "ghost" in line for line in lines)
    assert linear.moves == [] and linear.comments == []


def test_long_comment_truncated(cfg_with, project, make_ticket):
    cfg = cfg_with([shell_step("head -c 20000 /dev/zero | tr '\\0' x", save="big")],
                   projects=[project], comment="{{big}}")
    linear = FakeLinear({("P", "Todo"): [make_ticket()]})
    run(cfg, linear)
    assert len(linear.comments[0][1]) == 10_000
