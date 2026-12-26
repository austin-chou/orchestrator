import subprocess
from pathlib import Path

import pytest

from orchestrator.config import Agent, Config, Harness, States, Step, Workflow
from orchestrator.tickets import Ticket

# Fake agent: appends the prompt to notes.txt and commits it.
FAKE_AGENT = ["sh", "-c", 'printf "%s\\n" "$1" >> notes.txt && git add notes.txt && git commit -qm agent', "sh", "{prompt}"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def git_env(monkeypatch, tmp_path):
    empty = tmp_path / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.com")


@pytest.fixture
def origin_and_clone(tmp_path):
    bare, clone = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, capture_output=True)
    (clone / "README").write_text("hi\n")
    git(clone, "add", "README")
    git(clone, "commit", "-qm", "init")
    git(clone, "push", "-q", "origin", "HEAD:main")
    return bare, clone


@pytest.fixture
def make_ticket():
    def make(identifier="ENG-1", **kw):
        fields = dict(
            id=f"id-{identifier}", identifier=identifier, title="Fix the thing",
            description="Please fix", url=f"https://linear.app/t/{identifier}",
            branch=f"{identifier.lower()}-fix", created_at="2026-01-01",
            labels=["agent:fake"], comments=[], blockers=[],
            states={s: f"sid-{s}" for s in ("Todo", "In Progress", "In Review", "Blocked", "Done")},
        )
        fields.update(kw)
        return Ticket(**fields)
    return make


@pytest.fixture
def cfg_with(tmp_path):
    def make(steps, harness_cmd=FAKE_AGENT, workflows=None, projects=(), **kw):
        agent = Agent("fake", Harness(list(harness_cmd), {}), "m")
        wfs = workflows or {"w": Workflow("w", list(steps), kw.pop("comment", None), kw.pop("final_state", None))}
        fields = dict(
            linear_api_key="k", states=States("Todo", "In Progress", "In Review", "Blocked"),
            workdir=tmp_path / "worktrees", logdir=tmp_path / "logs",
            scrub_env=["LINEAR_API_KEY", "OPENROUTER_API_KEY"], agents={"fake": agent},
            workflows=wfs, projects=list(projects),
        )
        fields.update(kw)
        return Config(**fields)
    return make


def agent_step(text, save=None, timeout=60):
    return Step("agent", text, save, timeout)


def shell_step(text, save=None, timeout=60):
    return Step("shell", text, save, timeout)
