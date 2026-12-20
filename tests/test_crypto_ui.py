"""Tests PR B : vue crypto v2 (position, limites, journal en R)."""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
    encoding="utf-8"
)


def test_blocs_v2_presents():
    assert 'id="crypto-position-box"' in HTML
    assert 'id="crypto-limits-box"' in HTML
    assert 'id="crypto-journal-box"' in HTML
    assert "renderCryptoV2" in HTML


def test_donnees_reelles_du_bot():
    # Champs réellement émis par mon-bot-crypto dans ses rapports de scan.
    assert "daily_state" in HTML
    assert "trade_journal_recent" in HTML
    assert "active_position_meta" in HTML
    assert "daily_start_equity" in HTML


def test_anciens_libelles_retires():
    assert "HTF + ADX" not in HTML
    assert "1D · 4H · 15m" in HTML
    assert 'id="risk-pos">0/2' not in HTML
    assert "Risque / trade" in HTML


def test_heures_journal_en_heure_de_paris():
    # Défaut du 2026-12-19 : les heures du journal crypto suivaient le
    # fuseau du navigateur (UTC dans le navigateur de contrôle) au lieu
    # de l'heure de Paris demandée. La conversion doit être explicite
    # (Europe/Paris, DST géré par Intl) et seulement à l'affichage :
    # j.ts est un epoch en secondes émis par mon-bot-crypto.
    assert "const CRYPTO_TIME_ZONE = 'Europe/Paris'" in HTML
    assert "timeZone: CRYPTO_TIME_ZONE" in HTML
    assert "formatParisDateTime(parseCryptoInstant(j.ts))" in HTML
    assert "heures Paris" in HTML
    # Ancien formatage sans fuseau explicite : retiré.
    assert "toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })" not in HTML
    assert "new Date(Number(j.ts) * 1000)" not in HTML


def test_heure_scan_en_heure_de_paris():
    # L'en-tête de scan et l'heure des paires suivies passent par le
    # même formatage Paris (chaînes « … UTC » de brainbot converties
    # une seule fois, à l'affichage).
    assert "formatCryptoTimeParis(rawNowTime)" in HTML
    assert "formatCryptoTimeParis(pairPayload.timestamp)" in HTML
    assert "new Date().toTimeString().slice(0, 8)" not in HTML.split("function handleCryptoMessage")[1].split("function ")[0]


def test_compteur_victoires_session_derive_du_journal():
    # Défaut du 2026-12-19 : le compteur de victoires de session
    # affichait 0 gagnant malgré des trades gagnants, car le bot crypto
    # n'émet aucun champ « wins ». Les victoires doivent être dérivées
    # du journal du jour (net_usdc > 0), jour UTC du bot.
    assert "function deriveSessionWins(data)" in HTML
    assert "ds.trade_journal" in HTML
    assert "data.trade_journal_recent" in HTML
    assert "Number(j.net_usdc || 0) > 0" in HTML
    assert "derivedWins !== null" in HTML
    # L'ancien « Number(x) || ancien » empêchait toute remise à 0 au
    # changement de jour : retiré pour les trois compteurs.
    assert "Number(wCand) || winsCount" not in HTML
    assert "Number(lCand) || lossesCount" not in HTML
    assert "Number(tCand) || totalTradesCount" not in HTML


def test_journal_affiche_prix_entree_sortie_et_net():
    # Depuis la PR #21 du bot crypto, chaque ligne de journal porte les
    # prix réels du fill (entry_price, exit_price) et le net USDC : la
    # vue doit les afficher pour vérifier un trade sans capture externe.
    assert "j.exit_price" in HTML
    assert "j.entry_price" in HTML
    assert "netTxt" in HTML


def test_winrate_sur_trades_clos_decides():
    # Le win rate de session se calcule sur gagnés + perdus (trades
    # clos), pas sur les entrées du jour (un trade ouvert est compté
    # dès l'entrée par le bot).
    assert "const decided = winsCount + lossesCount" in HTML
    assert "winsCount / decided" in HTML
