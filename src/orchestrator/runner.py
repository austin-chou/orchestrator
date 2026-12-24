"""Run one ticket's workflow in its own git worktree, and the loop over projects."""

import os
import signal
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, TextIO

from .config import Agent, Config, Project, Workflow
from .linear import LinearAPI
from .template import render
from .tickets import LabelError, Ticket, context, has_agent_label, parse_labels, pick, state_id, waiting_on

MAX_COMMENT = 10_000
LOG_TAIL = 40
PLACEHOLDER = re.compile(r"\{(prompt|model)\}")
INTERRUPTED = "Interrupted: the orchestrator stopped mid-run. Move back to Todo to retry."


class StepFailed(Exception):
    pass


def step_env(scrub: list[str], extra: Mapping[str, str], base: Mapping[str, str] = os.environ) -> dict[str, str]:
    env = {k: v for k, v in base.items() if k not in scrub}
    env.update(extra)
    return env


def run_command(argv: list[str], cwd: Path, env: dict[str, str], log: TextIO, timeout: int) -> str:
    """Run argv with stderr going to log; append stdout to log afterwards and return it stripped."""
    log.flush()
    # stdout goes to a file, not a pipe, so a detached grandchild holding it can't stall us.
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=log, start_new_session=True)
        except OSError as e:
            raise StepFailed(f"cannot run {argv[0]}: {e}") from e
        try:
            proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        try:  # kill whatever is left in the step's process group
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        out.seek(0)
        text = out.read().decode(errors="replace")
    log.write(text)
    log.flush()

    if timed_out:
        raise StepFailed(f"timed out after {timeout}s")
    if proc.returncode != 0:
        raise StepFailed(f"exited with status {proc.returncode}")
    return text.strip()


def run_workflow(cfg: Config, agent: Agent, wf: Workflow, ticket: Ticket, cwd: Path, base: str,
                 log: TextIO) -> dict:
    ctx = context(ticket, ticket.branch, base)
    saved: dict[str, str] = {}
    for i, step in enumerate(wf.steps, 1):
        log.write(f"\n=== step {i} ({step.kind}) ===\n")
        if step.kind == "agent":
            prompt = render(step.text, ctx)
            values = {"prompt": prompt, "model": agent.model}
            argv = [PLACEHOLDER.sub(lambda m: values[m.group(1)], p) for p in agent.harness.cmd]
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
    _git(repo, "fetch", "-q", "--prune", "origin")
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


def _post(linear: LinearAPI, ticket: Ticket, body: str) -> None:
    linear.comment(ticket, body[:MAX_COMMENT])


def _resolve(cfg: Config, project: Project, ticket: Ticket) -> tuple[Agent, Workflow]:
    """Agent and workflow for a ticket, or LabelError saying why not."""
    agent_name, wf_name = parse_labels(ticket.labels)
    if agent_name not in cfg.agents:
        raise LabelError(f"unknown agent {agent_name!r} (configured: {', '.join(cfg.agents)})")
    wf_name = wf_name or project.workflow
    if wf_name not in cfg.workflows:
        raise LabelError(f"unknown workflow {wf_name!r} (configured: {', '.join(cfg.workflows)})")
    return cfg.agents[agent_name], cfg.workflows[wf_name]


def _check_states(ticket: Ticket, *names: str | None) -> None:
    """Raise StateNotFound before any side effect, so a typo can't leave a half-handled ticket."""
    for name in names:
        if name:
            state_id(ticket, name)


def process(cfg: Config, linear: LinearAPI, project: Project, ticket: Ticket) -> None:
    _check_states(ticket, cfg.states.working, cfg.states.failed, cfg.states.review)
    try:
        agent, wf = _resolve(cfg, project, ticket)
    except LabelError as e:
        _post(linear, ticket, f"Orchestrator can't run this ticket: {e}")
        linear.set_state(ticket, cfg.states.failed)
        return
    _check_states(ticket, wf.final_state)

    linear.set_state(ticket, cfg.states.working)
    cfg.logdir.mkdir(parents=True, exist_ok=True)
    log_path = cfg.logdir / f"{ticket.identifier}-{datetime.now():%Y%m%d-%H%M%S}.log"
    failure = None
    with open(log_path, "w") as log:
        try:
            path = prepare_worktree(project.repo, cfg.workdir, ticket, project.base)
            ctx = run_workflow(cfg, agent, wf, ticket, path, project.base, log)
        except subprocess.CalledProcessError as e:
            log.write(e.stderr or "")
            failure = f"{' '.join(e.cmd)} failed"
        except StepFailed as e:
            failure = str(e)

    if failure:
        tail = "".join(log_path.read_text(errors="replace").splitlines(keepends=True)[-LOG_TAIL:])
        _post(linear, ticket, f"Orchestrator run failed: {failure}\n\nLog: {log_path}\n\n```\n{tail}\n```")
        linear.set_state(ticket, cfg.states.failed)
        return

    if wf.comment:
        _post(linear, ticket, render(wf.comment, ctx))
    linear.set_state(ticket, wf.final_state or cfg.states.review)
    remove_worktree(project.repo, path)


def _ready(cfg: Config, linear: LinearAPI, project: Project) -> list[Ticket]:
    return [t for t in linear.issues(project.linear, cfg.states.ready) if has_agent_label(t)]


def _dry_run(cfg: Config, linear: LinearAPI, out: Callable[[str], None]) -> None:
    for project in cfg.projects:
        tickets = _ready(cfg, linear, project)
        chosen = pick(tickets)
        for t in sorted(tickets, key=lambda t: t.created_at):
            prefix = f"{project.linear}: {t.identifier}"
            if waiting_on(t):
                out(f"{prefix} waiting on {', '.join(waiting_on(t))}")
                continue
            try:
                agent, wf = _resolve(cfg, project, t)
            except LabelError as e:
                out(f"{prefix} invalid: {e}")
                continue
            queued = "" if t is chosen else "queued "
            out(f"{prefix} {queued}agent={agent.name} workflow={wf.name}")


def run(cfg: Config, linear: LinearAPI, dry_run: bool = False, out: Callable[[str], None] = print) -> None:
    if dry_run:
        _dry_run(cfg, linear, out)
        return

    # systemd never overlaps runs, so anything still "working" died with a previous run.
    for project in cfg.projects:
        for t in linear.issues(project.linear, cfg.states.working):
            if has_agent_label(t):
                _check_states(t, cfg.states.failed)
                _post(linear, t, INTERRUPTED)
                linear.set_state(t, cfg.states.failed)

    # One ticket per project per pass, so a busy project can't starve the others.
    while True:
        progressed = False
        for project in cfg.projects:
            ticket = pick(_ready(cfg, linear, project))
            if ticket:
                out(f"{project.linear}: running {ticket.identifier}")
                process(cfg, linear, project, ticket)
                progressed = True
        if not progressed:
            break
