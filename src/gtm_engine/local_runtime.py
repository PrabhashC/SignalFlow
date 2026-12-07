"""Optional native demo database; durable data, disposable Unix socket only."""

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import make_url


@contextmanager
def local_database(path: Path):
    try:
        import fasteners
        import pgserver
        from pgserver.postgres_server import PostgresServer
    except ImportError:
        raise RuntimeError("Install the local-postgres extra before native startup") from None
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(path.iterdir()) and not (path / "PG_VERSION").exists():
        raise RuntimeError("Existing database directory is incomplete; refusing to overwrite it")
    # PostgreSQL Unix socket paths have a small length limit; only the socket is temporary.
    suffix = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    socket = Path(
        f"/private/tmp/sf-socket-{os.getuid()}-{suffix}"
        if os.name != "nt"
        else str(path / "socket")
    )
    if socket.is_symlink():
        raise RuntimeError("Refusing a symlinked database socket directory")
    socket.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt" and socket.stat().st_uid != os.getuid():
        raise RuntimeError("Socket directory belongs to a different user")
    socket.chmod(0o700)
    PostgresServer.runtime_path = socket
    PostgresServer._lock = fasteners.InterProcessLock(str(path.parent / "postgres.lock"))
    server = pgserver.get_server(path, cleanup_mode="stop")
    try:
        yield (
            make_url(server.get_uri())
            .set(drivername="postgresql+psycopg")
            .render_as_string(hide_password=False)
        )
    finally:
        server.cleanup()
