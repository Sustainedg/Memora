"""Compatibility alias for the platform package that Memora renamed.

Memora renamed the platform package from ``basic_memory_platform`` to
``memora``. An installation that still runs a release published before the
rename imports this module while it upgrades in place, so the shim keeps the
transition working instead of leaving a half-installed platform behind.

New code must import ``memora`` directly. This package is only shipped in the
wheel and is removed in the next major release.
"""

from memora import __version__

__all__ = ["__version__"]
