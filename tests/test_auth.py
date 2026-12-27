"""Optionale Basic Auth (auth.py) und ihr Einhängen in main."""

import base64
import os
import subprocess
import sys
from pathlib import Path

import bcrypt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth

ROOT = Path(__file__).resolve().parent.parent
# $2y$ wie bei htpasswd, deckt neben $2b$ (bcrypt) auch dieses Format ab
HASH = bcrypt.hashpw(b"geheim", bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$", 1)
ENV = {"MINIOACCESS_AUTH_USER": "admin", "MINIOACCESS_AUTH_HASH": HASH}


def basic(user: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def make_client(env: dict[str, str]) -> TestClient:
    app = FastAPI()

    @app.get("/")
    def index():
        return {"ok": True}

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz():
        return {"status": "ok"}

    creds = auth.credentials_from_env(env)
    if creds:
        app.add_middleware(auth.BasicAuthMiddleware, credentials=creds)
    return TestClient(app)


def test_without_credentials_open():
    assert auth.credentials_from_env({}) is None
    assert make_client({}).get("/").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        basic("admin", "falsch"),
        basic("root", "geheim"),
        basic("admin", "x" * 100),
        {"Authorization": "Basic %%%kaputt"},
        {"Authorization": "Basic " + base64.b64encode(b"ohnedoppelpunkt").decode()},
        {"Authorization": "Bearer abc"},
    ],
)
def test_rejected(headers):
    res = make_client(ENV).get("/", headers=headers)
    assert res.status_code == 401
    assert res.headers["www-authenticate"] == 'Basic realm="minioaccess", charset="UTF-8"'


def test_accepted_and_cached():
    client = make_client(ENV)
    assert client.get("/", headers=basic("admin", "geheim")).status_code == 200
    assert client.get("/", headers=basic("admin", "geheim")).status_code == 200


@pytest.mark.parametrize("path", sorted(auth.OPEN_PATHS))
def test_open_paths(path):
    assert make_client(ENV).get(path).status_code == 200


@pytest.mark.parametrize(
    "env",
    [
        {"MINIOACCESS_AUTH_USER": "admin"},
        {"MINIOACCESS_AUTH_HASH": HASH},
        {"MINIOACCESS_AUTH_USER": "admin", "MINIOACCESS_AUTH_HASH": "geheim"},
        {"MINIOACCESS_AUTH_USER": "admin", "MINIOACCESS_AUTH_HASH": HASH[3:]},
        {"MINIOACCESS_AUTH_USER": "ad:min", "MINIOACCESS_AUTH_HASH": HASH},
    ],
)
def test_misconfiguration_aborts(env):
    with pytest.raises(SystemExit):
        auth.credentials_from_env(env)


def _run_main(tmp_path: Path, env: dict[str, str], script: str = "import main") -> subprocess.CompletedProcess:
    """Importiert main in einem eigenen Prozess, ohne .env/.secenv aus dem Repo (cwd = tmp_path)."""
    (tmp_path / "static").mkdir()
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MINIOACCESS_AUTH_")}
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path, env={**clean, "PYTHONPATH": str(ROOT), **env},
        capture_output=True, text=True, check=False,
    )


def test_main_aborts_on_half_config(tmp_path):
    result = _run_main(tmp_path, {"MINIOACCESS_AUTH_USER": "admin"})
    assert result.returncode != 0
    assert "MINIOACCESS_AUTH_HASH" in result.stderr


def test_main_reads_secenv(tmp_path):
    """Lokaler Start: main liest .secenv, die $ im Hash bleiben erhalten."""
    (tmp_path / ".secenv").write_text(f"MINIOACCESS_AUTH_USER=admin\nMINIOACCESS_AUTH_HASH={HASH}\n")
    result = _run_main(tmp_path, {}, "import main; print(main.AUTH_CREDENTIALS.password_hash.decode())")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == HASH
