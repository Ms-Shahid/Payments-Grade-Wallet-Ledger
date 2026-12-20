"""Run HTTP integration tests against a fresh, disposable PostgreSQL database."""

import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import httpx
import psycopg2
from psycopg2 import sql
import pytest
from sqlalchemy.engine import make_url


# Configure before test modules import app.database. Never reuse the supplied
# database: some acceptance tests deliberately truncate and corrupt data.
_base_url = make_url(os.environ["DATABASE_URL"])
_test_name = "wallet_test_" + uuid.uuid4().hex
_admin_url = _base_url.set(drivername="postgresql", database="postgres")
os.environ["DATABASE_URL"] = _base_url.set(database=_test_name).render_as_string(hide_password=False)
os.environ["LLM_PROVIDER"] = "mock"
with socket.socket() as _socket:
    _socket.bind(("127.0.0.1", 0))
    _port = _socket.getsockname()[1]
BASE_URL = f"http://127.0.0.1:{_port}"


@pytest.fixture(scope="session", autouse=True)
def wallet_test_server():
    admin = psycopg2.connect(_admin_url.render_as_string(hide_password=False))
    admin.autocommit = True
    created = False
    server = None
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(_test_name)))
        created = True
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
        with tempfile.TemporaryFile(mode="w+") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(_port)],
                stdout=log, stderr=subprocess.STDOUT,
            )
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and server.poll() is None:
                try:
                    if httpx.get(BASE_URL + "/openapi.json", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                log.seek(0)
                pytest.fail("Test API failed to start:\n" + log.read())
            try:
                yield
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
    finally:
        if server is not None and server.poll() is None:
            server.kill()
            server.wait()
        if created:
            from app.database import engine
            engine.dispose()
            with admin.cursor() as cur:
                cur.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(_test_name)))
        admin.close()
