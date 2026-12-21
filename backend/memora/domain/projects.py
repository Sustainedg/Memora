"""Project display-name and filesystem-name validation rules."""

import re
import unicodedata

#: Name of the private project every new workspace starts with.
INITIAL_PROJECT_NAME = "个人知识库"

PROJECT_NAME = re.compile(r"^[\w][\w .-]{0,63}$", re.UNICODE)
MAX_DISPLAY_LENGTH = 64
MAX_DIRECTORY_BYTES = 255
AGENT_PREFIX = "Agent · "
_ILLEGAL = frozenset('<>:"|?*\\/')
_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)


def _has_control(value: str) -> bool:
    return any(unicodedata.category(character).startswith("C") for character in value)


def _validate_raw(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("项目名称必须是文本")
    if not value or _has_control(value):
        raise ValueError("项目名称不能包含控制字符或空字符")
    if any(character in _ILLEGAL for character in value):
        raise ValueError("项目名称不能包含路径分隔符或跨平台非法字符")
    if value.startswith(("/", "\\")):
        raise ValueError("项目名称不能是绝对路径")
    if re.match(r"^[A-Za-z]:", value):
        raise ValueError("项目名称不能包含盘符")
    if value[-1].isspace() or value[-1] == ".":
        raise ValueError("项目名称不能以空格或点结尾")
    normalized = unicodedata.normalize("NFC", value)
    normalized = " ".join(normalized.strip().split())
    if not normalized or normalized in {".", ".."}:
        raise ValueError("项目名称不能为空或点路径")
    if "." in normalized.split("/") or "\\" in normalized:
        raise ValueError("项目名称不能包含路径段")
    return normalized


def _device_base(name: str) -> str:
    """The Windows device name a file name would resolve to.

    Windows ignores a trailing dot or space in every component and accepts the
    superscript digits ¹²³ in COM/LPT names, so they are normalized here.
    """
    trimmed = name.rstrip(" .")
    base = trimmed.split(".", 1)[0].rstrip(" .")
    base = base.upper()
    for source, target in (("¹", "1"), ("²", "2"), ("³", "3")):
        base = base.replace(source, target)
    return base


def _validate_ordinary_name(normalized: str) -> None:
    if len(normalized) > MAX_DISPLAY_LENGTH or not PROJECT_NAME.fullmatch(normalized):
        raise ValueError(
            "项目名称需为 1–64 个字，只能包含字母、数字、空格、点、下划线或连字符"
        )
    if _device_base(normalized) in _RESERVED:
        raise ValueError("项目名称不能使用系统保留设备名")
    if len(normalized.encode("utf-8")) > MAX_DIRECTORY_BYTES:
        raise ValueError("项目名称的目录字节长度超出限制")


def validate_project_name(value: str) -> str:
    """Normalize a display name and enforce the platform's supported format."""
    name = _validate_raw(value)
    _validate_ordinary_name(name)
    return name


def validate_agent_name(value: str) -> str:
    """Validate the caller-supplied Agent name before adding the fixed prefix."""
    return validate_project_name(value)


def agent_project_name(value: str) -> str:
    """Build the final Agent Project name without passing it through the raw regex."""
    raw = validate_agent_name(value)
    full = f"{AGENT_PREFIX}{raw}"
    if len(full) > MAX_DISPLAY_LENGTH:
        raise ValueError("Agent 项目名称长度超出限制")
    if len(full.encode("utf-8")) > MAX_DIRECTORY_BYTES:
        raise ValueError("Agent 项目目录名超出字节限制")
    return full


def directory_key(value: str) -> str:
    """Return the normalized collision key for a directory name."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def validate_directory_name(value: str) -> str:
    """Validate an already normalized directory name, including Agent names."""
    if (
        not isinstance(value, str)
        or not value
        or value != unicodedata.normalize("NFC", value)
    ):
        raise ValueError("项目目录名必须为已规范化的文本")
    if _has_control(value) or any(character in _ILLEGAL for character in value):
        raise ValueError("项目目录名包含非法字符")
    if value.startswith(AGENT_PREFIX):
        raw = value[len(AGENT_PREFIX) :]
        normalized = _validate_raw(raw)
        if normalized != raw:
            raise ValueError("Agent 项目目录名未规范化")
        if len(value) > MAX_DISPLAY_LENGTH:
            raise ValueError("项目目录名长度超出限制")
        if len(value.encode("utf-8")) > MAX_DIRECTORY_BYTES:
            raise ValueError("项目目录名字节长度超出限制")
        return value
    normalized = _validate_raw(value)
    if normalized != value:
        raise ValueError("项目目录名未规范化")
    _validate_ordinary_name(value)
    return value


def project_directory_identity(raw_name: str) -> tuple[str, str]:
    name = validate_project_name(raw_name)
    return name, directory_key(name)
