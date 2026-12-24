"""Run one ticket's workflow in its own git worktree, and the loop over projects."""

import os
import signal
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, TextIO

from .config import Agent, Config, Project, Workflow
from .linear import LinearAPI
from .template import render
from .tickets import LabelError, Ticket, context, has_agent_label, parse_labels, pick, waiting_on

MAX_COMMENT = 10_000
LOG_TAIL = 40
INTERRUPTED = "Interrupted: the orchestrator stopped mid-run. Move back to Todo to retry."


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


def process(cfg: Config, linear: LinearAPI, project: Project, ticket: Ticket) -> None:
    try:
        agent, wf = _resolve(cfg, project, ticket)
    except LabelError as e:
        _post(linear, ticket, f"Orchestrator can't run this ticket: {e}")
        linear.set_state(ticket, cfg.states.failed)
        return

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
        tail = "".join(log_path.read_text().splitlines(keepends=True)[-LOG_TAIL:])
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
