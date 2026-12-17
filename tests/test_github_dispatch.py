"""Tests du déclencheur GitHub (créneaux horaires, aucun appel réseau)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import github_dispatch as gd

PARIS = ZoneInfo("Europe/Paris")


def _at(h, m):
    return datetime(2026, 12, 17, h, m, tzinfo=PARIS)


def test_actu_due_aux_heures_prevues():
    actu = gd.JOBS[0]
    assert gd.slot_key(actu, _at(7, 0)) is not None
    assert gd.slot_key(actu, _at(21, 0)) is not None
    assert gd.slot_key(actu, _at(8, 0)) is None
    assert gd.slot_key(actu, _at(7, 1)) is None


def test_amigo_toutes_les_15_minutes():
    amigo = gd.JOBS[2]
    for m in (0, 15, 30, 45):
        assert gd.slot_key(amigo, _at(10, m)) is not None
    assert gd.slot_key(amigo, _at(10, 7)) is None


def test_pas_de_double_declenchement():
    fired = {}
    due = gd.due_jobs(_at(12, 0), fired)
    assert [j["name"] for j, _ in due] == ["bmed", "amigo"]
    for job, key in due:
        fired[job["name"]] = key
    assert gd.due_jobs(_at(12, 0), fired) == []


def test_statut_sans_jeton(monkeypatch):
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN", raising=False)
    assert gd.status()["enabled"] is False


def test_autodetails_due_aux_heures_prevues():
    auto = [j for j in gd.JOBS if j["name"] == "autodetails"][0]
    assert auto["repo"] == "rahfka/bot-autodetails"
    assert auto["workflow"] == "cron.yml"
    assert gd.slot_key(auto, _at(7, 0)) is not None
    assert gd.slot_key(auto, _at(21, 0)) is not None
    assert gd.slot_key(auto, _at(8, 0)) is None
    assert gd.slot_key(auto, _at(12, 0)) is None


def test_autodetails_et_actu_ensemble_a_17h():
    due = gd.due_jobs(_at(17, 0), {})
    assert [j["name"] for j, _ in due] == ["actu", "bmed", "amigo", "autodetails"]
