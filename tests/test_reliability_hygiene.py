"""Tests PR 4 : commandes persistées, coffre serveur, icônes, bornes LLM."""

import asyncio
import os

os.environ.setdefault("APP_SECRET", "test-secret-for-ci-only")
os.environ.setdefault("ORCHESTRATOR_SECRET", "test-orchestrator-secret")

import pytest
from fastapi.testclient import TestClient

import db
import llm_manager
import main
import security
from bots.registry import manager


@pytest.fixture()
def client():
    return TestClient(main.app)


def _session_client(client):
    client.cookies.set("cerveau_session", security.create_session())
    return client


class _FakeConn:
    def __init__(self, state):
        self.state = state

    async def fetch(self, query, *args):
        if "FROM api_keys" in query:
            return list(self.state["keys"])
        return []

    async def fetchrow(self, query, *args):
        if "password_hash" in query:
            return {"value": self.state["pw_hash"]}
        if "INSERT INTO api_keys" in query:
            row = {
                "id": self.state["next_id"],
                "provider": args[0],
                "label": args[1],
                "encrypted_key": args[2],
                "enabled": args[3] if len(args) > 3 else True,
            }
            self.state["next_id"] += 1
            self.state["keys"].append(row)
            return {"id": row["id"]}
        if "FROM api_keys WHERE id" in query:
            for r in self.state["keys"]:
                if r["id"] == args[0]:
                    return r
            return None
        return None

    async def execute(self, query, *args):
        self.state["executes"].append((query, args))
        if query.startswith("UPDATE api_keys SET label"):
            for r in self.state["keys"]:
                if r["id"] == args[2]:
                    r["label"] = args[0]
                    r["enabled"] = args[1]
        return "UPDATE 1"


class _FakeAcquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _FakePool:
    def __init__(self, state):
        self.conn = _FakeConn(state)

    def acquire(self):
        return _FakeAcquire(self.conn)


@pytest.fixture()
def fake_vault(monkeypatch):
    state = {
        "keys": [],
        "next_id": 1,
        "pw_hash": security.hash_password("mot-de-passe-test"),
        "executes": [],
    }
    monkeypatch.setattr(db, "get_pool", lambda: _FakePool(state))
    return state


def test_commande_persistee_et_livree(monkeypatch):
    stored = []

    async def fake_create(bot_key, command, params, source="dashboard"):
        stored.append({"db_id": 42, "bot": bot_key, "command": command,
                       "params": params, "source": source, "created_at": ""})
        return 42

    async def fake_list(bot_key=None):
        return [c for c in stored if bot_key is None or c["bot"] == bot_key]

    delivered = []

    async def fake_mark(ids):
        delivered.extend(ids)
        stored.clear()

    monkeypatch.setattr(db, "create_bot_command_db", fake_create)
    monkeypatch.setattr(db, "list_pending_commands_db", fake_list)
    monkeypatch.setattr(db, "mark_commands_delivered_db", fake_mark)
    manager.pending_commands.pop("bmed", None)

    async def run():
        cmd = await manager.enqueue_command("bmed", "refresh_predictions", {}, source="dashboard")
        assert cmd["db_id"] == 42
        # Simule un redémarrage : la mémoire est vide, la base recharge.
        manager.pending_commands["bmed"] = []
        await manager.load_pending_commands()
        assert len(manager.pending_commands["bmed"]) == 1
        cmds = await manager.pop_commands("bmed")
        assert len(cmds) == 1
        assert cmds[0]["command"] == "refresh_predictions"
        assert delivered == [42]

    asyncio.run(run())


def test_reveal_exige_mot_de_passe(client, fake_vault):
    _session_client(client)
    fake_vault["keys"].append({
        "id": 5, "provider": "groq", "label": "G1",
        "encrypted_key": security.encrypt("gsk-secret-value"), "enabled": True,
    })
    r = client.post("/api/keys/5/reveal", json={"password": "mauvais"})
    assert r.status_code == 403
    r = client.post("/api/keys/5/reveal", json={"password": "mot-de-passe-test"})
    assert r.status_code == 200
    assert r.json()["key"] == "gsk-secret-value"
    # L'ancien GET ne révèle plus rien.
    r = client.get("/api/keys/5/reveal")
    assert r.status_code == 405


def test_sync_coffre_serveur_id_et_pause(client, fake_vault):
    _session_client(client)
    r = client.post("/api/settings/keys", json={"keys_list": [
        {"provider": "groq", "label": "G1", "value": "gsk-abc", "enabled": True},
    ]})
    assert r.status_code == 200
    assert r.json()["ids"] == [1]
    assert fake_vault["keys"][0]["encrypted_key"] != "gsk-abc"
    # Mise en pause par server_id, sans renvoyer la valeur.
    r = client.post("/api/settings/keys", json={"keys_list": [
        {"server_id": 1, "provider": "groq", "label": "G1", "enabled": False},
    ]})
    assert r.status_code == 200
    assert fake_vault["keys"][0]["enabled"] is False


def test_icones_png_generees(client):
    r = client.get("/static/icon-192.png")
    assert r.status_code == 200
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    r = client.get("/static/icon-512.png")
    assert r.status_code == 200
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_analyse_autonome_dedup_par_bot(monkeypatch):
    calls = {"n": 0}

    async def slow_generate(*args, **kwargs):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        return "OK : rien à signaler"

    monkeypatch.setattr(llm_manager, "generate_response", slow_generate)

    async def run():
        payload = {"status": "alerte test"}
        results = await asyncio.gather(
            llm_manager.analyze_bot_event_autonomously("crypto", payload),
            llm_manager.analyze_bot_event_autonomously("crypto", payload),
        )
        assert sorted(r is None for r in results) == [False, True]
        assert calls["n"] == 1

    asyncio.run(run())


def test_appel_fournisseur_borne(monkeypatch):
    async def hanging(*args, **kwargs):
        await asyncio.sleep(10)
        return "jamais"

    monkeypatch.setattr(llm_manager, "_call_openai_format", hanging)
    monkeypatch.setattr(llm_manager, "_LLM_CALL_TIMEOUT_SECONDS", 0.05)

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await llm_manager._call_provider_bounded(
                llm_manager._call_openai_format("groq", "k", "p", "m", "s")
            )

    asyncio.run(run())
