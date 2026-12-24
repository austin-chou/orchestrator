# Linear → Agent Orchestrator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A one-shot CLI (`orchestrator run`), fired by a systemd timer, that picks ready Linear tickets per project, runs the labeled agent through a YAML workflow in a git worktree, and moves the ticket through Linear states.

**Architecture:** Six small modules under `src/orchestrator/`: pure `template` and `tickets` logic, `config` (YAML → dataclasses + validation), `linear` (3 GraphQL ops over stdlib `urllib`), `runner` (worktrees, step execution, run loop), `cli`. Harnesses are argv templates from YAML; no plugin code. Linear is the only state.

**Tech Stack:** Python ≥3.10, PyYAML (only runtime dep), pytest, uv, git, systemd user units.

**Spec:** `docs/superpowers/specs/2026-12-24-orchestrator-design.md`

## Global Constraints
- Runtime deps: `pyyaml` only. HTTP via `urllib.request`. Dev dep: `pytest`.
- `requires-python = ">=3.10"` (Ubuntu 22.04 floor).
- Default states: `{ready: Todo, working: In Progress, review: In Review, failed: Blocked}`.
- Defaults: `workdir: ~/.local/share/orchestrator/worktrees`, `logdir: ~/.local/state/orchestrator/logs`, `scrub_env: [LINEAR_API_KEY, OPENROUTER_API_KEY]`, project `base: main`, step `timeout: 3600` (seconds).
- Config path default `~/.config/orchestrator/config.yaml`.
- Linear endpoint `https://api.linear.app/graphql`, header `Authorization: <key>` (no `Bearer`).
- Template syntax `{{dotted.name}}`, only in agent prompts and workflow `comment`. Shell steps get values only as env vars: `TICKET_IDENTIFIER TICKET_TITLE TICKET_URL BRANCH BASE` + each saved var upper-cased.
- Harness `cmd` is an argv list; `{prompt}` / `{model}` replaced per element with `str.replace`, never a shell.
- `${VAR}` expansion only in `linear`, `harnesses`, `workdir`, `logdir`, `projects` — never in `workflows` (shell steps may legitimately contain `${BRANCH}`). Unset vars expand to `""`.
- Linear comments truncated to 10_000 chars. Failure comment includes last 40 log lines + log path.
- Blocker is finished iff its `state.type` ∈ `{"completed", "canceled"}`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus
1. Ticket text containing `{{...}}`, `{`, quotes or `$(...)` — must render literally into prompts (single-pass templating) and never execute in shell steps. → Task 1 + Task 4 tests.
2. A configured state name missing from the ticket's team (typo, different team) — must raise, not leave the ticket in Todo to be re-picked forever. → Task 3 test (`state_id` raises) + Task 5 test (run aborts).
3. Agent CLI not installed / not on PATH — a step failure (ticket → Blocked with comment), not a crash. → Task 4 test.
4. A hung agent — timeout kills the whole process group (children too) and fails the step. → Task 4 test.
5. Typo'd template variable or `save:` referenced before it's set — rejected at config load, before any ticket moves. → Task 2 test.

---

### Task 1: Scaffold + templating

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/orchestrator/__init__.py`, `src/orchestrator/template.py`
- Test: `tests/test_template.py`

**Interfaces:**
- Produces: `class TemplateError(Exception)`; `render(text: str, ctx: Mapping[str, Any]) -> str`; `template_vars(text: str) -> set[str]`

- [ ] **Step 1: Write `pyproject.toml`** — hatchling backend, src layout, `name = "orchestrator"`, `dependencies = ["pyyaml>=6"]`, `[project.scripts] orchestrator = "orchestrator.cli:main"`, `[dependency-groups] dev = ["pytest>=8"]`. `.gitignore`: `.venv/ __pycache__/ *.egg-info/ .pytest_cache/`.

- [ ] **Step 2: Write failing tests**

```python
from orchestrator.template import render, template_vars, TemplateError
import pytest

def test_dotted_lookup():
    assert render("{{ticket.title}} on {{ branch }}", {"ticket": {"title": "Fix"}, "branch": "b"}) == "Fix on b"

def test_none_renders_empty():
    assert render("[{{ticket.description}}]", {"ticket": {"description": None}}) == "[]"

def test_single_pass_and_literal_braces():
    ctx = {"ticket": {"description": "use {{pr_url}} and {x}"}, "pr_url": "SECRET"}
    assert render("{{ticket.description}}", ctx) == "use {{pr_url}} and {x}"

def test_unknown_var_raises():
    with pytest.raises(TemplateError, match="nope"):
        render("{{nope}}", {})

def test_template_vars():
    assert template_vars("{{a.b}} x {{ c }}") == {"a.b", "c"}
```

- [ ] **Step 3: Run** `uv run pytest tests/test_template.py -v` → FAIL (module missing).
- [ ] **Step 4: Implement `template.py`** — one `re.sub` with pattern `\{\{\s*([\w.]+)\s*\}\}`; dotted lookup through dicts; `None` → `""`; missing key → `TemplateError(name)`.
- [ ] **Step 5: Run** `uv run pytest -v` → PASS.
- [ ] **Step 6: Commit** `git add -A && git commit -m "feat: project scaffold and templating"`

---

### Task 2: Config loading + validation

**Files:**
- Create: `src/orchestrator/config.py`, `examples/config.yaml` (the spec's config block verbatim)
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: `template_vars` (Task 1)
- Produces (all `@dataclass(frozen=True)`):
  - `States(ready: str, working: str, review: str, failed: str)`
  - `Harness(cmd: list[str], env: dict[str, str])`
  - `Agent(name: str, harness: Harness, model: str)` — harness resolved
  - `Step(kind: str, text: str, save: str | None, timeout: int)` — `kind` ∈ `"agent"|"shell"`
  - `Workflow(name: str, steps: list[Step], comment: str | None, final_state: str | None)`
  - `Project(linear: str, repo: Path, base: str, workflow: str)`
  - `Config(linear_api_key: str, states: States, workdir: Path, logdir: Path, scrub_env: list[str], agents: dict[str, Agent], workflows: dict[str, Workflow], projects: list[Project])`
  - `class ConfigError(Exception)`; `load_config(path: Path, environ: Mapping[str, str] = os.environ) -> Config`
  - `TICKET_VARS = {"ticket.identifier", "ticket.title", "ticket.description", "ticket.url", "ticket.comments", "branch", "base"}`

- [ ] **Step 1: Write failing tests** (helper `write(tmp_path, yaml_text) -> Path`; a minimal valid YAML fixture with one harness/agent/workflow/project)

```python
def test_example_config_loads():
    cfg = load_config(Path("examples/config.yaml"), {"LINEAR_API_KEY": "k", "OPENROUTER_API_KEY": "or"})
    assert cfg.agents["claude"].harness.cmd[0] == "claude"
    assert cfg.agents["claude"].model == "opus"
    assert cfg.states.failed == "Blocked"
    assert cfg.projects[0].workflow == "code-pr-review"
    assert cfg.workflows["code-pr-review"].steps[2].save == "pr_url"

def test_env_expansion_in_harness_not_in_workflows(tmp_path):
    # harness env "${OPENROUTER_API_KEY}" -> "or"; shell step text 'echo ${BRANCH}' unchanged
    ...

def test_defaults(tmp_path):
    # no states/workdir/logdir/scrub_env/base/timeout given -> Global Constraints defaults; paths expanduser'd

def test_missing_api_key_rejected(tmp_path):          # LINEAR_API_KEY unset -> ConfigError
def test_unknown_harness_rejected(tmp_path):          # agent.harness not defined -> ConfigError naming it
def test_unknown_project_workflow_rejected(tmp_path):
def test_step_needs_exactly_one_kind(tmp_path):       # {agent:..., shell:...} and {} both -> ConfigError
def test_unknown_template_var_rejected(tmp_path):     # agent prompt "{{ticket.titel}}" -> ConfigError mentioning "ticket.titel"
def test_save_used_before_defined_rejected(tmp_path): # step 1 uses {{pr_url}}, step 2 saves pr_url -> ConfigError
def test_comment_may_use_any_save(tmp_path):          # comment "{{findings}}" with a step saving findings -> OK
```

- [ ] **Step 2: Run** `uv run pytest tests/test_config.py -v` → FAIL.
- [ ] **Step 3: Implement `load_config`** — `yaml.safe_load`; recursive `${VAR}` expansion on the allowed top-level keys only; validate references; for each workflow track `known = TICKET_VARS | saves-so-far` and check every agent prompt's `template_vars` ⊆ known, and `comment` against all saves; save names must match `^[a-z_][a-z0-9_]*$`.
- [ ] **Step 4: Run** `uv run pytest -v` → PASS.
- [ ] **Step 5: Commit** `feat: YAML config loading and validation`

---

### Task 3: Ticket model + selection

**Files:**
- Create: `src/orchestrator/tickets.py`
- Test: `tests/test_tickets.py`

**Interfaces:**
- Produces:
  - `Comment(author: str, created_at: str, body: str)` dataclass
  - `Ticket(id: str, identifier: str, title: str, description: str, url: str, branch: str, created_at: str, labels: list[str], comments: list[Comment], blockers: list[tuple[str, str]], states: dict[str, str])` — `blockers` = `(identifier, state_type)`; `states` = state name → id for the ticket's team
  - `class LabelError(Exception)`, `class StateNotFound(Exception)`
  - `parse_labels(labels: list[str]) -> tuple[str | None, str | None]` — `(agent, workflow)` from `agent:<x>` / `workflow:<x>`; >1 of either → `LabelError`
  - `has_agent_label(t: Ticket) -> bool`
  - `waiting_on(t: Ticket) -> list[str]` — identifiers of unfinished blockers
  - `pick(tickets: list[Ticket]) -> Ticket | None` — oldest `created_at` among those with empty `waiting_on`
  - `state_id(t: Ticket, name: str) -> str` — raises `StateNotFound(name)`
  - `context(t: Ticket, branch: str, base: str) -> dict` — template ctx: `{"ticket": {identifier,title,description,url,comments}, "branch", "base"}`; `comments` = `"author (created_at): body"` lines oldest first, `""` if none

- [ ] **Step 1: Write failing tests** (helper `mk(identifier, created_at="2026-01-01", blockers=(), labels=("agent:claude",))`)

```python
def test_parse_labels():
    assert parse_labels(["bug", "agent:claude", "workflow:spike"]) == ("claude", "spike")
    assert parse_labels(["bug"]) == (None, None)
    with pytest.raises(LabelError): parse_labels(["agent:a", "agent:b"])

def test_chain_picks_unblocked_head():
    a = mk("A", "2026-01-03")
    b = mk("B", "2026-01-01", blockers=[("A", "unstarted")])
    c = mk("C", "2026-01-02", blockers=[("B", "unstarted")])
    assert pick([b, c, a]).identifier == "A"

def test_in_review_blocker_still_blocks():
    assert waiting_on(mk("B", blockers=[("A", "started")])) == ["A"]

def test_completed_or_canceled_unblocks():
    b = mk("B", blockers=[("A", "completed"), ("X", "canceled")])
    assert pick([b]).identifier == "B"

def test_pick_oldest_and_empty():
    assert pick([mk("N", "2026-02-01"), mk("O", "2026-01-01")]).identifier == "O"
    assert pick([]) is None

def test_state_id_missing_raises():
    with pytest.raises(StateNotFound, match="In Reveiw"): state_id(mk("A"), "In Reveiw")

def test_context_comments_oldest_first(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → PASS.
- [ ] **Step 5: Commit** `feat: ticket model, label parsing, blocker-aware selection`

---

### Task 4: Step execution + worktrees

**Files:**
- Create: `src/orchestrator/runner.py` (first half), `tests/conftest.py`
- Test: `tests/test_steps.py`

**Interfaces:**
- Consumes: `Config, Agent, Workflow, Step` (Task 2), `Ticket, context` (Task 3), `render` (Task 1)
- Produces:
  - `class StepFailed(Exception)`
  - `step_env(scrub: list[str], extra: Mapping[str, str], base: Mapping[str, str] = os.environ) -> dict[str, str]` — copy of base minus `scrub`, then `extra` applied
  - `run_command(argv: list[str], cwd: Path, env: dict[str, str], log: TextIO, timeout: int) -> str` — stdout+stderr streamed line-by-line into `log`; returns stdout stripped; `start_new_session=True`, on timeout `os.killpg(SIGKILL)`; non-zero exit, timeout, or `FileNotFoundError` → `StepFailed` with a reason
  - `run_workflow(cfg: Config, agent: Agent, wf: Workflow, ticket: Ticket, cwd: Path, base: str, log: TextIO) -> dict` — returns final template ctx (incl. saves); each step's failure re-raised as `StepFailed("step N (kind): reason")`
  - `prepare_worktree(repo: Path, workdir: Path, ticket: Ticket, base: str) -> Path` — `git fetch origin`; remove `workdir/<identifier>` worktree if present (`worktree remove --force` + `prune`); start = `origin/<branch>` if `rev-parse --verify --quiet` finds it else `origin/<base>`; `git worktree add -B <branch> <path> <start>`
  - `remove_worktree(repo: Path, path: Path) -> None`
- Agent step argv: `[p.replace("{prompt}", prompt).replace("{model}", agent.model) for p in agent.harness.cmd]`, env `step_env(cfg.scrub_env, agent.harness.env)`. Shell step argv `["bash", "-c", text]`, env `step_env(cfg.scrub_env, {TICKET_*, BRANCH, BASE, SAVED...})`.

- [ ] **Step 1: conftest fixtures** — `git_env` (sets `GIT_AUTHOR_NAME/EMAIL`, `GIT_COMMITTER_*` via monkeypatch), `origin_and_clone(tmp_path) -> (bare: Path, clone: Path)` with one commit on `main` pushed; `ticket()` factory (branch `"eng-1-fix"`); `cfg_with(harness_cmd, steps)` building a `Config` directly with `workdir`/`logdir` under `tmp_path`. Fake agent harness:
  `["sh", "-c", 'printf "%s\\n" "$1" >> notes.txt && git add notes.txt && git commit -qm agent', "sh", "{prompt}"]`

- [ ] **Step 2: Write failing tests**

```python
def test_step_env_scrubs_and_overrides():
    env = step_env(["SECRET"], {"A": "1"}, {"SECRET": "s", "PATH": "/bin", "A": "0"})
    assert env == {"PATH": "/bin", "A": "1"}

def test_worktree_from_base_then_continues_branch(origin_and_clone, tmp_path): 
    # 1st prepare -> HEAD == origin/main; commit + push branch; 2nd prepare -> HEAD == origin/eng-1-fix

def test_agent_step_runs_with_rendered_prompt(...):   # notes.txt contains ticket title; branch has new commit
def test_save_captures_stdout_and_feeds_later_steps(...):  # shell "echo https://x/pr/1" save pr_url; next shell `echo "$PR_URL" > out` -> out == url
def test_shell_injection_is_inert(...):  # ticket.title = '$(touch pwned)'; shell 'echo "$TICKET_TITLE" > t' -> t has literal text, no pwned file
def test_scrubbed_secret_not_visible(...): # monkeypatch LINEAR_API_KEY; shell 'test -z "$LINEAR_API_KEY"' passes
def test_missing_binary_is_step_failure(...): # harness cmd ["no-such-cli-xyz"] -> StepFailed
def test_timeout_kills_process_group(...): # shell 'sleep 30 & echo $! > pid; wait', timeout=1 -> StepFailed fast; pid in file no longer alive
def test_nonzero_exit_fails_with_step_number(...): # steps [shell true, shell false] -> StepFailed match "step 2"
```

- [ ] **Step 3: Run** `uv run pytest tests/test_steps.py -v` → FAIL.
- [ ] **Step 4: Implement** the functions above.
- [ ] **Step 5: Run** `uv run pytest -v` → PASS.
- [ ] **Step 6: Commit** `feat: step execution and per-ticket worktrees`

---

### Task 5: Ticket processing + run loop

**Files:**
- Modify: `src/orchestrator/runner.py` (second half)
- Create: `src/orchestrator/linear.py` (Protocol only for now), `tests/fakes.py`
- Test: `tests/test_run.py`

**Interfaces:**
- Consumes: Tasks 2–4.
- Produces:
  - in `linear.py`: `class LinearAPI(Protocol)`: `issues(self, project: str, state: str) -> list[Ticket]`, `set_state(self, ticket: Ticket, state: str) -> None` (raises `StateNotFound` via `state_id`), `comment(self, ticket: Ticket, body: str) -> None`
  - `process(cfg: Config, linear: LinearAPI, project: Project, ticket: Ticket) -> None`
  - `run(cfg: Config, linear: LinearAPI, dry_run: bool = False, out: Callable[[str], None] = print) -> None`
- `tests/fakes.py`: `FakeLinear` holding `{(project, state): [Ticket]}`; `set_state` moves the ticket between lists (calling `state_id` first so missing states raise); records `comments: list[tuple[str, str]]` and `moves: list[tuple[str, str]]`.

Behaviour (`process`):
1. `parse_labels` → `LabelError`, unknown agent, or unknown workflow ⇒ comment reason + move to `failed`; return.
2. Move to `working`. Log file `logdir/<identifier>-<YYYYmmdd-HHMMSS>.log`.
3. `prepare_worktree` + `run_workflow`; `StepFailed` or `subprocess.CalledProcessError` (git) ⇒ comment `"Orchestrator run failed: <reason>\n\nLog: <path>\n\n```\n<last 40 lines>\n```"` + move to `failed`, keep worktree.
4. Success ⇒ comment `render(wf.comment, ctx)` if set; move to `wf.final_state or states.review`; `remove_worktree`.
5. All comments truncated to 10_000 chars.

Behaviour (`run`):
1. Unless `dry_run`: for each project, every `has_agent_label` ticket in `working` ⇒ comment `"Interrupted: the orchestrator stopped mid-run. Move back to Todo to retry."` + move to `failed`.
2. Dry run: per project print `"<project>: <ID> agent=<a> workflow=<w>"` for the one `pick` would choose, `"<project>: <ID> waiting on <IDs>"` for blocked ones, `"<project>: <ID> invalid: <reason>"` for bad labels; touch nothing; return.
3. Loop passes: each pass, per project, `pick` among `has_agent_label` ready tickets and `process` it; stop when a full pass processed nothing.

- [ ] **Step 1: Write failing tests** (configs via `cfg_with` from conftest; fake harness from Task 4)

```python
def test_success_moves_to_review_and_comments(...):  # moves == [("ENG-1","In Progress"),("ENG-1","In Review")]; comment rendered; worktree dir gone
def test_final_state_override(...):                  # wf.final_state="Done" -> last move "Done"
def test_failure_blocks_with_log_tail_and_keeps_worktree(...): # comment contains "Log:" and failing output; worktree dir exists
def test_unknown_agent_label_blocks(...):            # agent:ghost -> comment mentions "ghost"; moves == [("ENG-1","Blocked")]
def test_workflow_label_overrides_project_default(...)
def test_stale_in_progress_reclaimed(...):            # ticket in "In Progress" -> "Interrupted" comment, moved to Blocked
def test_respects_blockers_and_round_robin(...):      # project P1: A, B(blocked by A, unstarted); P2: C -> processes A and C, never B
def test_missing_state_aborts_run(...):               # cfg.states.review = "In Reveiw" -> run raises StateNotFound (ticket not silently left)
def test_dry_run_touches_nothing(...):                # out lines include "agent=claude" and "waiting on A"; fake.moves == []
def test_long_comment_truncated(...):                 # spike-style save of 20k chars -> posted comment len == 10_000
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → PASS.
- [ ] **Step 5: Commit** `feat: ticket processing and run loop`

---

### Task 6: Real Linear client

**Files:**
- Modify: `src/orchestrator/linear.py`
- Test: `tests/test_linear.py`

**Interfaces:**
- Produces: `class LinearError(Exception)`; `class Linear` (implements `LinearAPI`): `__init__(self, api_key: str, url: str = "https://api.linear.app/graphql")`; `_gql(self, query: str, variables: dict) -> dict` (raises `LinearError` on HTTP error or `"errors"` in body); `ticket_from_node(node: dict) -> Ticket` (module-level, pure).

Query (filter server-side; `has_agent_label` filtering happens in runner):

```graphql
query($project: String!, $state: String!) {
  issues(first: 100, filter: {project: {name: {eq: $project}}, state: {name: {eq: $state}}}) {
    nodes { id identifier title description url branchName createdAt
      labels { nodes { name } }
      comments { nodes { body createdAt user { name } } }
      inverseRelations { nodes { type issue { identifier state { type } } } }
      team { states { nodes { id name } } } } } }
```
Mutations: `issueUpdate(id: $id, input: {stateId: $stateId}) { success }`, `commentCreate(input: {issueId: $id, body: $body}) { success }`; `success: false` ⇒ `LinearError`. Blockers = `inverseRelations` nodes with `type == "blocks"`. Null `description`/`user` ⇒ `""` / `"unknown"`.

- [ ] **Step 1: Write failing tests** — `ticket_from_node` on a canned node dict: labels flattened; only `"blocks"` relations become blockers (a `"related"` one is ignored); comments sorted oldest first; null description → `""`; `states` maps name→id. `_gql` with `urllib.request.urlopen` monkeypatched: sends `Authorization: k` (no Bearer) and JSON body; `{"errors": [...]}` → `LinearError`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → PASS.
- [ ] **Step 5: Commit** `feat: Linear GraphQL client`

---

### Task 7: CLI, systemd units, README

**Files:**
- Create: `src/orchestrator/cli.py`, `deploy/orchestrator.service`, `deploy/orchestrator.timer`, `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `load_config`, `Linear`, `run`.
- Produces: `main(argv: list[str] | None = None) -> int` — subcommand `run` with `--dry-run`, `--config PATH` (default `~/.config/orchestrator/config.yaml`); `ConfigError` → message on stderr, exit 2; `LinearError` → message on stderr, exit 1 (systemd marks the run failed).

- [ ] **Step 1: Failing tests** — `main(["run", "--config", bad])` returns 2 and prints the ConfigError; `main(["run", "--dry-run", "--config", good])` with `orchestrator.cli.Linear` monkeypatched to a `FakeLinear` returns 0 and prints the pick line.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement `cli.py`.** **Step 4: Run** `uv run pytest -v` → PASS.
- [ ] **Step 5: Units.** `orchestrator.service`: `Type=oneshot`, `EnvironmentFile=%h/.config/orchestrator/env`, `ExecStart=%h/.local/bin/orchestrator run`. `orchestrator.timer`: `OnBootSec=2min`, `OnUnitInactiveSec=5min`, `[Install] WantedBy=timers.target`.
- [ ] **Step 6: README** — the spec's "Ubuntu setup" section as numbered commands, a "Adding an agent / harness / workflow" section showing the YAML snippets, and the ticket lifecycle (labels, states, blocked-by, re-run by dragging to Todo).
- [ ] **Step 7: Smoke** — `uv run orchestrator run --dry-run --config examples/config.yaml` with `LINEAR_API_KEY=bogus` → exits 1 with a one-line Linear auth error, no traceback, no hang.
- [ ] **Step 8: Commit** `feat: CLI, systemd units, README`

---

## Final verification (manual, on the Ubuntu box)
- `uv run pytest` green.
- Real Linear test project: ticket A `agent:sonnet`, ticket B blocked by A → `orchestrator run --dry-run` shows A picked, B waiting.
- `orchestrator run` on a throwaway repo: A goes Todo → In Progress → In Review, PR has reviewer comments, Linear comment links PR. Comment on the PR, drag A to Todo, run again → new commits on the same PR.
- Set a project's `base` to a nonexistent branch → ticket lands in Blocked with log tail.
- `systemctl --user list-timers` shows the timer; `journalctl --user -u orchestrator` shows runs.
