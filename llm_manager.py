import json
import os
import random
import re
from typing import Any

import httpx
import db
import security

PROVIDER_URLS = {
    "openai": "https://openai.com",
    "groq": "https://groq.com",
    "openrouter": "https://openrouter.ai",
    "deepseek": "https://deepseek.com",
    "mistral": "https://mistral.ai",
    # "ollama" n'est PAS ajouté ici : il n'utilise pas de clé API,
    # il est traité à part via _call_ollama.
}

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "groq": "openai/gpt-oss-120b",
    "openrouter": "meta-llama/llama-3.1-8b-instruct",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
    "ollama": "llama3.2",
}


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

    base = (
        "Tu es le Cerveau central de BrainBot. Tu réponds en français de manière précise, "
        "structurée et directement centrée sur le bot ou le sujet demandé par l'utilisateur. "
        "Si l'utilisateur pose une question sur un bot précis (ex. Crypto, ActuTV, BMED), "
        "appuie-toi en priorité sur les données réelles fournies dans le contexte et ta mémoire "
        "ci-dessous, et indique clairement ce qui est actif ou en attente sans inventer de chiffres.\n\n"
        "GESTION DE TA MÉMOIRE :\n"
        "Si l'utilisateur te donne une nouvelle information à retenir sur un bot (création, rôle, "
        "modification, API utilisée, statut), ajoute OBLIGATOIREMENT à la toute fin de ta réponse "
        "une ligne au format exact : [SAVE_BOT: NomDuBot | Son rôle court | Tous les détails importants]. "
        "L'utilisateur ne verra pas cette balise, elle sert à mettre à jour ta base de données."
    )

    parties = [base]
    if memoire_bots:
        parties.append(memoire_bots)

    if context:
        compact_ctx = json.dumps(context, ensure_ascii=False, default=str)
        if len(compact_ctx) > 6000:
            compact_ctx = compact_ctx[:6000] + "..."
        parties.append(f"[CONTEXTE TEMPS RÉEL DES BOTS]\n{compact_ctx}")

    return "\n\n".join(parties)


async def _traiter_et_sauvegarder_memoire(reponse_ia: str) -> str:
    """Détecte la balise [SAVE_BOT: ...], sauvegarde en DB et nettoie la réponse."""
    pattern = r"\[SAVE_BOT:\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\]"
    match = re.search(pattern, reponse_ia)
    if match:
        nom, role, details = match.groups()
        await db.upsert_bot_memory(nom, role, details)
        reponse_ia = re.sub(pattern, "", reponse_ia).strip()
    return reponse_ia


async def generate_response(
    prompt: str,
    provider: str = "auto",
    model: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    provider = (provider or "auto").strip().lower()
    system_prompt = await _build_system_prompt(context)
    erreurs: list[str] = []

    if provider == "ollama":
        rep = await _call_ollama(prompt, model, system_prompt)
        return await _traiter_et_sauvegarder_memoire(rep)

    if provider == "auto":
        pool_candidates = await get_all_provider_keys()
        if pool_candidates:
            random.shuffle(pool_candidates)
            for p_name, api_key in pool_candidates:
                resolved_model = model or DEFAULT_MODELS.get(p_name, "gpt-4o-mini")
                try:
                    rep = await _call_openai_format(
                        p_name, api_key, prompt, resolved_model, system_prompt
                    )
                    return await _traiter_et_sauvegarder_memoire(rep)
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
                rep = await _call_openai_format(
                    provider, key, prompt, resolved_model, system_prompt
                )
                return await _traiter_et_sauvegarder_memoire(rep)
            except Exception as e:
                erreurs.append(str(e))
                continue

    try:
        rep = await _call_ollama(prompt, None, system_prompt)
        return await _traiter_et_sauvegarder_memoire(rep)
    except Exception as e:
        err_details = " | ".join(erreurs) if erreurs else "Aucune source disponible"
        raise Exception(
            f"Les clés ({provider}) ont échoué et Ollama est indisponible "
            f"({e}). Détail : {err_details}"
        )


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
