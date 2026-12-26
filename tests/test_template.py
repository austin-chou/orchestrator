import pytest

from orchestrator.template import TemplateError, render, template_vars


def test_dotted_lookup():
    ctx = {"ticket": {"title": "Fix"}, "branch": "b"}
    assert render("{{ticket.title}} on {{ branch }}", ctx) == "Fix on b"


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
