"""Runtime configuration for KnowledgeVault MCP.

Loads optional settings from a local `.env` file without adding any extra
runtime dependency. Existing environment variables always take precedence.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "knowledgevault.db"
DEFAULT_IMPORT_ROOT = PROJECT_ROOT / "sample_notes"
DEFAULT_MAX_IMPORT_BYTES = 1_048_576  # 1 MiB


def load_dotenv_file(env_path: Path | None = None) -> None:
    """Load simple KEY=VALUE entries from a `.env` file if it exists."""

    target = env_path or (PROJECT_ROOT / ".env")
    if not target.is_file():
        return

    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    """Immutable application settings."""

    app_name: str
    log_level: str
    db_path: Path
    import_root: Path
    max_import_bytes: int


def get_settings(
    *,
    db_path: str | Path | None = None,
    import_root: str | Path | None = None,
) -> Settings:
    """Resolve runtime settings from arguments, env vars, and defaults."""

    load_dotenv_file()

    raw_db = str(db_path) if db_path is not None else os.getenv("KNOWLEDGEVAULT_DB_PATH")
    if raw_db == ":memory:":
        resolved_db = Path(":memory:")
    elif raw_db:
        resolved_db = Path(raw_db).expanduser().resolve()
    else:
        resolved_db = DEFAULT_DB_PATH.resolve()

    raw_import = (
        str(import_root)
        if import_root is not None
        else os.getenv("KNOWLEDGEVAULT_IMPORT_ROOT")
    )
    resolved_import = (
        Path(raw_import).expanduser().resolve()
        if raw_import
        else DEFAULT_IMPORT_ROOT.resolve()
    )

    raw_max_bytes = os.getenv("KNOWLEDGEVAULT_MAX_IMPORT_BYTES")
    max_bytes = DEFAULT_MAX_IMPORT_BYTES
    if raw_max_bytes:
        try:
            parsed = int(raw_max_bytes)
            if parsed > 0:
                max_bytes = parsed
        except ValueError:
            pass

    return Settings(
        app_name=os.getenv("KNOWLEDGEVAULT_APP_NAME", "KnowledgeVault MCP"),
        log_level=os.getenv("KNOWLEDGEVAULT_LOG_LEVEL", "INFO").upper(),
        db_path=resolved_db,
        import_root=resolved_import,
        max_import_bytes=max_bytes,
    )
