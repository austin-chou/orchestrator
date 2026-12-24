# Linear → Agent Orchestrator — Design

## Context
Austin wants to queue coding work as Linear tickets and have agents do it unattended on a personal Ubuntu LTS box. A ticket is "ready" when it's in Todo and carries an `agent:<name>` label; the orchestrator runs that agent through a YAML-defined workflow (e.g. implement → open PR → leave reviewer comments). Start with Anthropic via the Claude subscription, but agents/harnesses must be plug-and-play (OpenRouter, open models, other CLIs). Minimalist, single machine, personal use. Repo `/Users/austinchou/github/orchestrator` is empty.

## Goals / non-goals / anti-goals
- **Goals:** poll Linear; per project, handle ready tickets one at a time; agent chosen by ticket label; harness + model + env definable in YAML; workflows as YAML step lists.
- **Non-goals:** multi-machine, web UI, parallel ticket execution, queues/DBs, retries/backoff logic, webhook server.
- **Anti-goals:** a plugin framework in code; local state that can drift from Linear; anything that needs more than one YAML file to understand.

## Decisions (made with Austin)
1. **Linear states are the only state.** Ready = state `Todo` + an `agent:*` label. Start → `In Progress`. Success → `In Review` (or workflow's `final_state`). Failure → comment with log tail, move to `Blocked`. Re-run = drag back to Todo. No local DB.
2. **Workflow selection:** project's default workflow in YAML; optional `workflow:<name>` ticket label overrides.
3. **Approach:** Python, one-shot `orchestrator run` triggered by a systemd timer (systemd guarantees no overlap, gives restarts + journald logs). Harnesses are **command templates in YAML**, not code plugins.
4. **Re-runs continue the branch.** If `origin/<branch>` exists, the worktree starts from it (not base). PR creation is idempotent in YAML (`gh pr view ... || gh pr create ...`). Prompts get `{{ticket.comments}}` (Linear comments) and the default workflow tells the agent to read PR review comments via `gh pr view --comments`. Loop: review → comment → drag to Todo → agent pushes more commits to the same PR.

## Builder's calls (check these)
- **Stale In Progress:** systemd prevents overlapping runs, so at the start of each run any `agent:*`-labeled ticket in the `working` state is from a dead run → comment "interrupted" + move to `failed`.
- **Step environment:** steps inherit the process env minus `scrub_env` (default `[LINEAR_API_KEY, OPENROUTER_API_KEY]`); each harness's `env` adds back only what it needs. Agents run with permission prompts off on ticket text, so they shouldn't see the orchestrator's secrets.
- **Ordering is by Linear "blocked by" relations (Austin's call).** A ready ticket is eligible only when every ticket blocking it is in a `completed` or `canceled` state type (any project). Blocked tickets are skipped silently, not marked Blocked. Among eligible tickets, oldest `createdAt` breaks ties. A blocker sitting in In Review does *not* unblock — the dependent branch starts from base, so it needs the blocker merged (Done) first.
- Step timeouts kill the whole process group; Linear comments truncated to ~10k chars.

## Approaches considered
- **Python + systemd timer (chosen):** smallest moving parts; scheduling/overlap/logging delegated to systemd.
- Python daemon with own loop: same code, but we'd own crash recovery and single-instance locking.
- TypeScript + Linear SDK: nicer types, but Node toolchain for ~3 GraphQL calls isn't worth it.
- (Ruled out) Bash — YAML + GraphQL too fragile; code-level harness plugins — YAML templates already cover every CLI harness.

## Using the Claude subscription
Harness `claude` shells out to the Claude Code CLI in headless mode (`claude -p`), logged in once (`claude login`) as the orchestrator's user. This uses the subscription, not API credits. Every other harness is likewise a CLI (opencode, aider, codex…). OpenRouter can be reached either via opencode or by pointing Claude Code at OpenRouter's Anthropic-compatible endpoint with env vars — both are just YAML entries.

## Config — `~/.config/orchestrator/config.yaml`
```yaml
linear:
  api_key: ${LINEAR_API_KEY}
  states: {ready: Todo, working: In Progress, review: In Review, failed: Blocked}

workdir: ~/.local/share/orchestrator/worktrees   # per-ticket git worktrees
logdir:  ~/.local/state/orchestrator/logs

harnesses:                       # how to invoke a CLI; argv list, no shell
  claude:
    cmd: [claude, -p, "{prompt}", --model, "{model}", --dangerously-skip-permissions]
  claude-openrouter:
    cmd: [claude, -p, "{prompt}", --model, "{model}", --dangerously-skip-permissions]
    env: {ANTHROPIC_BASE_URL: https://openrouter.ai/api, ANTHROPIC_AUTH_TOKEN: ${OPENROUTER_API_KEY}, ANTHROPIC_API_KEY: ""}
  opencode:
    cmd: [opencode, run, --model, "{model}", "{prompt}"]

agents:                          # label agent:<name> picks one of these
  claude: {harness: claude, model: opus}
  sonnet: {harness: claude, model: sonnet}
  qwen:   {harness: opencode, model: openrouter/qwen/qwen3-coder}

workflows:
  code-pr-review:
    steps:
      - agent: |
          You are working on Linear ticket {{ticket.identifier}}: {{ticket.title}}
          {{ticket.url}}

          {{ticket.description}}

          Ticket comments:
          {{ticket.comments}}

          Implement this in the current repository. If this branch already has a PR, read its
          review comments with `gh pr view --comments` and address them.
          Commit with clear messages. Do not push.
      - shell: git push -u origin "$BRANCH"
      - shell: |
          gh pr view "$BRANCH" --json url -q .url 2>/dev/null ||
            gh pr create --base "$BASE" --head "$BRANCH" --title "$TICKET_IDENTIFIER: $TICKET_TITLE" --body "Closes $TICKET_URL"
        save: pr_url                       # stdout captured into a variable
      - agent: |
          A PR is open for this branch: {{pr_url}}. Review the diff against {{base}} and use
          `gh pr review --comment` / `gh api` to leave inline comments that help a human reviewer
          understand the change (intent, risky spots, what to test). Don't change code.
    comment: "PR opened: {{pr_url}}"       # posted to Linear on success
  spike:
    final_state: Done
    steps:
      - agent: |
          Investigate {{ticket.identifier}}: {{ticket.title}}

          {{ticket.description}}

          Don't change code. Print your findings as markdown.
        save: findings
    comment: "{{findings}}"

projects:                        # Linear project name → local clone
  - linear: Web App
    repo: ~/code/webapp
    base: main
    workflow: code-pr-review
```

### Rules
- `{{var}}` templating (regex replace, dotted lookup) **only in agent prompts and `comment`**. Vars: `ticket.{identifier,title,description,url,comments}`, `branch`, `base`, plus any `save:` outputs. `ticket.comments` = Linear comments as `author (date): body` lines, oldest first.
- **Shell steps get values as env vars** (`TICKET_IDENTIFIER`, `TICKET_TITLE`, `TICKET_URL`, `BRANCH`, `BASE`, saved vars upper-cased) — never string-substituted — so ticket text can't inject shell. Run via `bash -c` in the worktree.
- Harness `cmd` is an argv list; `{prompt}`/`{model}` substituted per element, no shell. `${VAR}` in config values expanded from environment at load time.
- Every step: cwd = ticket worktree, stdout+stderr appended to the ticket log, default timeout 60 min (`timeout:` per step overrides). Non-zero exit = workflow failure.

## Run loop (`orchestrator run`)
1. Load + validate config (unknown agent/harness/workflow references fail fast).
1b. Reclaim stale tickets: any `agent:*` ticket in `working` → comment "interrupted" + move to `failed`.
2. Round-robin over projects: each pass takes at most one ready, unblocked ticket per project (oldest first among unblocked); repeat passes until a full pass finds nothing. Serial throughout — one ticket running at a time.
3. Per ticket:
   - Parse labels: exactly one `agent:*` (else comment + Blocked); optional `workflow:*`.
   - Move to `working` state.
   - `git -C repo fetch origin` → `git worktree add -B <ticket.branchName> <workdir>/<ID> <start>` where `<start>` = `origin/<branch>` if it exists, else `origin/<base>` (Linear supplies `branchName`). A leftover worktree from a failed run is removed and recreated.
   - Run steps. On success: post `comment` (if any), move to `final_state` or `review`, remove worktree. On failure: comment with last ~40 log lines + log path, move to `failed`, keep worktree for inspection.
4. `orchestrator run --dry-run` prints what it would pick up and with which agent/workflow, touching nothing.

## Linear client (stdlib `urllib`, GraphQL at `https://api.linear.app/graphql`, header `Authorization: <key>`)
- `issues(project_name, state_name)` → issues with `id identifier title description url branchName priority createdAt labels{name} comments{body createdAt user{name}} inverseRelations{nodes{type issue{identifier state{type}}}} team{states{id name}}`, filtered server-side on project + state, client-side on `agent:` label. Used for both `ready` and stale `working` tickets.
- `set_state(issue, state_name)` → resolve id from the issue's `team.states`, `issueUpdate`.
- `comment(issue_id, body)` → `commentCreate`.

## Layout
```
pyproject.toml                 # deps: pyyaml only; entry point `orchestrator`
src/orchestrator/cli.py        # argparse: run [--dry-run] [--config]
src/orchestrator/config.py     # YAML → dataclasses, ${VAR} expansion, validation
src/orchestrator/linear.py     # 3 GraphQL ops
src/orchestrator/runner.py     # loop, worktree, steps, templating
examples/config.yaml
deploy/orchestrator.service    # Type=oneshot, EnvironmentFile=%h/.config/orchestrator/env
deploy/orchestrator.timer      # OnBootSec=2min, OnUnitInactiveSec=5min
tests/                         # pytest
README.md                      # Ubuntu setup steps
docs/superpowers/specs/2026-12-24-orchestrator-design.md   # this design, committed
```

## Ubuntu setup (README)
Dedicated user `orchestrator` (agents run with permission prompts off) → install `uv`, `git`, `gh`, `claude` (and optionally `opencode`) → `claude login`, `gh auth login`, SSH key for git → clone project repos → `uv tool install .` → secrets in `~/.config/orchestrator/env` (`LINEAR_API_KEY`, `OPENROUTER_API_KEY`) → copy units to `~/.config/systemd/user/`, `loginctl enable-linger orchestrator`, `systemctl --user enable --now orchestrator.timer`. Logs: `journalctl --user -u orchestrator` + per-ticket logs in `logdir`.

## Left to the builder
Exact log format, CLI help text, how many log lines go in the failure comment, dataclass shapes, test fixtures.

## Implementation order (TDD)
On approval: commit this design as the spec, then expand these steps into a detailed plan (superpowers:writing-plans) and execute.

1. `config.py` + tests (load example, `${VAR}` expansion, bad references rejected).
2. Templating + label parsing + blocker check/ticket selection (pure functions) + tests (chain A→B→C picks A; B eligible only once A is completed/canceled).
3. `runner.py` step execution with fake harness `cmd: [sh, -c, "echo {prompt} >> notes.txt && git commit -am x"]` against a temp git repo with a bare "origin" + tests (success path, failure path keeps worktree, `save:` capture, env vars in shell steps).
4. `linear.py` with a fake client interface used by runner tests; real client thin enough to verify manually.
5. `cli.py`, `--dry-run`, systemd units, README, example config, commit spec.

## Verification
- `uv run pytest` green.
- `orchestrator run --dry-run` against real Linear with a test project + ticket labeled `agent:sonnet` → shows the ticket, agent, workflow; a second ticket "blocked by" the first is listed as waiting.
- Real run on a throwaway repo: ticket moves Todo → In Progress → In Review, PR exists with reviewer comments, Linear comment has PR link. Break a step (e.g. bad `base`) → ticket lands in Blocked with log tail.
- On Ubuntu: `systemctl --user list-timers` shows the timer; `journalctl --user -u orchestrator` shows runs.
