"""Run one ticket's workflow in its own git worktree, and the loop over projects."""

import os
import signal
import subprocess
import threading
from pathlib import Path
from typing import Mapping, TextIO

from .config import Agent, Config, Workflow
from .template import render
from .tickets import Ticket, context


class StepFailed(Exception):
    pass


def step_env(scrub: list[str], extra: Mapping[str, str], base: Mapping[str, str] = os.environ) -> dict[str, str]:
    env = {k: v for k, v in base.items() if k not in scrub}
    env.update(extra)
    return env


def run_command(argv: list[str], cwd: Path, env: dict[str, str], log: TextIO, timeout: int) -> str:
    """Run argv, tee stdout into log (stderr goes straight there), return stdout stripped."""
    log.flush()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=log,
                                text=True, start_new_session=True)
    except OSError as e:
        raise StepFailed(f"cannot run {argv[0]}: {e}") from e

    timed_out = threading.Event()

    def kill() -> None:
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(timeout, kill)
    timer.start()
    out = []
    try:
        for line in proc.stdout:
            log.write(line)
            out.append(line)
        proc.wait()
    finally:
        timer.cancel()
        log.flush()

    if timed_out.is_set():
        raise StepFailed(f"timed out after {timeout}s")
    if proc.returncode != 0:
        raise StepFailed(f"exited with status {proc.returncode}")
    return "".join(out).strip()


def run_workflow(cfg: Config, agent: Agent, wf: Workflow, ticket: Ticket, cwd: Path, base: str,
                 log: TextIO) -> dict:
    ctx = context(ticket, ticket.branch, base)
    saved: dict[str, str] = {}
    for i, step in enumerate(wf.steps, 1):
        log.write(f"\n=== step {i} ({step.kind}) ===\n")
        if step.kind == "agent":
            prompt = render(step.text, ctx)
            argv = [p.replace("{prompt}", prompt).replace("{model}", agent.model) for p in agent.harness.cmd]
            env = step_env(cfg.scrub_env, agent.harness.env)
        else:
            argv = ["bash", "-c", step.text]
            env = step_env(cfg.scrub_env, {
                "TICKET_IDENTIFIER": ticket.identifier,
                "TICKET_TITLE": ticket.title,
                "TICKET_URL": ticket.url,
                "BRANCH": ticket.branch,
                "BASE": base,
                **{k.upper(): v for k, v in saved.items()},
            })
        try:
            out = run_command(argv, cwd, env, log, step.timeout)
        except StepFailed as e:
            raise StepFailed(f"step {i} ({step.kind}): {e}") from e
        if step.save:
            saved[step.save] = out
            ctx[step.save] = out
    return ctx


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def prepare_worktree(repo: Path, workdir: Path, ticket: Ticket, base: str) -> Path:
    path = workdir / ticket.identifier
    workdir.mkdir(parents=True, exist_ok=True)
    _git(repo, "fetch", "-q", "origin")
    if path.exists():
        remove_worktree(repo, path)
    _git(repo, "worktree", "prune")
    remote_branch = f"origin/{ticket.branch}"
    exists = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", remote_branch],
                            capture_output=True).returncode == 0
    _git(repo, "worktree", "add", "-q", "-B", ticket.branch, str(path), remote_branch if exists else f"origin/{base}")
    return path


def remove_worktree(repo: Path, path: Path) -> None:
    _git(repo, "worktree", "remove", "--force", str(path))
