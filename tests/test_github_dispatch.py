"""Tests du déclencheur GitHub (créneaux horaires, aucun appel réseau)."""

import asyncio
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


def test_amigo_retire():
    # Amigo arrêté le 18/12/2026 (mesure terminée, hasard équitable).
    assert all(j["name"] != "amigo" for j in gd.JOBS)


def test_pas_de_double_declenchement():
    fired = {}
    due = gd.due_jobs(_at(12, 0), fired)
    assert [j["name"] for j, _ in due] == ["bmed"]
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
    assert [j["name"] for j, _ in due] == ["actu", "bmed", "autodetails"]


# --- Rattrapage au réveil (créneaux impairs manqués) ---


def test_rattrapage_dernier_creneau_manque_uniquement():
    # Réveil à 10h04 après sommeil : 7h et 9h manqués, seul 9h est
    # rattrapé (un run suffit, cap journalier appliqué par chaque bot),
    # et seulement pour les bots articles, pas BMED.
    cands = gd.catchup_candidates(_at(10, 4), {})
    assert [(j["name"], key) for j, key, _ in cands] == [
        ("actu", "2026-12-17-09"),
        ("autodetails", "2026-12-17-09"),
    ]


def test_rattrapage_fenetre():
    assert gd.catchup_candidates(_at(6, 59), {}) == []  # avant 7h
    assert gd.catchup_candidates(_at(7, 0), {}) == []  # heure pile = normal
    assert [j["name"] for j, _, _ in gd.catchup_candidates(_at(7, 1), {})] == [
        "actu",
        "autodetails",
    ]
    # 91 minutes de retard : trop tard, le créneau de 9h approche.
    assert gd.catchup_candidates(_at(8, 31), {}) == []
    # Après 22h : fenêtre de publication fermée, pas de rattrapage.
    assert gd.catchup_candidates(_at(22, 5), {}) == []


def test_rattrapage_pas_si_deja_dispatche():
    fired = {"actu": "2026-12-17-09", "autodetails": "2026-12-17-07"}
    cands = gd.catchup_candidates(_at(10, 4), fired)
    assert [(j["name"], key) for j, key, _ in cands] == [
        ("autodetails", "2026-12-17-09")
    ]


def _reset_state(monkeypatch):
    monkeypatch.setattr(gd, "_fired", {})
    monkeypatch.setattr(gd, "_last_result", {})


def test_tick_rattrapage_une_seule_fois(monkeypatch):
    _reset_state(monkeypatch)
    calls = []

    async def fake_dispatch(job, token):
        calls.append(job["name"])
        return True, "déclenché (204)"

    async def no_run(job, token, slot_dt):
        return False

    asyncio.run(gd._tick(_at(10, 4), "tok", fake_dispatch, no_run))
    assert calls == ["actu", "autodetails"]
    # Tour suivant : aucun double dispatch du même créneau.
    asyncio.run(gd._tick(_at(10, 5), "tok", fake_dispatch, no_run))
    assert calls == ["actu", "autodetails"]
    assert gd._last_result["actu"]["mode"] == "rattrapage"


def test_tick_rattrapage_inutile_si_run_deja_present(monkeypatch):
    # Un cron GitHub de secours a tiré pendant le sommeil (ou brainbot
    # avait dispatché avant un redémarrage) : pas de double run.
    _reset_state(monkeypatch)
    calls = []

    async def fake_dispatch(job, token):
        calls.append(job["name"])
        return True, "déclenché (204)"

    async def run_exists(job, token, slot_dt):
        return True

    asyncio.run(gd._tick(_at(10, 4), "tok", fake_dispatch, run_exists))
    assert calls == []
    assert gd._fired["actu"] == "2026-12-17-09"


def test_tick_rattrapage_suspendu_si_etat_inconnu(monkeypatch):
    # API GitHub illisible : fail-closed, aucun dispatch, créneau non
    # marqué ; le tour suivant peut encore rattraper.
    _reset_state(monkeypatch)
    calls = []

    async def fake_dispatch(job, token):
        calls.append(job["name"])
        return True, "déclenché (204)"

    async def unknown(job, token, slot_dt):
        return None

    asyncio.run(gd._tick(_at(10, 4), "tok", fake_dispatch, unknown))
    assert calls == []
    assert gd._fired == {}

    async def no_run(job, token, slot_dt):
        return False

    asyncio.run(gd._tick(_at(10, 6), "tok", fake_dispatch, no_run))
    assert calls == ["actu", "autodetails"]


def test_tick_echec_dispatch_non_marque(monkeypatch):
    # Un dispatch en échec n'est pas marqué comme fait : la boucle
    # réessaiera (après vérification des runs pour le rattrapage).
    _reset_state(monkeypatch)

    async def failing_dispatch(job, token):
        return False, "HTTP 500"

    async def no_run(job, token, slot_dt):
        return False

    asyncio.run(gd._tick(_at(10, 4), "tok", failing_dispatch, no_run))
    assert gd._fired == {}
    assert gd._last_result["actu"]["ok"] is False
