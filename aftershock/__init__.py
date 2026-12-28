"""aftershock: finds the exact lines a library, API or config change breaks in other code."""
from importlib.metadata import PackageNotFoundError, version

from .api import Line, check
from .contracts import DiffFailed

__all__ = ["DiffFailed", "Line", "check"]

try:
    __version__ = version("aftershock")
except PackageNotFoundError:          # a source tree that was never installed
    __version__ = "0+unknown"
