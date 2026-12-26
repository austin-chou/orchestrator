import os
import time

import pytest

from conftest import agent_step, git, shell_step
from orchestrator.runner import (
    StepFailed, prepare_worktree, remove_worktree, run_workflow, step_env,
)


def run(cfg, ticket, cwd, tmp_path):
    wf = cfg.workflows["w"]
    with open(tmp_path / "step.log", "w") as log:
        return run_workflow(cfg, cfg.agents["fake"], wf, ticket, cwd, "main", log)


@pytest.fixture
def worktree(origin_and_clone, tmp_path, make_ticket):
    _, clone = origin_and_clone
    return prepare_worktree(clone, tmp_path / "worktrees", make_ticket(), "main")


def test_step_env_scrubs_and_overrides():
    env = step_env(["SECRET"], {"A": "1"}, {"SECRET": "s", "PATH": "/bin", "A": "0"})
    assert env == {"PATH": "/bin", "A": "1"}


def test_worktree_from_base_then_continues_branch(origin_and_clone, tmp_path, make_ticket):
    _, clone = origin_and_clone
    ticket = make_ticket()
    path = prepare_worktree(clone, tmp_path / "worktrees", ticket, "main")
    assert path == tmp_path / "worktrees" / "ENG-1"
    assert git(path, "rev-parse", "HEAD") == git(clone, "rev-parse", "origin/main")
    (path / "work.txt").write_text("x")
    git(path, "add", "work.txt")
    git(path, "commit", "-qm", "work")
    git(path, "push", "-q", "origin", ticket.branch)
    pushed = git(path, "rev-parse", "HEAD")

    again = prepare_worktree(clone, tmp_path / "worktrees", ticket, "main")
    assert git(again, "rev-parse", "HEAD") == pushed
    assert git(again, "branch", "--show-current") == ticket.branch

    remove_worktree(clone, again)
    assert not again.exists()


def test_agent_step_runs_with_rendered_prompt(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([agent_step("do {{ticket.title}} on {{branch}}")])
    run(cfg, make_ticket(), worktree, tmp_path)
    assert (worktree / "notes.txt").read_text() == "do Fix the thing on eng-1-fix\n"
    assert git(worktree, "log", "-1", "--format=%s") == "agent"


def test_save_captures_stdout_and_feeds_later_steps(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([
        shell_step("echo https://x/pr/1", save="pr_url"),
        shell_step('echo "$PR_URL" > out'),
        agent_step("saw {{pr_url}}"),
    ])
    ctx = run(cfg, make_ticket(), worktree, tmp_path)
    assert ctx["pr_url"] == "https://x/pr/1"
    assert (worktree / "out").read_text() == "https://x/pr/1\n"
    assert (worktree / "notes.txt").read_text() == "saw https://x/pr/1\n"


def test_shell_injection_is_inert(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step('echo "$TICKET_TITLE" > t')])
    run(cfg, make_ticket(title="$(touch pwned)"), worktree, tmp_path)
    assert (worktree / "t").read_text() == "$(touch pwned)\n"
    assert not (worktree / "pwned").exists()


def test_shell_env_vars(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step('echo "$TICKET_IDENTIFIER|$TICKET_URL|$BRANCH|$BASE" > v')])
    run(cfg, make_ticket(), worktree, tmp_path)
    assert (worktree / "v").read_text() == "ENG-1|https://linear.app/t/ENG-1|eng-1-fix|main\n"


def test_scrubbed_secret_not_visible(cfg_with, worktree, make_ticket, tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "secret")
    cfg = cfg_with([shell_step('test -z "$LINEAR_API_KEY"')])
    run(cfg, make_ticket(), worktree, tmp_path)


def test_harness_env_reaches_agent(cfg_with, worktree, make_ticket, tmp_path):
    from orchestrator.config import Agent, Harness
    cfg = cfg_with([agent_step("x")], harness_cmd=["sh", "-c", 'echo "$TOKEN" > tok'])
    cfg.agents["fake"] = Agent("fake", Harness(["sh", "-c", 'echo "$TOKEN" > tok'], {"TOKEN": "t1"}), "m")
    run(cfg, make_ticket(), worktree, tmp_path)
    assert (worktree / "tok").read_text() == "t1\n"


def test_missing_binary_is_step_failure(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([agent_step("x")], harness_cmd=["no-such-cli-xyz", "{prompt}"])
    with pytest.raises(StepFailed, match="no-such-cli-xyz"):
        run(cfg, make_ticket(), worktree, tmp_path)


def test_timeout_kills_process_group(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("sleep 30 & echo $! > pid; wait", timeout=1)])
    start = time.monotonic()
    with pytest.raises(StepFailed, match="timed out"):
        run(cfg, make_ticket(), worktree, tmp_path)
    assert time.monotonic() - start < 10
    pid = int((worktree / "pid").read_text())
    for _ in range(40):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("background child survived the timeout")


def test_nonzero_exit_fails_with_step_number(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("true"), shell_step("echo boom >&2; false")])
    with pytest.raises(StepFailed, match="step 2"):
        run(cfg, make_ticket(), worktree, tmp_path)
    assert "boom" in (tmp_path / "step.log").read_text()


def test_placeholders_in_ticket_text_stay_literal(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([agent_step("{{ticket.description}}")])
    run(cfg, make_ticket(description="GET /api/{model}/run {prompt}"), worktree, tmp_path)
    assert (worktree / "notes.txt").read_text() == "GET /api/{model}/run {prompt}\n"


def test_detached_grandchild_does_not_hang(cfg_with, worktree, make_ticket, tmp_path):
    daemon = "python3 -c 'import os,time; os.setsid(); time.sleep(4)' & echo hi"
    cfg = cfg_with([shell_step(daemon, save="out", timeout=30)])
    start = time.monotonic()
    ctx = run(cfg, make_ticket(), worktree, tmp_path)
    assert ctx["out"] == "hi"
    assert time.monotonic() - start < 2.5


def test_background_job_does_not_turn_success_into_timeout(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("sleep 30 & echo hi", save="out", timeout=3)])
    assert run(cfg, make_ticket(), worktree, tmp_path)["out"] == "hi"


def test_non_utf8_stdout_is_not_a_crash(cfg_with, worktree, make_ticket, tmp_path):
    cfg = cfg_with([shell_step("printf 'ok \\377\\n'", save="out")])
    assert run(cfg, make_ticket(), worktree, tmp_path)["out"].startswith("ok ")


def test_deleted_remote_branch_starts_from_base(origin_and_clone, tmp_path, make_ticket):
    bare, clone = origin_and_clone
    ticket = make_ticket()
    path = prepare_worktree(clone, tmp_path / "worktrees", ticket, "main")
    (path / "w").write_text("x")
    git(path, "add", "w")
    git(path, "commit", "-qm", "w")
    git(path, "push", "-q", "origin", ticket.branch)
    git(bare, "branch", "-D", ticket.branch)  # PR merged, branch deleted on GitHub
    again = prepare_worktree(clone, tmp_path / "worktrees", ticket, "main")
    assert git(again, "rev-parse", "HEAD") == git(clone, "rev-parse", "origin/main")
