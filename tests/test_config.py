from pathlib import Path

import pytest

from orchestrator.config import ConfigError, load_config

ENV = {"LINEAR_API_KEY": "k", "OPENROUTER_API_KEY": "or"}

MINIMAL = """
linear: {api_key: "${LINEAR_API_KEY}"}
harnesses:
  h: {cmd: [echo, "{prompt}"], env: {TOKEN: "${OPENROUTER_API_KEY}"}}
agents:
  a: {harness: h, model: m}
workflows:
  w:
    steps:
      - agent: "do {{ticket.title}}"
      - shell: 'echo ${BRANCH}'
projects:
  - {linear: P, repo: ~/code/p, workflow: w}
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def load(tmp_path, text, env=ENV):
    return load_config(write(tmp_path, text), env)


def test_example_config_loads():
    cfg = load_config(Path("src/orchestrator/config.yaml"), ENV)
    assert cfg.agents["claude-5-5"].harness.cmd[0] == "claude"
    assert cfg.agents["claude-5-5"].model == "claude-opus-5-5"
    assert cfg.states.failed == "Blocked"
    assert cfg.projects[0].workflow == "code-pr-review"
    assert cfg.workflows["code-pr-review"].steps[2].save == "pr_url"
    assert cfg.workflows["spike"].final_state == "Done"


def test_env_expansion_in_harness_not_in_workflows(tmp_path):
    cfg = load(tmp_path, MINIMAL)
    assert cfg.agents["a"].harness.env == {"TOKEN": "or"}
    assert cfg.workflows["w"].steps[1].text == "echo ${BRANCH}"


def test_unset_env_var_expands_empty(tmp_path):
    cfg = load(tmp_path, MINIMAL, {"LINEAR_API_KEY": "k"})
    assert cfg.agents["a"].harness.env == {"TOKEN": ""}


def test_defaults(tmp_path):
    cfg = load(tmp_path, MINIMAL)
    assert (cfg.states.ready, cfg.states.working, cfg.states.review, cfg.states.failed) == (
        "Todo", "In Progress", "In Review", "Blocked")
    assert cfg.workdir == Path("~/.local/share/orchestrator/worktrees").expanduser()
    assert cfg.logdir == Path("~/.local/state/orchestrator/logs").expanduser()
    assert cfg.scrub_env == ["LINEAR_API_KEY", "OPENROUTER_API_KEY"]
    assert cfg.projects[0].base == "main"
    assert cfg.projects[0].repo == Path("~/code/p").expanduser()
    assert cfg.workflows["w"].steps[0].timeout == 3600
    assert cfg.workflows["w"].steps[0].kind == "agent"
    assert cfg.workflows["w"].steps[1].kind == "shell"


def test_missing_api_key_rejected(tmp_path):
    with pytest.raises(ConfigError, match="api_key"):
        load(tmp_path, MINIMAL, {})


def test_unknown_harness_rejected(tmp_path):
    with pytest.raises(ConfigError, match="ghost"):
        load(tmp_path, MINIMAL.replace("harness: h", "harness: ghost"))


def test_unknown_project_workflow_rejected(tmp_path):
    with pytest.raises(ConfigError, match="nowf"):
        load(tmp_path, MINIMAL.replace("workflow: w}", "workflow: nowf}"))


def test_step_needs_exactly_one_kind(tmp_path):
    both = MINIMAL.replace('- shell: \'echo ${BRANCH}\'', "- {agent: x, shell: y}")
    with pytest.raises(ConfigError, match="exactly one"):
        load(tmp_path, both)
    neither = MINIMAL.replace('- shell: \'echo ${BRANCH}\'', "- {save: x}")
    with pytest.raises(ConfigError, match="exactly one"):
        load(tmp_path, neither)


def test_unknown_template_var_rejected(tmp_path):
    with pytest.raises(ConfigError, match="ticket.titel"):
        load(tmp_path, MINIMAL.replace("ticket.title", "ticket.titel"))


def test_save_used_before_defined_rejected(tmp_path):
    text = MINIMAL.replace(
        "- agent: \"do {{ticket.title}}\"\n      - shell: 'echo ${BRANCH}'",
        "- agent: \"see {{pr_url}}\"\n      - {shell: echo x, save: pr_url}",
    )
    with pytest.raises(ConfigError, match="pr_url"):
        load(tmp_path, text)


def test_comment_may_use_any_save(tmp_path):
    text = MINIMAL.replace(
        "- shell: 'echo ${BRANCH}'",
        "- {shell: echo x, save: findings}\n    comment: \"{{findings}}\"",
    )
    cfg = load(tmp_path, text)
    assert cfg.workflows["w"].comment == "{{findings}}"
