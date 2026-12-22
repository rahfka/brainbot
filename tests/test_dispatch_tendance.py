"""Dispatch hebdomadaire nailsbypam-tendance : lundi 9 h Paris uniquement."""

from datetime import datetime
from zoneinfo import ZoneInfo

import github_dispatch as gd

PARIS = ZoneInfo("Europe/Paris")


def _job():
    return next(j for j in gd.JOBS if j["name"] == "nailsbypam-tendance")


def test_job_tendance_present():
    job = _job()
    assert job["repo"] == "rahfka/nailsbypam"
    assert job["workflow"] == "tendance.yml"
    assert job["hours"] == [9]
    assert job["weekdays"] == [0]


def test_lundi_9h_du():
    lundi = datetime(2026, 12, 21, 9, 0, tzinfo=PARIS)  # lundi
    assert gd.slot_key(_job(), lundi) == "2026-12-21-09"


def test_mardi_9h_pas_du():
    mardi = datetime(2026, 12, 22, 9, 0, tzinfo=PARIS)
    assert gd.slot_key(_job(), mardi) is None


def test_lundi_10h_pas_du():
    lundi = datetime(2026, 12, 21, 10, 0, tzinfo=PARIS)
    assert gd.slot_key(_job(), lundi) is None


def test_jobs_existants_inchanges():
    actu = next(j for j in gd.JOBS if j["name"] == "actu")
    mercredi = datetime(2026, 12, 23, 7, 0, tzinfo=PARIS)
    assert gd.slot_key(actu, mercredi) == "2026-12-23-07"


def test_provider_pexels_canonique():
    import main

    assert main._canonical_provider("pexels") == "pexels"
    assert main._canonical_provider("pexels_api_key") == "pexels"


def test_provider_pixabay_canonique():
    import main

    assert main._canonical_provider("pixabay") == "pixabay"
    assert main._canonical_provider("pixabay_api_key") == "pixabay"
