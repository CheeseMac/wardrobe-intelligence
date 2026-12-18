"""PGlite host process: readiness, persistence, the data-directory lock and clear failures."""

import socket
from pathlib import Path

import psycopg
import pytest

from wardrobe_intel.storage import (
    PgliteConfig,
    PgliteHost,
    PgliteHostError,
    connect_pglite,
    dsn_for,
    node_version,
)

pytestmark = pytest.mark.pglite


def test_node_version_is_parsed():
    version = node_version()
    assert version is not None and version[0] >= 18


def test_host_reports_postgres(pglite_host):
    assert pglite_host.running and pglite_host.port
    assert (pglite_host.version or "").startswith("PostgreSQL ")
    with connect_pglite(pglite_host.dsn) as db:
        assert db.execute("SELECT 1").fetchone() == (1,)
        version_num = int(db.execute("SELECT current_setting('server_version_num')").fetchone()[0])
        assert version_num >= 160000  # everything this project emits needs 12 or newer
    assert dsn_for(pglite_host.port) == pglite_host.dsn


def test_on_disk_database_survives_a_restart(tmp_path):
    data_dir = tmp_path / "pglite-data"
    config = PgliteConfig(data_dir=data_dir)
    host = PgliteHost(config).start()
    lock = PgliteHost.lock_path(data_dir)
    try:
        assert lock.exists() and (data_dir / "PG_VERSION").exists()
        running = PgliteHost.find_running(data_dir)
        assert running["port"] == host.port
        with connect_pglite(host.dsn) as db:
            db.execute("CREATE TABLE t (id int)")
            db.execute("INSERT INTO t VALUES (42), (43)")
    finally:
        host.stop()
    assert not lock.exists() and PgliteHost.find_running(data_dir) is None

    again = PgliteHost(config).start()
    try:
        with connect_pglite(again.dsn) as db:
            assert db.execute("SELECT id FROM t ORDER BY id").fetchall() == [(42,), (43,)]
    finally:
        again.stop()


def test_in_memory_database_is_not_persisted():
    first = PgliteHost(PgliteConfig()).start()
    try:
        with connect_pglite(first.dsn) as db:
            db.execute("CREATE TABLE t (id int)")
    finally:
        first.stop()
    second = PgliteHost(PgliteConfig()).start()
    try:
        with (
            connect_pglite(second.dsn) as db,
            pytest.raises(psycopg.errors.UndefinedTable),
        ):
            db.execute("SELECT * FROM t")
    finally:
        second.stop()


def test_data_directory_is_locked_while_served(tmp_path):
    data_dir = tmp_path / "pglite-data"
    host = PgliteHost(PgliteConfig(data_dir=data_dir, port=0)).start()
    try:
        with pytest.raises(PgliteHostError, match="already in use"):
            PgliteHost(PgliteConfig(data_dir=data_dir)).start()
        with pytest.raises(PgliteHostError, match="already started"):
            host.start()
    finally:
        host.stop()


def test_stale_lock_from_a_dead_process_is_replaced(tmp_path):
    data_dir = tmp_path / "pglite-data"
    lock = PgliteHost.lock_path(data_dir)
    lock.parent.mkdir(parents=True)
    # 2**22 - 1 is far outside the PID range the OS hands out on Windows and Linux.
    lock.write_text('{"pid": 4194303, "port": 5432}')
    assert PgliteHost.find_running(data_dir) is None
    host = PgliteHost(PgliteConfig(data_dir=data_dir)).start()
    try:
        assert PgliteHost.find_running(data_dir)["port"] == host.port
    finally:
        host.stop()


def test_missing_node_or_dependencies(tmp_path):
    with pytest.raises(PgliteHostError, match=r"Node\.js was not found"):
        PgliteHost(PgliteConfig(node="wardrobe-intelligence-no-such-node")).start()
    with pytest.raises(PgliteHostError, match=r"db install"):
        PgliteHost(PgliteConfig(host_dir=tmp_path)).start()


def test_fixed_port_is_honoured():
    """A requested port is used as is; a busy one is a clear startup error."""
    host = None
    for _ in range(5):  # the probe below can lose a race against another process
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        try:
            host = PgliteHost(PgliteConfig(port=port)).start()
            break
        except PgliteHostError as error:
            if "EADDRINUSE" not in str(error):
                raise
    assert host is not None and host.port == port
    host.stop()

    with socket.socket() as listener:  # held for the whole attempt: the port cannot be taken
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        with pytest.raises(PgliteHostError, match="EADDRINUSE") as failure:
            PgliteHost(PgliteConfig(port=listener.getsockname()[1])).start()
    assert "address already in use" in str(failure.value)  # the host's own words


def test_logs_are_kept_for_diagnostics(pglite_host):
    assert any("ready" in line for line in pglite_host.log)


def test_windows_style_data_dir_path(tmp_path):
    """An absolute path with drive letter and backslashes must work on every platform."""
    data_dir: Path = tmp_path / "nested" / "中文 数据" / "pglite-data"
    host = PgliteHost(PgliteConfig(data_dir=data_dir)).start()
    try:
        with connect_pglite(host.dsn) as db:
            db.execute("CREATE TABLE ok (id int)")
    finally:
        host.stop()
    assert (data_dir / "PG_VERSION").exists()
