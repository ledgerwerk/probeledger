"""ProbeLedger durable exploratory testing ledger."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("probeledger")
except PackageNotFoundError:
    __version__ = "0+unknown"

__all__ = ["__version__"]
