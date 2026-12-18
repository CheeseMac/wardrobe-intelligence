"""Database settings, resolved from the environment for one workspace."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

STANDALONE = "pglite"
ATTACHED = "postgres"
BACKENDS = (STANDALONE, ATTACHED)

#: Loopback port used by ``wardrobe-intel db serve`` when PGLITE_PORT is unset.
DEFAULT_SERVE_PORT = 54329


@dataclass(frozen=True)
class DatabaseConfig:
    """Which database a workspace talks to.

    Attributes:
        backend: ``"pglite"`` (standalone: embedded database, no services) or
            ``"postgres"`` (attached: the Wardrowbe PostgreSQL database).
        pglite_data_dir: On-disk location of the embedded database; ``None``
            means in-memory (tests). Defaults to ``<workspace>/pglite-data``.
        pglite_port: Fixed loopback port for the host, ``0`` lets the OS choose.
            Set it to the port of a running ``db serve`` to attach to that one.
        database_url: psycopg DSN, required in attached mode.
    """

    backend: str = STANDALONE
    pglite_data_dir: Path | None = None
    pglite_port: int = 0
    database_url: str | None = None

    @property
    def standalone(self) -> bool:
        return self.backend == STANDALONE

    @classmethod
    def for_workspace(
        cls,
        workspace: Path,
        env: Mapping[str, str] | None = None,
        *,
        backend: str | None = None,
        port: int | None = None,
    ) -> DatabaseConfig:
        """Resolve the configuration for ``workspace`` from the environment.

        ``DB_BACKEND`` selects the backend (default ``pglite``), ``PGLITE_DATA_DIR``
        overrides the data directory and ``PGLITE_PORT`` fixes the host port;
        explicit keyword arguments win over the environment.
        """
        env = os.environ if env is None else env
        chosen = (backend or env.get("DB_BACKEND") or STANDALONE).strip().lower()
        if chosen not in BACKENDS:
            raise ValueError(f"DB_BACKEND must be one of {', '.join(BACKENDS)}")
        port_text = env.get("PGLITE_PORT", "")
        try:
            resolved_port = int(port or port_text or 0)
        except ValueError as exc:
            raise ValueError("PGLITE_PORT must be an integer") from exc
        if not 0 <= resolved_port <= 65535:
            raise ValueError("PGLITE_PORT must be between 0 and 65535")
        data_dir = env.get("PGLITE_DATA_DIR") or str(Path(workspace) / "pglite-data")
        return cls(
            backend=chosen,
            pglite_data_dir=Path(data_dir).resolve(),
            pglite_port=resolved_port,
            database_url=env.get("DATABASE_URL") or None,
        )
