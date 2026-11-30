import json
import os
import random
import re
from pathlib import Path
from typing import Any

import httpx

import db
import security
from bots.registry import manager

PROVIDER_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
}

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "openrouter/free",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
    "gemini": "gemini-2.5-flash",
    "ollama": "llama3.2",
}

MEMORY_DIR = Path(__file__).resolve().parent / "bots" / "memory"


def _load_file_memories() -> str:
    """Lit automatiquement tous les fichiers .txt et .md dans bots/memory/."""
    if not MEMORY_DIR.exists() or not MEMORY_DIR.is_dir():
        return ""

    sections: list[str] = []
    for file_path in sorted(MEMORY_DIR.iterdir()):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in {".txt", ".md"}:
            continue
        try:
            content = file_path.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        if not content:
            continue
        bot_id = file_path.stem
        sections.append(f"### Consignes pour le bot '{bot_id}' ({file_path.name})\n{content}")

    if not sections:
        return ""
    return "[CONSIGNES MÉTIER DES BOTS — FICHIERS bots/memory]\n" + "\n\n".join(sections)


def _get_ollama_config() -> tuple[str, str]:
    raw = os.environ.get("OLLAMA_URL", "http://localhost:11434").strip().rstrip("/")
    if raw.endswith("/api/chat"):
        raw = raw[: -len("/api/chat")].rstrip("/")
    if raw.endswith("/v1/chat/completions"):
        url = raw
    elif raw.endswith("/v1"):
        url = f"{raw}/chat/completions"
    else:
        url = f"{raw}/v1/chat/completions"
    model = os.environ.get("OLLAMA_MODEL", DEFAULT_MODELS["ollama"]).strip() or "llama3.2"
    return url, model


async def get_keys_for_provider(provider: str) -> list[str]:
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT encrypted_key FROM api_keys WHERE TRIM(LOWER(provider)) = $1",
            provider.strip().lower(),
        )
    return [security.decrypt(r["encrypted_key"]) for r in rows]


async def get_all_provider_keys() -> list[tuple[str, str]]:
    """Retourne une liste de (provider, decrypted_key) pour tous les fournisseurs supportés."""
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT TRIM(LOWER(provider)) AS provider, encrypted_key FROM api_keys"
        )
    candidates: list[tuple[str, str]] = []
    for r in rows:
        p = (r["provider"] or "").strip().lower()
        if p in PROVIDER_URLS and r["encrypted_key"]:
            try:
                candidates.append((p, security.decrypt(r["encrypted_key"])))
            except Exception:
                continue
    return candidates


async def _build_system_prompt(context: dict[str, Any] | None) -> str:
    memoire_bots = await db.get_all_bots_memory()
    memoire_fichiers = _load_file_memories()
    heartbeats = await db.get_all_heartbeats_db()

    base = (
        "Tu es le Cerveau central de BrainBot. Tu réponds en français de manière précise, "
        "structurée et directement centrée sur le bot ou le sujet demandé par l'utilisateur "
        "(Crypto, ActuTV, BMED, Nailsbypam, BetPulse, AssistantPerso). "
        "Appuie-toi en priorité sur les données réelles fournies dans le contexte (télémétrie, "
        "événements récents, état, santé, ressources, pronostics, articles) et tes consignes métier "
        "ci-dessous sans inventer de chiffres.\n\n"
        "AUTONOMIE ET INSPECTION DES DONNÉES :\n"
        "Si tu as besoin de lire les derniers événements enregistrés d'un bot avant de conclure, "
        "ajoute la balise : [READ_EVENTS: bot_key].\n\n"
        "GESTION DE TA MÉMOIRE :\n"
        "Si l'utilisateur te donne une nouvelle information à retenir sur un bot (création, rôle, "
        "modification, API utilisée, statut), ajoute à la fin de ta réponse "
        "une ligne au format exact : [SAVE_BOT: NomDuBot | Son rôle court | Tous les détails importants].\n\n"
        "ORDRES AUX BOTS SATELLITES :\n"
        "Quand tu dois ordonner une action à un bot (ex: search_predictions pour bmed/betpulse, "
        "generate_drafts ou publish_article pour actu, check_tasks pour nailsbypam), "
        "ajoute à la fin de ta réponse une ligne au format exact : "
        '[CMD_BOT: bot_key | nom_commande | {"param": "valeur"}]. '
        "Ces balises techniques seront masquées à l'utilisateur et exécutées automatiquement."
    )

    parties = [base]
    if heartbeats:
        hb_text = json.dumps(heartbeats, ensure_ascii=False, default=str)
        parties.append(f"[TÉLÉMÉTRIE HEARTBEAT DES BOTS]\n{hb_text}")
    if memoire_fichiers:
        parties.append(memoire_fichiers)
    if memoire_bots:
        parties.append(memoire_bots)

    if context:
        compact_ctx = json.dumps(context, ensure_ascii=False, default=str)
        if len(compact_ctx) > 8500:
            compact_ctx = compact_ctx[:8500] + "..."
        parties.append(f"[CONTEXTE TEMPS RÉEL DES BOTS]\n{compact_ctx}")

    return "\n\n".join(parties)


async def _traiter_et_sauvegarder_memoire(reponse_ia: str) -> str:
    """Détecte [SAVE_BOT: ...] et [CMD_BOT: ...], exécute les actions et nettoie la réponse."""
    save_pattern = r"\[SAVE_BOT:\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\]"
    for match in re.finditer(save_pattern, reponse_ia, flags=re.DOTALL):
        nom, role, details = (g.strip() for g in match.groups())
        await db.upsert_bot_memory(nom, role, details)
    reponse_ia = re.sub(save_pattern, "", reponse_ia, flags=re.DOTALL).strip()

    cmd_pattern = r"\[CMD_BOT:\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(\{.*?\})\s*\]"
    for match in re.finditer(cmd_pattern, reponse_ia, flags=re.DOTALL):
        bot_key, command_name, raw_params = (g.strip() for g in match.groups())
        try:
            params = json.loads(raw_params)
        except Exception:
            params = {"raw": raw_params}
        cmd_obj = manager.enqueue_command(bot_key, command_name, params, source="cerveau_llm")
        await manager.broadcast({
            "type": "bot_command",
            "bot": cmd_obj["bot"],
            "command": cmd_obj,
        })
    reponse_ia = re.sub(cmd_pattern, "", reponse_ia, flags=re.DOTALL).strip()

    return reponse_ia


async def analyze_bot_event_autonomously(bot_key: str, payload: dict[str, Any]) -> str | None:
    """Analyse autonome d'un événement reçu (ex: AssistantPerso ou Nailsbypam)."""
    resolved = manager._resolve_key(bot_key)
    if resolved not in {"assistant_perso", "nailsbypam"}:
        return None

    prompt = (
        f"Un événement vient d'être reçu du bot '{resolved}'. "
        "Applique strictement les consignes de sa fiche mémoire : "
        "vérifie si tout est conforme ou s'il y a une anomalie / alerte à signaler. "
        "Réponds en 2 phrases maximum en commençant par 'OK :' ou 'ALERTE :'."
    )
    context = {
        "bot": resolved,
        "event": payload,
        "bot_state": manager.bots_state.get(resolved, {}),
    }
    try:
        verdict = await generate_response(prompt, provider="auto", context=context)
        manager.record_brain_audit(resolved, verdict)
        return verdict
    except Exception:
        return None


async def _call_single_model(
    prompt: str,
    provider: str,
    model: str | None,
    system_prompt: str,
) -> str:
    provider = (provider or "auto").strip().lower()
    erreurs: list[str] = []

    if provider == "ollama":
        return await _call_ollama(prompt, model, system_prompt)

    if provider == "auto":
        pool_candidates = await get_all_provider_keys()
        if pool_candidates:
            random.shuffle(pool_candidates)
            for p_name, api_key in pool_candidates:
                resolved_model = model or DEFAULT_MODELS.get(p_name, "gpt-4o-mini")
                try:
                    return await _call_openai_format(
                        p_name, api_key, prompt, resolved_model, system_prompt
                    )
                except Exception as e:
                    erreurs.append(f"{p_name}: {e}")
                    continue
        else:
            erreurs.append("Aucune clé API trouvée en base de données.")
    else:
        resolved_model = model or DEFAULT_MODELS.get(provider, "gpt-4o-mini")
        keys = await get_keys_for_provider(provider)

        if not keys:
            raise Exception(
                f"Aucune clé API trouvée pour '{provider}'. Ajoute-la via le noyau sur l'accueil."
            )

        random.shuffle(keys)
        for key in keys:
            try:
                return await _call_openai_format(
                    provider, key, prompt, resolved_model, system_prompt
                )
            except Exception as e:
                erreurs.append(str(e))
                continue

    try:
        return await _call_ollama(prompt, None, system_prompt)
    except Exception as e:
        err_details = " | ".join(erreurs) if erreurs else "Aucune source disponible"
        raise Exception(
            f"Les clés ({provider}) ont échoué et Ollama est indisponible "
            f"({e}). Détail : {err_details}"
        )


async def generate_response(
    prompt: str,
    provider: str = "auto",
    model: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    provider = (provider or "auto").strip().lower()
    working_ctx: dict[str, Any] = dict(context or {})
    current_prompt = prompt
    read_pattern = r"\[READ_EVENTS:\s*(.*?)\s*\]"
    max_rounds = 3

    for _ in range(max_rounds):
        system_prompt = await _build_system_prompt(working_ctx)
        raw_rep = await _call_single_model(current_prompt, provider, model, system_prompt)

        matches = list(re.finditer(read_pattern, raw_rep, flags=re.IGNORECASE))
        if not matches:
            return await _traiter_et_sauvegarder_memoire(raw_rep)

        fetched_events: dict[str, list[dict]] = {}
        for m in matches:
            target_bot = manager._resolve_key(m.group(1).strip())
            fetched_events[target_bot] = await db.get_recent_events_for_bot(target_bot, limit=10)

        existing_fetched = working_ctx.get("fetched_events", {})
        existing_fetched.update(fetched_events)
        working_ctx["fetched_events"] = existing_fetched

        cleaned_partial = re.sub(read_pattern, "", raw_rep, flags=re.IGNORECASE).strip()
        current_prompt = (
            f"Question initiale : {prompt}\n"
            f"Ébauche précédente : {cleaned_partial}\n"
            "Les événements demandés via [READ_EVENTS] ont été ajoutés au contexte "
            "sous 'fetched_events'. Rédige maintenant la réponse finale complète sans balise [READ_EVENTS]."
        )

    final_prompt = await _build_system_prompt(working_ctx)
    final_raw = await _call_single_model(current_prompt, provider, model, final_prompt)
    cleaned_final = re.sub(read_pattern, "", final_raw, flags=re.IGNORECASE).strip()
    return await _traiter_et_sauvegarder_memoire(cleaned_final)


async def _call_openai_format(
    provider: str,
    key: str,
    prompt: str,
    model: str,
    system_prompt: str,
) -> str:
    url = PROVIDER_URLS.get(provider, PROVIDER_URLS["openai"])
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://brainbot.local"
        headers["X-Title"] = "BrainBot Chat"

    async with httpx.AsyncClient() as client:
        response = await client.post(
            url,
            headers=headers,
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=30.0,
        )

        if response.status_code != 200:
            raise Exception(f"Erreur API ({response.status_code}): {response.text}")

        data = response.json()
        return data["choices"][0]["message"]["content"]


async def _call_ollama(prompt: str, model: str | None, system_prompt: str) -> str:
    url, default_model = _get_ollama_config()
    resolved_model = (model or default_model).strip() or default_model

    async with httpx.AsyncClient() as client:
        response = await client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={
                "model": resolved_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=120.0,
        )
        if response.status_code != 200:
            raise Exception(f"Erreur Ollama ({response.status_code}): {response.text}")
        data = response.json()
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise Exception(f"Format de réponse Ollama invalide : {e}")
