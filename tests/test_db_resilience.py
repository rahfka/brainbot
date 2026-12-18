"""Résilience base de données (panne du 2026-12-18).

Le quota Supabase épuisé a fait refuser les connexions : brainbot est
tombé en entier, dispatch GitHub compris. Ces tests verrouillent :
- le démarrage en mode dégradé (dispatch créé hors du bloc base),
- des écritures qui ne cassent plus les requêtes des bots,
- un refus propre (DatabaseUnavailable -> 503) côté authentification,
- la cadence d'écriture des scans crypto (5 min, sauf alerte/trade).
"""

import ast
import asyncio
import os
from pathlib import Path

os.environ.setdefault("APP_SECRET", "test-secret-for-ci-only")
os.environ.setdefault("ORCHESTRATOR_SECRET", "test-orchestrator-secret")

import db
from bots import crypto as crypto_bot

MAIN_SRC = Path(__file__).resolve().parents[1] / "main.py"


def _lifespan_tree():
    tree = ast.parse(MAIN_SRC.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan":
            return node
    raise AssertionError("lifespan introuvable")


def test_dispatch_cree_hors_du_bloc_base():
    lifespan = _lifespan_tree()
    try_nodes = [n for n in lifespan.body if isinstance(n, ast.Try)]
    assert try_nodes, "le démarrage base doit être protégé par un try"
    try_src = ast.dump(try_nodes[0])
    assert "init_db" in try_src
    assert "github_dispatch" not in try_src, (
        "le dispatch GitHub ne doit pas dépendre de la base"
    )


def test_health_expose_etat_base():
    src = MAIN_SRC.read_text(encoding="utf-8")
    assert "db.db_status()" in src


class _PoolQuiRefuse:
    def acquire(self):
        raise RuntimeError("quota exceeded (simulé)")


def test_ecriture_evenement_ne_casse_pas_la_requete(monkeypatch):
    monkeypatch.setattr(db, "_pool", _PoolQuiRefuse())
    asyncio.run(db.record_bot_event_db("crypto", {"type": "scan"}))
    assert db.db_status()["ok"] is False


def test_lecture_token_refuse_proprement(monkeypatch):
    monkeypatch.setattr(db, "_pool", _PoolQuiRefuse())
    try:
        asyncio.run(db.get_bot_by_token_hash_db("hash"))
    except db.DatabaseUnavailable:
        pass
    else:
        raise AssertionError("DatabaseUnavailable attendue (fail-closed)")


def test_scan_persist_cadence_5_min():
    calme = {"type": "scan", "pairs": [{"symbol": "BTC"}]}
    assert crypto_bot._should_persist_scan("scan", calme, 1000.0, 0.0) is True
    assert crypto_bot._should_persist_scan("scan", calme, 1000.0, 900.0) is False
    assert crypto_bot._should_persist_scan("scan", calme, 1000.0, 699.0) is True


def test_scan_alerte_et_trade_toujours_persistes():
    alerte = {"type": "scan", "error": "boom"}
    assert crypto_bot._should_persist_scan("scan", alerte, 1000.0, 999.0) is True
    trade = {"type": "trade", "action": "close"}
    assert crypto_bot._should_persist_scan("trade", trade, 1000.0, 999.0) is True


def test_heartbeat_cadence_et_erreur_immediate():
    calme = {"type": "scan"}
    assert crypto_bot._should_persist_heartbeat("OK", calme, 1000.0, 900.0) is False
    assert crypto_bot._should_persist_heartbeat("ERROR", calme, 1000.0, 999.0) is True
