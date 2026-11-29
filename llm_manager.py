import json
import os
import random
from typing import Any

import httpx
import db
import security

PROVIDER_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
}

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "groq": "openai/gpt-oss-120b",
    "openrouter": "meta-llama/llama-3.1-8b-instruct",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
}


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


def _build_system_prompt(context: dict[str, Any] | None) -> str:
    base = (
        "Tu es le Cerveau central de BrainBot. Tu réponds en français de manière précise, "
        "structurée et directement centrée sur le bot ou le sujet demandé par l'utilisateur. "
        "Si l'utilisateur pose une question sur un bot précis (ex. Crypto, ActuTV, BMED), "
        "appuie-toi en priorité sur les données réelles fournies dans le contexte ci-dessous "
        "et indique clairement ce qui est actif ou en attente sans inventer de chiffres."
    )
    if not context:
        return base
    compact_ctx = json.dumps(context, ensure_ascii=False, default=str)
    if len(compact_ctx) > 6000:
        compact_ctx = compact_ctx[:6000] + "..."
    return f"{base}\n\n[CONTEXTE TEMPS RÉEL DES BOTS]\n{compact_ctx}"


async def generate_response(
    prompt: str,
    provider: str = "auto",
    model: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    provider = (provider or "auto").strip().lower()
    system_prompt = _build_system_prompt(context)
    erreurs: list[str] = []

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
        fallback_model = model or "llama3"
        return await _call_ollama(prompt, fallback_model, system_prompt)
    except Exception:
        err_details = " | ".join(erreurs) if erreurs else "Aucune source disponible"
        raise Exception(f"Les clés ({provider}) ont échoué. Détail : {err_details}")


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


async def _call_ollama(prompt: str, model: str, system_prompt: str) -> str:
    ollama_url = os.environ.get("OLLAMA_URL")
    if not ollama_url:
        raise Exception("Ollama non configuré.")

    async with httpx.AsyncClient() as client:
        response = await client.post(
            ollama_url,
            json={
                "model": model if model else "llama3",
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
        return data["choices"][0]["message"]["content"]
