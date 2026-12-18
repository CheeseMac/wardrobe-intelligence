"""Embedded development database: PGlite served over the PostgreSQL wire protocol.

PGlite is a WebAssembly build of PostgreSQL. This module starts the small
Node.js host in ``wardrobe_intel/pglite_host`` which opens one PGlite instance
(in memory or on disk) and listens on a loopback TCP port. The rest of the
project then connects with plain psycopg, exactly as it would to a production
PostgreSQL, so no SQL or storage code is specific to the dev database.

Properties of this backend that callers must respect:

* PGlite is a single-connection database. While one connection holds an open
  transaction every other connection waits, so the storage code keeps
  transactions short and opens connections with ``autocommit=True``.
* The socket layer multiplexes all clients onto one backend session: use
  :func:`connect_pglite`, which turns off psycopg's automatic statement
  preparation, so connections do not collide on prepared statement names.
* Only one process may open a given data directory at a time; a lock file
  inside the data directory (``.host.lock``) enforces this and lets other
  commands attach to a running ``db serve`` instead of starting a second host.
* Statement cancellation is not supported by the socket layer.

The Node.js dependencies are pinned in ``pglite_host/package.json`` /
``package-lock.json``; ``node_modules`` is not shipped and is installed with
:meth:`install` (``npm ci``).
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import Connection

#: Directory holding ``host.mjs`` and its ``package.json`` (package data).
HOST_DIR = Path(__file__).resolve().parent.parent / "pglite_host"
MIN_NODE_MAJOR = 18
PGLITE_PACKAGE = "@electric-sql/pglite"
LOCK_NAME = ".host.lock"

#: Fixed credentials PGlite accepts; only reachable on 127.0.0.1.
USER = "postgres"
PASSWORD = "postgres"
DATABASE = "postgres"


class PgliteHostError(RuntimeError):
    """The PGlite host is not installed, cannot start, or is in use elsewhere."""


def node_version(node: str = "node") -> tuple[int, ...] | None:
    """Return the ``node`` version as a tuple, or ``None`` when it cannot run."""
    try:
        result = subprocess.run(
            [node, "--version"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or "").strip()
    if result.returncode != 0 or not text.startswith("v"):
        return None
    try:
        return tuple(int(part) for part in text[1:].split(".")[:3])
    except ValueError:
        return None


def check_prerequisites(node: str = "node", host_dir: Path = HOST_DIR) -> None:
    """Raise :class:`PgliteHostError` with an actionable message if the host cannot run."""
    version = node_version(node)
    if version is None:
        raise PgliteHostError(
            "Node.js was not found. Install Node.js >= "
            f"{MIN_NODE_MAJOR} (https://nodejs.org) and make sure `node` is on PATH."
        )
    if version[0] < MIN_NODE_MAJOR:
        raise PgliteHostError(
            f"Node.js >= {MIN_NODE_MAJOR} is required, found {'.'.join(map(str, version))}."
        )
    if not (host_dir / "node_modules" / PGLITE_PACKAGE / "package.json").exists():
        raise PgliteHostError(
            f"PGlite host dependencies are missing in {host_dir}. "
            "Run `wardrobe-intel db install` (it runs `npm ci` there)."
        )


def install(host_dir: Path = HOST_DIR) -> subprocess.CompletedProcess[str]:
    """Install the pinned host dependencies with ``npm ci`` and return the result.

    No shell is involved and the working directory is fixed, so nothing from the
    caller is interpreted by a command interpreter.
    """
    npm = shutil.which("npm")
    if npm is None:
        raise PgliteHostError("npm was not found on PATH; it ships with Node.js.")
    host_dir = Path(host_dir)
    args = [npm, "install" if not (host_dir / "package-lock.json").exists() else "ci"]
    try:
        return subprocess.run(
            [*args, "--no-audit", "--no-fund"],
            cwd=host_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PgliteHostError(f"npm failed to run: {exc}") from exc


def _pid_alive(pid: int) -> bool:
    """Whether a process with this PID exists (OpenProcess on Windows, signal 0 elsewhere)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_lock(path: Path) -> dict:
    """Read the host lock; an unreadable or half-written file counts as absent."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _popen_options() -> dict:
    # The host owns its shutdown: it is told to stop through stdin, so it must
    # not also receive the terminal's Ctrl+C.
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


@dataclass
class PgliteConfig:
    """Settings for one host process.

    Attributes:
        data_dir: Directory of the on-disk database, or ``None`` for an
            in-memory database that vanishes when the host stops.
        port: Loopback TCP port; ``0`` lets the OS pick a free one.
        startup_timeout: Seconds to wait for the ``ready`` event.
        stop_timeout: Seconds to wait for a graceful shutdown before terminating.
        max_connections: Client connections accepted at once (queries still run one at a time).
        node: Name or path of the Node.js executable.
        host_dir: Directory containing ``host.mjs`` and its dependencies.
    """

    data_dir: Path | None = None
    port: int = 0
    startup_timeout: float = 120.0
    stop_timeout: float = 30.0
    max_connections: int = 4
    node: str = "node"
    host_dir: Path = HOST_DIR

    def __post_init__(self) -> None:
        if not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if self.max_connections < 1:
            raise ValueError("max_connections must be positive")


def dsn_for(port: int) -> str:
    """Libpq URI for the PGlite instance listening on ``port``."""
    return f"postgresql://{USER}:{PASSWORD}@127.0.0.1:{port}/{DATABASE}?sslmode=disable"


def connect_pglite(dsn: str, *, connect_timeout: int = 8) -> Connection:
    """Open a psycopg connection tuned for the PGlite socket layer.

    The socket layer multiplexes every client onto one backend session, so a
    prepared statement left by an earlier connection collides with the name
    psycopg would pick for a later one (``DuplicatePreparedStatement``).
    Automatic statement preparation is therefore disabled. Autocommit keeps
    the connection from sitting in an implicit transaction, which would block
    every other client of the single-connection database.
    """
    return psycopg.connect(
        dsn, autocommit=True, connect_timeout=connect_timeout, prepare_threshold=None
    )


class PgliteHost:
    """Lifecycle of one ``host.mjs`` child process.

    Use as a context manager::

        with PgliteHost(PgliteConfig(data_dir=path)) as host:
            conn = psycopg.connect(host.dsn, autocommit=True)

    For an on-disk database the data directory is locked for the lifetime of
    the host, so a second process cannot corrupt it; see :meth:`find_running`.
    """

    def __init__(self, config: PgliteConfig | None = None) -> None:
        self.config = config or PgliteConfig()
        self._process: subprocess.Popen[str] | None = None
        self._events: queue.Queue[dict] = queue.Queue()
        self._log: deque[str] = deque(maxlen=200)
        self._port: int | None = None
        self._version: str | None = None
        self._lock: Path | None = None

    @property
    def port(self) -> int | None:
        """Loopback port in use, or ``None`` while the host is stopped."""
        return self._port

    @property
    def version(self) -> str | None:
        """``version()`` reported by the database, e.g. ``PostgreSQL 19.0 (PGlite 0.6.3)``."""
        return self._version

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def dsn(self) -> str:
        """Libpq URI of this host; only valid while it is running."""
        if self._port is None:
            raise PgliteHostError("PGlite host is not running")
        return dsn_for(self._port)

    @property
    def log(self) -> list[str]:
        """Last lines written by the host process (for diagnostics)."""
        return list(self._log)

    @staticmethod
    def lock_path(data_dir: Path) -> Path:
        return Path(data_dir) / LOCK_NAME

    @classmethod
    def find_running(cls, data_dir: Path) -> dict | None:
        """Lock info of the live process serving ``data_dir``, or ``None``.

        The result has ``pid`` and ``port`` keys. A lock left behind by a dead
        process is ignored (the next :meth:`start` removes it).
        """
        holder = _read_lock(cls.lock_path(data_dir))
        return holder if _pid_alive(holder.get("pid")) else None

    def start(self) -> PgliteHost:
        """Start the host and block until it reports ``ready``."""
        if self._process is not None:
            raise PgliteHostError("PGlite host is already started")
        config = self.config
        check_prerequisites(config.node, config.host_dir)
        data_dir = config.data_dir.resolve() if config.data_dir is not None else None
        if data_dir is not None:
            self._acquire_lock(data_dir)
        command = [
            config.node,
            "host.mjs",
            "--port",
            str(config.port),
            "--max-connections",
            str(config.max_connections),
        ]
        if data_dir is not None:
            command += ["--data-dir", str(data_dir)]
        try:
            self._process = subprocess.Popen(
                command,
                cwd=config.host_dir,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **_popen_options(),
            )
        except OSError as exc:
            self._release_lock()
            raise PgliteHostError(f"could not start Node.js: {exc}") from exc
        threading.Thread(
            target=self._pump, args=(self._process,), name="pglite-host-log", daemon=True
        ).start()
        try:
            self._wait_until_ready()
        except BaseException:
            self.stop()
            raise
        return self

    def stop(self) -> None:
        """Ask the host to close the database and exit; escalate if it does not."""
        process = self._process
        if process is None:
            return
        self._process = None
        self._port = None
        try:
            if process.poll() is None:
                # Closing stdin is the shutdown request; the host flushes and closes the DB.
                with suppress(OSError, ValueError):
                    process.stdin.close()
                try:
                    process.wait(timeout=self.config.stop_timeout)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        finally:
            # stdout is left to the log thread, which owns it until EOF.
            self._release_lock()

    def __enter__(self) -> PgliteHost:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def _tail(self, lines: int = 15) -> str:
        return "\n".join(list(self._log)[-lines:]).strip()

    def _acquire_lock(self, data_dir: Path) -> None:
        """Take the data-directory lock with its content already in place.

        Creating the lock empty and writing the PID afterwards leaves a window in
        which another process reads an empty file, judges it stale and starts a
        second host on the same data directory. The content is therefore written
        to a private temporary file and hard-linked into place, which fails
        atomically when the lock exists. File systems without hard links fall
        back to create-then-write.
        """
        lock = self.lock_path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pid": os.getpid(), "port": self.config.port})
        for _ in range(3):
            candidate = lock.with_name(f"{lock.name}.{os.getpid()}.tmp")
            candidate.write_text(payload, encoding="utf-8")
            try:
                os.link(candidate, lock)
            except FileExistsError as exc:
                candidate.unlink(missing_ok=True)
                holder = _read_lock(lock)
                if holder and _pid_alive(holder.get("pid")):
                    port = holder.get("port")
                    served = f" on port {port}" if port else ""
                    raise PgliteHostError(
                        f"PGlite data directory is already in use by process "
                        f"{holder['pid']}{served}. One process at a time may open it; "
                        "stop that process or set PGLITE_PORT to attach to it."
                    ) from exc
                if not holder:
                    raise PgliteHostError(
                        f"{lock} exists but cannot be read; refusing to take it over. "
                        "Remove it by hand only after confirming no host is running."
                    ) from exc
                # Left behind by a process that is gone.
                lock.unlink(missing_ok=True)
                continue
            except OSError:
                # No hard links on this file system: fall back to create-then-write.
                candidate.unlink(missing_ok=True)
                self._acquire_lock_exclusive(lock)
                return
            candidate.unlink(missing_ok=True)
            self._lock = lock
            return
        raise PgliteHostError(f"could not lock PGLite data directory {data_dir}")

    def _acquire_lock_exclusive(self, lock: Path) -> None:
        """Fallback lock: exclusive create, then write the payload."""
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise PgliteHostError(
                f"{lock} already exists; one process at a time may open the data directory"
            ) from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "port": self.config.port}, handle)
        self._lock = lock

    def _release_lock(self) -> None:
        if self._lock is None:
            return
        holder = _read_lock(self._lock)
        # Never remove a lock that another process has taken over since.
        if not holder or holder.get("pid") == os.getpid():
            self._lock.unlink(missing_ok=True)
        self._lock = None

    def _pump(self, process: subprocess.Popen[str]) -> None:
        """Forward the host's JSON events to the queue and keep recent output for errors."""
        assert process.stdout is not None
        for line in process.stdout:
            line = line.rstrip("\n")
            self._log.append(line)
            if line.startswith("{"):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    self._events.put(event)
        self._events.put({"event": "eof"})

    def _wait_until_ready(self) -> None:
        assert self._process is not None
        deadline = time.monotonic() + self.config.startup_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PgliteHostError(
                    f"PGlite host did not become ready within "
                    f"{self.config.startup_timeout:g} s. Last output:\n{self._tail()}"
                )
            try:
                event = self._events.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            kind = event.get("event")
            if kind == "ready":
                self._port = int(event["port"])
                self._version = event.get("version")
                if self._lock is not None:
                    # Publish the real port so other processes can attach.
                    self._lock.write_text(
                        json.dumps({"pid": os.getpid(), "port": self._port}), encoding="utf-8"
                    )
                return
            if kind == "eof":
                raise PgliteHostError(
                    "PGlite host exited before it was ready "
                    f"(exit code {self._process.poll()}). Last output:\n{self._tail()}"
                )
            raise PgliteHostError(
                f"PGlite host failed to start: {event.get('message', kind)}"
                f"\nLast output:\n{self._tail()}"
            )
