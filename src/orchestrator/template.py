"""Tiny {{dotted.name}} templating for agent prompts and Linear comments."""

import re
from typing import Any, Mapping

PATTERN = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")


class TemplateError(Exception):
    pass


def _lookup(ctx: Mapping[str, Any], name: str) -> Any:
    value: Any = ctx
    for part in name.split("."):
        if not isinstance(value, Mapping) or part not in value:
            raise TemplateError(f"unknown template variable: {name}")
        value = value[part]
    return value


def render(text: str, ctx: Mapping[str, Any]) -> str:
    # One pass, so values that contain {{...}} are never expanded again.
    def sub(m: re.Match) -> str:
        value = _lookup(ctx, m.group(1))
        return "" if value is None else str(value)

    return PATTERN.sub(sub, text)


def template_vars(text: str) -> set[str]:
    return set(PATTERN.findall(text))
