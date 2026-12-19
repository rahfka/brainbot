"""Tokens par bot sur les endpoints propres à chaque satellite (19/12/2026).

Un satellite peut authentifier ses propres endpoints (événements,
commandes, prédictions BMED) avec son token, sans détenir le secret
partagé. Le secret orchestrateur reste accepté pendant la transition.
"""

import os

os.environ.setdefault("APP_SECRET", "test-app-secret")
os.environ.setdefault("ORCHESTRATOR_SECRET", "test-orchestrator-secret")

import pytest
from fastapi.testclient import TestClient

import db
import main

client = TestClient(main.app)

TOKENS = {"tok-actu": "actu", "tok-bmed": "bmed", "tok-nails": "nailsbypam"}


@pytest.fixture
def fake_tokens(monkeypatch):
    async def fake_get_bot_by_token_hash(token_hash):
        for raw, bot_key in TOKENS.items():
            if main._hash_bot_token(raw) == token_hash:
                return bot_key
        return None

    monkeypatch.setattr(db, "get_bot_by_token_hash_db", fake_get_bot_by_token_hash)
    monkeypatch.setattr(db, "get_pool", lambda: object())

    async def fake_heartbeat(*args, **kwargs):
        return None

    monkeypatch.setattr(db, "upsert_heartbeat_db", fake_heartbeat)


def test_event_avec_token_du_bot(fake_tokens):
    res = client.post(
        "/api/bots/actu/event",
        json={"event_type": "test", "summary": "ping"},
        headers={"X-Bot-Token": "tok-actu"},
    )
    assert res.status_code == 200


def test_event_token_autre_bot_refuse(fake_tokens):
    res = client.post(
        "/api/bots/actu/event",
        json={"event_type": "test"},
        headers={"X-Bot-Token": "tok-bmed"},
    )
    assert res.status_code == 403


def test_event_secret_orchestrateur_toujours_accepte(fake_tokens):
    res = client.post(
        "/api/bots/actu/event",
        json={"event_type": "test"},
        headers={"X-Orchestrator-Secret": "test-orchestrator-secret"},
    )
    assert res.status_code == 200


def test_event_sans_auth_refuse(fake_tokens):
    res = client.post("/api/bots/actu/event", json={"event_type": "test"})
    assert res.status_code == 401


def test_predictions_token_bmed(fake_tokens):
    res = client.post(
        "/api/predictions",
        json={"predictions": [], "count": 0},
        headers={"X-Bot-Token": "tok-bmed"},
    )
    assert res.status_code == 200


def test_predictions_token_actu_refuse(fake_tokens):
    res = client.post(
        "/api/predictions",
        json={"predictions": [], "count": 0},
        headers={"X-Bot-Token": "tok-actu"},
    )
    assert res.status_code == 403


def test_commandes_token_du_bot(fake_tokens):
    res = client.get("/api/bots/nailsbypam/commands", headers={"X-Bot-Token": "tok-nails"})
    assert res.status_code == 200
    res = client.get("/api/bots/nailsbypam/commands", headers={"X-Bot-Token": "tok-actu"})
    assert res.status_code == 403


def test_report_token_du_bot_declare(fake_tokens):
    res = client.post(
        "/api/report",
        json={"bot": "bmed", "status": "ok", "message": "ping"},
        headers={"X-Bot-Token": "tok-bmed"},
    )
    assert res.status_code == 200
    res = client.post(
        "/api/report",
        json={"bot": "actu", "status": "ok", "message": "ping"},
        headers={"X-Bot-Token": "tok-bmed"},
    )
    assert res.status_code == 403
