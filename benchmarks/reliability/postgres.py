"""Opt-in PostgreSQL test cluster. No existing database or DATABASE_URL is used."""

import secrets
import socket
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine


@contextmanager
def postgres_url():
    """Serve a new, empty loopback cluster and clean it up after use."""
    import pgserver

    with TemporaryDirectory(prefix="workflow-pg-") as directory:
        root = Path(directory)
        data = root / "data"
        password = secrets.token_urlsafe(32)
        pwfile = root / "password"
        pwfile.write_text(password)
        pgserver.initdb(
            [
                "--no-locale",
                "--encoding=UTF8",
                "--auth-local=reject",
                "--auth-host=scram-sha-256",
                "--pwfile",
                str(pwfile),
                "-U",
                "postgres",
            ],
            pgdata=data,
        )
        pwfile.unlink()
        host = "127.0.0.1"
        with socket.socket() as sock:
            sock.bind((host, 0))
            port = sock.getsockname()[1]

        url = URL.create("postgresql+asyncpg", "postgres", password, host, port, "postgres")
        try:
            pgserver.pg_ctl(
                ["-w", "-l", str(root / "log"), "-o", f'-k "" -h {host} -p {port}', "start"],
                pgdata=data,
            )
            yield url
        finally:
            if (data / "postmaster.pid").exists():
                pgserver.pg_ctl(["-w", "-m", "fast", "stop"], pgdata=data)


@asynccontextmanager
async def temporary_postgres(pool_size=5):
    """Build the current ORM schema and yield a local AsyncEngine."""
    from app.db.models import Base

    with postgres_url() as url:
        engine = create_async_engine(url, pool_size=pool_size, max_overflow=0)
        try:
            async with engine.begin() as db:
                await db.run_sync(Base.metadata.create_all)
            yield engine
        finally:
            await engine.dispose()
