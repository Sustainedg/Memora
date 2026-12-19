"""Project name validation rules."""

import re

PROJECT_NAME = re.compile(r"^[\w][\w .-]{0,63}$", re.UNICODE)


def validate_project_name(value: str) -> str:
    """Normalize a display name and enforce the platform's supported format."""
    name = " ".join(value.strip().split())
    if not PROJECT_NAME.fullmatch(name) or name in {".", ".."}:
        raise ValueError(
            "项目名称需为 1–64 个字，只能包含字母、数字、空格、点、下划线或连字符"
        )
    return name
