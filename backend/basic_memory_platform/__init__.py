"""Standalone web control plane for a Basic Memory installation."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

#: The metadata directory that sits next to an installed or unpacked package.
DIST_INFO = "basic_memory_platform-*.dist-info"


def _release_version() -> str | None:
    """The version declared by the metadata next to this package.

    A platform that was upgraded in place runs from a release directory that
    carries its own metadata. That metadata is the version of the running
    code, while the distribution installed in the image is still the older
    one, so the metadata next to the package wins.
    """
    for info in Path(__file__).resolve().parent.parent.glob(DIST_INFO):
        try:
            text = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith("Version:"):
                return line.split(":", 1)[1].strip()
    return None


def _package_version() -> str:
    """The version of the running platform."""
    release = _release_version()
    if release:
        return release
    try:
        return version("basic-memory-platform")
    except PackageNotFoundError:  # pragma: no cover - running from a source checkout
        return "0.0.0"


__version__ = _package_version()

__all__ = ["__version__"]
