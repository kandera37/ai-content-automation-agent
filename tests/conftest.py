import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["APP_TIMEZONE"] = "UTC"
import socket
import pytest
import pytest_asyncio
import db


@pytest_asyncio.fixture(autouse=True)
async def deny_network(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("External networking is forbidden in tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setenv("ALLOW_NETWORK", "0")
    yield


@pytest_asyncio.fixture
async def database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.sqlite3"))
    await db.init_db()
    return tmp_path
