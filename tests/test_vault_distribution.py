"""Tests PR 2 : coffre et distribution des clés.

Couvre : liste blanche de providers (aucune fuite de variable
d'environnement), capability obligatoire et fail-closed, une seule clé
par réponse, providers financiers exclus, tokens par bot, proxy LLM.
"""

import os

os.environ.setdefault("APP_SECRET", "test-app-secret")
os.environ.setdefault("ORCHESTRATOR_SECRET", "test-orchestrator-secret")

import pytest
from fastapi.testclient import TestClient

import db
import llm_manager
import main
import security

client = TestClient(main.app)

BOT_TOKEN = "bb_testtoken"
TOKEN_HEADERS = {"X-Bot-Token": BOT_TOKEN}


# ─── Liste blanche environnement ────────────────────────────────────────────

def test_provider_libre_ne_fuite_aucune_variable(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://secret")
    monkeypatch.setenv("APP_SECRET", "secret-app")
    monkeypatch.setenv("ORCHESTRATOR_SECRET", "secret-orch")
    monkeypatch.setenv("BRAIN_TOKEN", "secret-brain")
    for prov in ("database", "app", "orchestrator", "brain", "inconnu"):
        assert db.get_env_keys_for_provider(prov) == []


def test_provider_connu_suffixes_numeriques_uniquement(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "cle-1")
    monkeypatch.setenv("GEMINI_API_KEY_2", "cle-2")
    monkeypatch.setenv("GEMINI_API_KEY_EVIL", "ne-doit-pas-sortir")
    monkeypatch.setenv("GEMINI_SECRET", "ne-doit-pas-sortir-non-plus")
    keys = db.get_env_keys_for_provider("gemini")
    assert keys == ["cle-1", "cle-2"]


def test_canonical_provider():
    assert main._canonical_provider("database") is None
    assert main._canonical_provider("app") is None
    assert main._canonical_provider("football") == "football_data"
    assert main._canonical_provider("gemini_api_key") == "gemini"
    assert main._canonical_provider("hyperliquid") == "hyperliquid"
    assert main._canonical_provider("hyperliquid_secret") == "hyperliquid"


# ─── Fakes base de données ──────────────────────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch):
    state = {"caps": {}, "log": [], "tokens": {}}

    async def fake_get_bot_by_token_hash(token_hash):
        return "crypto" if token_hash == main._hash_bot_token(BOT_TOKEN) else None

    async def fake_get_caps(bot_key):
        return list(state["caps"].get(bot_key, []))

    async def fake_log(bot_key, provider, granted, reason=""):
        state["log"].append((bot_key, provider, granted, reason))

    async def fake_heartbeat(bot_key, status="OK", summary="", metrics=None, last_error=None):
        return None

    async def fake_keys(provider):
        return ["cle-principale", "cle-secondaire"] if provider == "groq" else []

    monkeypatch.setattr(db, "get_pool", lambda: object())
    monkeypatch.setattr(db, "get_bot_by_token_hash_db", fake_get_bot_by_token_hash)
    monkeypatch.setattr(db, "get_bot_capabilities_db", fake_get_caps)
    monkeypatch.setattr(db, "log_key_access_db", fake_log)
    monkeypatch.setattr(db, "upsert_heartbeat_db", fake_heartbeat)
    monkeypatch.setattr(llm_manager, "get_keys_for_provider", fake_keys)
    return state


# ─── request-key ────────────────────────────────────────────────────────────

def test_request_key_sans_token_refuse(fake_db):
    r = client.get("/api/bots/request-key", params={"provider": "groq"})
    assert r.status_code == 401


def test_request_key_secret_partage_refuse(fake_db):
    r = client.get(
        "/api/bots/request-key",
        params={"provider": "groq"},
        headers={"Authorization": "Bearer test-orchestrator-secret"},
    )
    assert r.status_code == 403


def test_request_key_sans_capability_refuse(fake_db):
    r = client.get("/api/bots/request-key", params={"provider": "groq"}, headers=TOKEN_HEADERS)
    assert r.status_code == 403
    assert fake_db["log"][-1][2] is False


def test_request_key_auto_sans_capability_refuse(fake_db):
    r = client.get("/api/bots/request-key", headers=TOKEN_HEADERS)
    assert r.status_code == 403


def test_request_key_financier_exclu(fake_db):
    fake_db["caps"]["crypto"] = ["hyperliquid"]
    r = client.get("/api/bots/request-key", params={"provider": "hyperliquid"}, headers=TOKEN_HEADERS)
    assert r.status_code == 403


def test_request_key_provider_inconnu(fake_db):
    fake_db["caps"]["crypto"] = ["groq"]
    r = client.get("/api/bots/request-key", params={"provider": "database"}, headers=TOKEN_HEADERS)
    assert r.status_code == 400


def test_request_key_une_seule_cle(fake_db):
    fake_db["caps"]["crypto"] = ["groq"]
    r = client.get("/api/bots/request-key", params={"provider": "groq"}, headers=TOKEN_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["key"] == "cle-principale"
    assert data["provider"] == "groq"
    assert data["bot"] == "crypto"
    assert "keys" not in data  # plus jamais la liste complète
    assert fake_db["log"][-1][2] is True


def test_request_key_bot_declare_mismatch(fake_db):
    fake_db["caps"]["crypto"] = ["groq"]
    r = client.get(
        "/api/bots/request-key",
        params={"provider": "groq", "bot": "bmed"},
        headers=TOKEN_HEADERS,
    )
    assert r.status_code == 403


# ─── delegate ───────────────────────────────────────────────────────────────

def test_delegate_sans_capability_refuse(fake_db):
    r = client.post("/api/vault/delegate", json={"provider": "groq"}, headers=TOKEN_HEADERS)
    assert r.status_code == 403


def test_delegate_avec_capability(fake_db):
    fake_db["caps"]["crypto"] = ["groq"]
    r = client.post("/api/vault/delegate", json={"provider": "groq"}, headers=TOKEN_HEADERS)
    assert r.status_code == 200
    assert r.json()["bot"] == "crypto"
    assert r.json()["token"]


# ─── Proxy LLM ──────────────────────────────────────────────────────────────

def test_proxy_sans_capability_refuse(fake_db):
    r = client.post("/api/llm/chat", json={"prompt": "bonjour"}, headers=TOKEN_HEADERS)
    assert r.status_code == 403


def test_proxy_repond_sans_exposer_la_cle(fake_db, monkeypatch):
    fake_db["caps"]["crypto"] = ["groq"]

    async def fake_call(provider, key, prompt, model, system_prompt, history=None):
        assert key == "cle-principale"
        return "réponse du modèle"

    monkeypatch.setattr(llm_manager, "_call_openai_format", fake_call)
    r = client.post("/api/llm/chat", json={"prompt": "bonjour"}, headers=TOKEN_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["response"] == "réponse du modèle"
    assert data["provider"] == "groq"
    assert "cle-principale" not in r.text


def test_proxy_prompt_trop_long(fake_db):
    fake_db["caps"]["crypto"] = ["groq"]
    r = client.post("/api/llm/chat", json={"prompt": "x" * 9000}, headers=TOKEN_HEADERS)
    assert r.status_code == 400


# ─── Tokens par bot (admin) ─────────────────────────────────────────────────

def test_creation_token_exige_session(fake_db):
    r = client.post("/api/bots/tokens", json={"bot_key": "crypto"})
    assert r.status_code == 401


def test_creation_token_hash_en_base(fake_db, monkeypatch):
    captured = {}

    async def fake_create(bot_key, token_hash, label=""):
        captured["bot_key"] = bot_key
        captured["token_hash"] = token_hash
        return 42

    monkeypatch.setattr(db, "create_bot_token_db", fake_create)
    client.cookies.set("cerveau_session", security.create_session())
    try:
        r = client.post("/api/bots/tokens", json={"bot_key": "crypto", "label": "render"})
    finally:
        client.cookies.clear()
    assert r.status_code == 200
    data = r.json()
    assert data["token"].startswith("bb_")
    assert captured["token_hash"] == main._hash_bot_token(data["token"])
    assert captured["token_hash"] != data["token"]


def test_creation_token_bot_inconnu(fake_db):
    client.cookies.set("cerveau_session", security.create_session())
    try:
        r = client.post("/api/bots/tokens", json={"bot_key": "bot-inexistant"})
    finally:
        client.cookies.clear()
    assert r.status_code == 400
