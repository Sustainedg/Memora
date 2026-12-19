"""Compatibility entry point for releases published before the rename.

A platform that upgrades in place hands control to the new release with
``python -m basic_memory_platform.cli``. The new release ships this module,
so the hand-over lands on the renamed package instead of failing.
"""

from memora.cli import main as _main

__all__ = ["main"]


def main() -> None:
    """Run the rename target under the pre-rename command name."""
    _main("basic-memory-platform")


if __name__ == "__main__":
    main()
