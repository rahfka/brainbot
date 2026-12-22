"""Coffre brainbot : le fournisseur Unsplash doit être choisissable.

Constat du 19/12/2026 : la clé Unsplash d'AutoDetails a été ajoutée via
« Autre / Custom » (label « unsplash »), faute d'option Unsplash dans le
menu. La distribution cherche provider='unsplash' : une clé en « custom »
n'est jamais servie. Le menu et la normalisation doivent connaître
« unsplash », comme le serveur (main.py) le connaît déjà.
"""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
    encoding="utf-8"
)


def test_option_unsplash_dans_le_menu_fournisseur():
    assert '<option value="unsplash">Unsplash</option>' in HTML


def test_normalisation_connait_unsplash():
    assert "'live_tennis_api', 'unsplash'" in HTML


def test_options_pixabay_pexels_dans_le_menu_fournisseur():
    # Même défaut que Unsplash (19/12) constaté pour Pixabay le 22/12/2026 :
    # sans option dans le menu, la clé part en « custom » et n'est jamais servie.
    assert '<option value="pixabay">Pixabay</option>' in HTML
    assert '<option value="pexels">Pexels</option>' in HTML


def test_normalisation_connait_pixabay_pexels():
    assert "'unsplash', 'pixabay', 'pexels'" in HTML
