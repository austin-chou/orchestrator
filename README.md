# orchestrator

Runs coding agents on Linear tickets. Every few minutes a systemd timer runs
`orchestrator run`, which finds tickets that are ready, runs the agent named on
each ticket through a YAML workflow in its own git worktree, and moves the
ticket along in Linear. Linear is the only state.

## How a ticket flows

| You do in Linear | Orchestrator does |
|---|---|
| Put the ticket in **Todo** with label `agent:<name>` (and optionally `workflow:<name>`) | Picks it up when nothing blocks it |
| — | Moves it to **In Progress**, creates a worktree on the ticket's branch, runs the workflow |
| — | Success: posts the workflow's comment, moves it to **In Review** (or the workflow's `final_state`) |
| — | Failure: comments with the last 40 log lines and the log path, moves it to **Blocked** |
| Review the PR, leave comments, drag back to **Todo** | Continues the same branch and PR; the agent sees ticket and PR comments |

**Label groups.** A label inside a Linear label group reads as `group:name`, so a
label `sonnet` in a group named `agent` works the same as a plain `agent:sonnet`
label (likewise a `workflow` group). Linear allows only one label per group.

**Order.** Tickets wait until every ticket that *blocks* them (Linear "blocked by")
is Done or Canceled. A blocker in In Review still blocks, because new branches start
from `base` and need the blocker merged. Among unblocked tickets, the oldest goes
first. Projects take turns, one ticket each per pass, one ticket running at a time.

**Interrupted runs.** If the machine dies mid-ticket, the next run moves any
agent-labeled ticket left in In Progress to Blocked with an "Interrupted" comment.

## Config

[`src/orchestrator/config.yaml`](src/orchestrator/config.yaml), next to the code. Pass
`--config PATH` to use a different file.

- **harnesses**: how to invoke a CLI. `cmd` is an argv list (no shell); `{prompt}`
  and `{model}` are filled in. `env` is added for that harness only.
- **agents**: what `agent:<name>` means: a harness plus a model.
- **workflows**: a list of steps. `agent:` sends a prompt to the ticket's agent;
  `shell:` runs a bash command. `save: name` captures a step's stdout. Optional
  `comment:` (posted to Linear on success), `final_state:`, and per-step `timeout:`
  (seconds, default 3600).
- **projects**: Linear project name → local clone, `base` branch, default workflow.

Prompts and `comment` use `{{ticket.identifier}}`, `{{ticket.title}}`,
`{{ticket.description}}`, `{{ticket.url}}`, `{{ticket.comments}}`, `{{branch}}`,
`{{base}}` and any saved name. Shell steps never get ticket text pasted into them;
they read env vars instead: `$TICKET_IDENTIFIER $TICKET_TITLE $TICKET_URL $BRANCH $BASE`
plus saved names upper-cased (`save: pr_url` → `$PR_URL`).

`${VAR}` is expanded from the environment in `linear`, `harnesses`, `workdir`,
`logdir` and `projects` (not in workflows). Steps run with `LINEAR_API_KEY` and
`OPENROUTER_API_KEY` removed from their environment (`scrub_env:` to change);
a harness gets back only what its own `env` lists.

### Adding things

A new model through OpenRouter, using Claude Code as the harness:

```yaml
harnesses:
  claude-openrouter:
    cmd: [claude, -p, "{prompt}", --model, "{model}", --dangerously-skip-permissions]
    env: {ANTHROPIC_BASE_URL: https://openrouter.ai/api, ANTHROPIC_AUTH_TOKEN: "${OPENROUTER_API_KEY}", ANTHROPIC_API_KEY: ""}
agents:
  kimi: {harness: claude-openrouter, model: moonshotai/kimi-k2}
```

A different CLI is just another harness: `opencode: {cmd: [opencode, run, --model, "{model}", "{prompt}"]}`.

A workflow that only researches:

```yaml
workflows:
  spike:
    final_state: Done
    steps:
      - agent: "Investigate {{ticket.title}}: {{ticket.description}}. Don't change code. Print findings as markdown."
        save: findings
    comment: "{{findings}}"
```

Check what would run without changing anything: `orchestrator run --dry-run`.

## Ubuntu setup

Agents run with permission prompts off, so give them their own user.

```bash
sudo adduser --disabled-password orchestrator
sudo loginctl enable-linger orchestrator
sudo -iu orchestrator

# tools
curl -LsSf https://astral.sh/uv/install.sh | sh
sudo apt install -y git gh          # as an admin user if orchestrator has no sudo
curl -fsSL https://claude.ai/install.sh | bash
claude                              # log in once with your subscription, then exit
gh auth login
ssh-keygen -t ed25519               # add the public key to GitHub

# project clones, one per Linear project in the config
git clone git@github.com:you/webapp.git ~/code/webapp

# install
git clone <this repo> ~/orchestrator && cd ~/orchestrator
uv tool install --editable .      # editable, so edits to src/orchestrator/config.yaml take effect

# config + secrets
$EDITOR src/orchestrator/config.yaml   # edit projects
mkdir -p ~/.config/orchestrator
printf 'LINEAR_API_KEY=lin_api_...\nOPENROUTER_API_KEY=\n' > ~/.config/orchestrator/env
chmod 600 ~/.config/orchestrator/env
set -a; . ~/.config/orchestrator/env; set +a
orchestrator run --dry-run

# schedule
mkdir -p ~/.config/systemd/user
cp deploy/orchestrator.service deploy/orchestrator.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now orchestrator.timer
```

Logs: `journalctl --user -u orchestrator` for runs, and one file per ticket run in
`~/.local/state/orchestrator/logs/`. Failed runs keep their worktree under
`~/.local/share/orchestrator/worktrees/<ID>` for inspection.

The Linear states named in `linear.states` must exist in each project's team
(add a **Blocked** state if your team doesn't have one).

## Development

```bash
uv run pytest
```
