"""Strict project-local ProbeLedger configuration."""

from pathlib import Path

import tomllib
from ledgercore import atomic_create_text
from ledgercore.errors import AtomicWriteError
from pydantic import BaseModel, ConfigDict, ValidationError

from probeledger.errors import ProjectError


class ProjectConfig(BaseModel):
    """Versioned canonical configuration stored inside the project checkout."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: int


def load_config(path: Path) -> ProjectConfig:
    """Load and validate an existing project config without creating it.

    post: __return__.schema_version == 1
    """
    if path.is_symlink():
        raise ProjectError(f"ProbeLedger config must not be a symlink: {path}")
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProjectError(f"ProbeLedger config is missing: {path}") from exc
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ProjectError(f"Unable to read ProbeLedger config {path}: {exc}") from exc

    try:
        config = ProjectConfig.model_validate(document)
    except ValidationError as exc:
        raise ProjectError(f"Invalid ProbeLedger config {path}: {exc}") from exc
    if config.schema_version != 1:
        raise ProjectError(
            f"Unsupported ProbeLedger config schema {config.schema_version} at {path}"
        )
    return config


def initialize_config(path: Path) -> ProjectConfig:
    """Create the initial config atomically, or validate the existing one.

    post: __return__.schema_version == 1
    """
    if path.is_symlink():
        raise ProjectError(f"ProbeLedger config must not be a symlink: {path}")
    if path.exists():
        return load_config(path)

    try:
        atomic_create_text(path, "schema_version = 1\n")
    except AtomicWriteError:
        if not path.exists():
            raise
    return load_config(path)
