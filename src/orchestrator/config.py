"""Load config.yaml into dataclasses and reject anything that would fail mid-run."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from .template import template_vars

TICKET_VARS = {
    "ticket.identifier", "ticket.title", "ticket.description", "ticket.url",
    "ticket.comments", "branch", "base",
}
DEFAULT_STATES = {"ready": "Todo", "working": "In Progress", "review": "In Review", "failed": "Blocked"}
DEFAULT_SCRUB = ["LINEAR_API_KEY", "OPENROUTER_API_KEY"]
DEFAULT_TIMEOUT = 3600
ENV_VAR = re.compile(r"\$\{(\w+)\}")
SAVE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
# workflows are left alone: shell steps may legitimately contain ${BRANCH}
EXPANDED_KEYS = ("linear", "harnesses", "workdir", "logdir", "projects")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class States:
    ready: str
    working: str
    review: str
    failed: str


@dataclass(frozen=True)
class Harness:
    cmd: list[str]
    env: dict[str, str]


@dataclass(frozen=True)
class Agent:
    name: str
    harness: Harness
    model: str


@dataclass(frozen=True)
class Step:
    kind: str  # "agent" | "shell"
    text: str
    save: str | None
    timeout: int


@dataclass(frozen=True)
class Workflow:
    name: str
    steps: list[Step]
    comment: str | None
    final_state: str | None


@dataclass(frozen=True)
class Project:
    linear: str
    repo: Path
    base: str
    workflow: str


@dataclass(frozen=True)
class Config:
    linear_api_key: str
    states: States
    workdir: Path
    logdir: Path
    scrub_env: list[str]
    agents: dict[str, Agent]
    workflows: dict[str, Workflow]
    projects: list[Project]


def _expand(value: Any, environ: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        return ENV_VAR.sub(lambda m: environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand(v, environ) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v, environ) for k, v in value.items()}
    return value


def _path(value: str) -> Path:
    return Path(value).expanduser()


def _step(raw: dict, where: str) -> Step:
    kinds = [k for k in ("agent", "shell") if k in raw]
    if len(kinds) != 1:
        raise ConfigError(f"{where}: needs exactly one of 'agent' or 'shell'")
    save = raw.get("save")
    if save is not None and not SAVE_NAME.match(save):
        raise ConfigError(f"{where}: save name {save!r} must match {SAVE_NAME.pattern}")
    return Step(kinds[0], raw[kinds[0]], save, int(raw.get("timeout", DEFAULT_TIMEOUT)))


def _check_vars(text: str, known: set[str], where: str) -> None:
    unknown = template_vars(text) - known
    if unknown:
        raise ConfigError(f"{where}: unknown template variable(s): {', '.join(sorted(unknown))}")


def _workflow(name: str, raw: dict) -> Workflow:
    steps = [_step(s, f"workflow {name} step {i}") for i, s in enumerate(raw.get("steps") or [], 1)]
    if not steps:
        raise ConfigError(f"workflow {name}: has no steps")
    known = set(TICKET_VARS)
    for i, step in enumerate(steps, 1):
        if step.kind == "agent":
            _check_vars(step.text, known, f"workflow {name} step {i}")
        if step.save:
            known.add(step.save)
    comment = raw.get("comment")
    if comment:
        _check_vars(comment, known, f"workflow {name} comment")
    return Workflow(name, steps, comment, raw.get("final_state"))


def load_config(path: Path, environ: Mapping[str, str] = os.environ) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    for key in EXPANDED_KEYS:
        if key in raw:
            raw[key] = _expand(raw[key], environ)

    linear = raw.get("linear") or {}
    if not linear.get("api_key"):
        raise ConfigError("linear.api_key is empty (is LINEAR_API_KEY set?)")

    harnesses = {
        name: Harness([str(p) for p in h["cmd"]], {k: str(v) for k, v in (h.get("env") or {}).items()})
        for name, h in (raw.get("harnesses") or {}).items()
    }
    agents = {}
    for name, a in (raw.get("agents") or {}).items():
        if a.get("harness") not in harnesses:
            raise ConfigError(f"agent {name}: unknown harness {a.get('harness')!r}")
        agents[name] = Agent(name, harnesses[a["harness"]], str(a.get("model", "")))

    workflows = {name: _workflow(name, w) for name, w in (raw.get("workflows") or {}).items()}

    projects = []
    for p in raw.get("projects") or []:
        if p.get("workflow") not in workflows:
            raise ConfigError(f"project {p.get('linear')}: unknown workflow {p.get('workflow')!r}")
        projects.append(Project(p["linear"], _path(p["repo"]), p.get("base", "main"), p["workflow"]))

    return Config(
        linear_api_key=linear["api_key"],
        states=States(**{**DEFAULT_STATES, **(linear.get("states") or {})}),
        workdir=_path(raw.get("workdir", "~/.local/share/orchestrator/worktrees")),
        logdir=_path(raw.get("logdir", "~/.local/state/orchestrator/logs")),
        scrub_env=list(raw.get("scrub_env", DEFAULT_SCRUB)),
        agents=agents,
        workflows=workflows,
        projects=projects,
    )
