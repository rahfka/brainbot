"""Tests PR 1 — sécurité fail-closed de brainbot.

Vérifient : secret orchestrateur obligatoire et en en-tête uniquement,
APP_SECRET obligatoire en production, setup admin protégé par token
d'installation, et limite de tentatives sur le login.
"""

import asyncio
import inspect
import os
from contextlib import asynccontextmanager

os.environ.setdefault("APP_SECRET", "test-app-secret-0123456789")
os.environ.setdefault("ORCHESTRATOR_SECRET", "test-orchestrator-secret")

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
import security  # noqa: E402
from bots import crypto as crypto_bot  # noqa: E402

client = TestClient(main.app)


# --- Secret orchestrateur : fail-closed, en-têtes uniquement ---


def test_orchestrator_secret_absent_refuses(monkeypatch):
    monkeypatch.setattr(main, "ORCHESTRATOR_SECRET", "")
    with pytest.raises(HTTPException) as exc:
        main._verify_orchestrator_secret(
            authorization=None,
            x_orchestrator_secret=None,
            x_brain_token=None,
            x_api_key=None,
        )
    assert exc.value.status_code == 503


def test_orchestrator_secret_header_accepted(monkeypatch):
    monkeypatch.setattr(main, "ORCHESTRATOR_SECRET", "s3cret")
    # En-tête dédié
    main._verify_orchestrator_secret(
        authorization=None,
        x_orchestrator_secret="s3cret",
        x_brain_token=None,
        x_api_key=None,
    )
    # Bearer
    main._verify_orchestrator_secret(
        authorization="Bearer s3cret",
        x_orchestrator_secret=None,
        x_brain_token=None,
        x_api_key=None,
    )


def test_orchestrator_secret_wrong_refused(monkeypatch):
    monkeypatch.setattr(main, "ORCHESTRATOR_SECRET", "s3cret")
    with pytest.raises(HTTPException) as exc:
        main._verify_orchestrator_secret(
            authorization=None,
            x_orchestrator_secret="mauvais",
            x_brain_token=None,
            x_api_key=None,
        )
    assert exc.value.status_code == 401


def test_secret_never_accepted_from_url():
    # Aucun paramètre d'URL (secret/token en Query) ne doit subsister.
    for fn in (main._verify_orchestrator_secret, crypto_bot._verify_crypto_secret):
        params = inspect.signature(fn).parameters
        assert "secret" not in params
        assert "token" not in params
    assert list(inspect.signature(main._extract_secret).parameters) == [
        "authorization",
        "x_orchestrator_secret",
        "x_brain_token",
        "x_api_key",
    ]


def test_crypto_secret_absent_refuses(monkeypatch):
    monkeypatch.setattr(crypto_bot, "ORCHESTRATOR_SECRET", "")
    with pytest.raises(HTTPException) as exc:
        crypto_bot._verify_crypto_secret(
            authorization=None,
            x_orchestrator_secret=None,
            x_brain_token=None,
            x_api_key=None,
        )
    assert exc.value.status_code == 503


def test_startup_refused_without_orchestrator_secret(monkeypatch):
    monkeypatch.setattr(main, "ORCHESTRATOR_SECRET", "")

    async def _enter():
        async with main.lifespan(main.app):
            pass

    with pytest.raises(RuntimeError):
        asyncio.run(_enter())


# --- APP_SECRET : obligatoire en production ---


def test_app_secret_required_in_production(monkeypatch):
    monkeypatch.delenv("APP_SECRET", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgres://example.invalid/db")
    monkeypatch.setattr(security, "_fallback_secret", None)
    with pytest.raises(RuntimeError):
        security._get_app_secret()


def test_app_secret_fallback_only_outside_production(monkeypatch):
    monkeypatch.delenv("APP_SECRET", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(security, "_fallback_secret", None)
    with pytest.warns(RuntimeWarning):
        assert security._get_app_secret()


def test_app_secret_from_env(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "valeur-env")
    assert security._get_app_secret() == "valeur-env"


# --- Setup admin : token d'installation obligatoire ---


def test_setup_disabled_without_setup_token(monkeypatch):
    monkeypatch.delenv("BRAINBOT_SETUP_TOKEN", raising=False)
    resp = client.post("/api/auth/setup", json={"password": "motdepasse-test"})
    assert resp.status_code == 503


def test_setup_wrong_token_refused(monkeypatch):
    monkeypatch.setenv("BRAINBOT_SETUP_TOKEN", "token-installation")
    resp = client.post(
        "/api/auth/setup",
        json={"password": "motdepasse-test"},
        headers={"X-Setup-Token": "mauvais"},
    )
    assert resp.status_code == 403


def test_setup_correct_token_reaches_db_check(monkeypatch):
    monkeypatch.setenv("BRAINBOT_SETUP_TOKEN", "token-installation")
    resp = client.post(
        "/api/auth/setup",
        json={"password": "motdepasse-test"},
        headers={"X-Setup-Token": "token-installation"},
    )
    # Token accepté : l'échec suivant est l'absence de base en test (503 DB),
    # pas un refus d'installation (403) ni un setup désactivé.
    assert resp.status_code == 503
    assert "Base de données" in resp.json()["detail"]


# --- Login : limite de tentatives ---


class _FakeConn:
    def __init__(self, row):
        self._row = row

    async def fetchrow(self, query, *args):
        return self._row


class _FakePool:
    def __init__(self, row):
        self._row = row

    @asynccontextmanager
    async def acquire(self):
        yield _FakeConn(self._row)


def test_login_rate_limit(monkeypatch):
    hashed = security.hash_password("bon-mot-de-passe")
    monkeypatch.setattr(main.db, "get_pool", lambda: _FakePool({"value": hashed}))
    main._LOGIN_FAILURES.clear()

    for _ in range(main.LOGIN_MAX_FAILURES):
        resp = client.post("/api/auth/login", json={"password": "mauvais"})
        assert resp.status_code == 401

    resp = client.post("/api/auth/login", json={"password": "mauvais"})
    assert resp.status_code == 429

    # Même le bon mot de passe est refusé pendant la fenêtre de blocage.
    resp = client.post("/api/auth/login", json={"password": "bon-mot-de-passe"})
    assert resp.status_code == 429

    main._LOGIN_FAILURES.clear()
    resp = client.post("/api/auth/login", json={"password": "bon-mot-de-passe"})
    assert resp.status_code == 200
