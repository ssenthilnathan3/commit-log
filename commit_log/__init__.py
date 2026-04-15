from importlib.metadata import PackageNotFoundError, version

__all__ = ["__version__"]

try:
    __version__ = version("commit-log")
except PackageNotFoundError:
    __version__ = "0.1.0.dev0"
