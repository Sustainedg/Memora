"""Thin compatibility forwarding layer to the default BasicMemoryRuntime.

C1/C2 upgrade modules and legacy entry points still call ``memora.manager``.
Every process, lock and maintenance flag lives on the single
``BasicMemoryRuntime`` instance shared with the knowledge engine, so this
module only forwards attribute reads, writes and method calls to it.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import sys
import types

from memora.infrastructure.engines.basic_memory.runtime import (
    BasicMemoryRuntime,
    RuntimeStorage,
    default_runtime,
)

_config_module = importlib.import_module(
    "memora.infrastructure.engines.basic_memory.config_store"
)

_ = BasicMemoryRuntime  # keep the type importable from this compatibility module

_RUNTIME_NAMES = {
    "_api_processes",
    "_ports",
    "_api_locks",
    "_install_lock",
    "_maintenance",
    "_index_users",
    "_install_requested",
    "_platform_update",
    "_switch_maintenance",
    "_switch_operator",
    "_publisher",
    "runtime_python",
    "set_publisher",
    "claim_install",
    "release_install",
    "claim_platform_update",
    "release_platform_update",
    "index_claimed",
    "claim_index",
    "release_index",
    "switch_maintenance_active",
    "enter_switch_maintenance",
    "leave_switch_maintenance",
    "switch_operator",
    "running_engine_keys",
    "terminate_process",
    "runtime_active",
    "running_runtime_url",
    "index_maintenance",
    "workspace_environment",
    "workspace_database_settings",
    "provision_workspace_database",
    "install_or_upgrade",
    "install_candidate_locked",
    "candidate_reservation",
    "install_execution",
    "_install_guard_for_operator",
    "_installing",
    "ensure_api_server",
    "_ensure_api_server",
    "restart_workspace",
    "stop_workspace_apis",
}

_BACKUPS: dict[str, list[tuple[bool, object]]] = {}


def _runtime() -> BasicMemoryRuntime:
    return default_runtime()


def __getattr__(name: str):
    if name == "POSTGRES_ADMIN_URL":
        return _config_module.POSTGRES_ADMIN_URL
    if name in _RUNTIME_NAMES:
        return getattr(_runtime(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _inside_mock_patch() -> bool:
    frame = inspect.currentframe()
    try:
        while frame is not None:
            filename = frame.f_code.co_filename.replace("\\", "/")
            if filename.endswith("unittest/mock.py"):
                return True
            frame = frame.f_back
        return False
    finally:
        del frame


class _ManagerModule(types.ModuleType):
    def __setattr__(self, name: str, value: object) -> None:
        if name == "POSTGRES_ADMIN_URL":
            if _inside_mock_patch():
                _BACKUPS.setdefault("POSTGRES_ADMIN_URL", []).append(
                    (True, _config_module.POSTGRES_ADMIN_URL)
                )
            _config_module.POSTGRES_ADMIN_URL = value  # type: ignore[assignment]
            return
        if name in _RUNTIME_NAMES:
            runtime = _runtime()
            if _inside_mock_patch():
                instance = runtime.__dict__
                _BACKUPS.setdefault(name, []).append(
                    (name in instance, instance.get(name))
                )
            setattr(runtime, name, value)
            return
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name == "POSTGRES_ADMIN_URL":
            stack = _BACKUPS.get("POSTGRES_ADMIN_URL")
            if stack:
                _, previous = stack.pop()
                _config_module.POSTGRES_ADMIN_URL = previous  # type: ignore[assignment]
            else:
                with contextlib.suppress(AttributeError):
                    delattr(_config_module, name)
            return
        if name in _RUNTIME_NAMES:
            runtime = _runtime()
            stack = _BACKUPS.get(name)
            if stack:
                instance, previous = stack.pop()
                if instance:
                    setattr(runtime, name, previous)
                else:
                    runtime.__dict__.pop(name, None)
            else:
                runtime.__dict__.pop(name, None)
            return
        super().__delattr__(name)


sys.modules[__name__].__class__ = _ManagerModule

__all__ = ["RuntimeStorage"]
