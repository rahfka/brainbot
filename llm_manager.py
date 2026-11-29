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
    # [MODIF] "ollama" n'est PAS ajouté ici : il n'utilise pas de clé API,
    # il est traité à part via _call_ollama.
}

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "groq": "openai/gpt-oss-120b",
    "openrouter": "meta-llama/llama-3.1-8b-instruct",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
    "ollama": "llama3.2",  # [MODIF] modèle local par défaut
}


# [MODIF] Nouvelle fonction utilitaire : normalise l'URL Ollama
# et récupère le modèle par défaut depuis l'environnement.
# Accepte :
#   - http://localhost:11434
#   - http://localhost:11434/v1
#   - http://localhost:11434/v1/chat/completions
#   - http://localhost:11434/api/chat   (URL native → convertie)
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

    # [MODIF] Cas explicite : Ollama direct (pas de clé API, pas de DB lookup)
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

    # [MODIF] Fallback final : Ollama local.
    # On ne réutilise PAS `model` ici (il pourrait valoir "gpt-4o-mini" par ex.,
    # ce qui ferait échouer Ollama). On laisse _call_ollama choisir son défaut.
    try:
        return await _call_ollama(prompt, None, system_prompt)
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


# [MODIF] _call_ollama réécrite :
# - Utilise l'endpoint COMPATIBLE OpenAI d'Ollama (/v1/chat/completions)
# - Normalise automatiquement l'URL (accepte /api/chat, /v1, ou racine)
# - Modèle par défaut via OLLAMA_MODEL, sinon DEFAULT_MODELS["ollama"]
# - Timeout 120s (chargement du modèle en mémoire au premier appel)
# - Erreur explicite si la réponse n'a pas le bon format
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
            raise Exception(f"Réponse Ollama invalide ({e}) — reçu : {data!r}")
