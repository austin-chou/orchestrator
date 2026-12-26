from fakes import FakeLinear
from orchestrator import cli
from orchestrator.linear import LinearError

GOOD = """
linear: {api_key: k}
harnesses: {h: {cmd: [echo, "{prompt}"]}}
agents: {fake: {harness: h, model: m}}
workflows: {w: {steps: [{shell: "true"}]}}
projects: [{linear: P, repo: /tmp/nowhere, workflow: w}]
"""


def test_bad_config_exits_2(tmp_path, capsys):
    path = tmp_path / "c.yaml"
    path.write_text("linear: {}\n")
    assert cli.main(["run", "--config", str(path)]) == 2
    assert "api_key" in capsys.readouterr().err


def test_dry_run_prints_pick(tmp_path, capsys, monkeypatch, make_ticket):
    path = tmp_path / "c.yaml"
    path.write_text(GOOD)
    fake = FakeLinear({("P", "Todo"): [make_ticket("A")]})
    monkeypatch.setattr(cli, "Linear", lambda key: fake)
    assert cli.main(["run", "--dry-run", "--config", str(path)]) == 0
    assert "P: A agent=fake workflow=w" in capsys.readouterr().out
    assert fake.moves == []


def test_linear_error_exits_1(tmp_path, capsys, monkeypatch):
    path = tmp_path / "c.yaml"
    path.write_text(GOOD)

    class Broken:
        def issues(self, project, state):
            raise LinearError("Linear API HTTP 401: auth")

    monkeypatch.setattr(cli, "Linear", lambda key: Broken())
    assert cli.main(["run", "--config", str(path)]) == 1
    assert "401" in capsys.readouterr().err
