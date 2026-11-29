import os
import random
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
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "meta-llama/llama-3-8b-instruct",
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


async def _find_available_provider() -> str | None:
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT TRIM(LOWER(provider)) AS provider FROM api_keys"
        )
    for r in rows:
        p = (r["provider"] or "").strip().lower()
        if p in PROVIDER_URLS:
            return p
    return None


async def generate_response(prompt: str, provider: str = "auto", model: str | None = None) -> str:
    provider = (provider or "auto").strip().lower()

    if provider == "auto":
        detected = await _find_available_provider()
        provider = detected or "openai"

    resolved_model = model or DEFAULT_MODELS.get(provider, "gpt-4o-mini")
    keys = await get_keys_for_provider(provider)

    if not keys:
        raise Exception(
            f"Aucune clé API trouvée pour '{provider}'. Ajoute-la via le noyau CORE sur l'accueil."
        )

    random.shuffle(keys)
    erreurs: list[str] = []

    for key in keys:
        try:
            return await _call_openai_format(provider, key, prompt, resolved_model)
        except Exception as e:
            erreurs.append(str(e))
            continue

    try:
        return await _call_ollama(prompt, resolved_model)
    except Exception:
        err_details = " | ".join(erreurs)
        raise Exception(f"Les clés {provider} ont échoué. Détail : {err_details}")


async def _call_openai_format(provider: str, key: str, prompt: str, model: str) -> str:
    url = PROVIDER_URLS.get(provider, PROVIDER_URLS["openai"])
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://brainbot.local"
        headers["X-Title"] = "BrainBot Cerveau"

    async with httpx.AsyncClient() as client:
        response = await client.post(
            url,
            headers=headers,
            json={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Tu es le Cerveau de BrainBot, un assistant clair, réactif et direct "
                            "qui aide l'utilisateur à piloter ses bots et analyser ses données."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=30.0,
        )

        if response.status_code != 200:
            raise Exception(f"Erreur API ({response.status_code}): {response.text}")

        data = response.json()
        return data["choices"][0]["message"]["content"]


async def _call_ollama(prompt: str, model: str) -> str:
    ollama_url = os.environ.get("OLLAMA_URL")
    if not ollama_url:
        raise Exception("Ollama non configuré.")

    async with httpx.AsyncClient() as client:
        response = await client.post(
            ollama_url,
            json={
                "model": model if model else "llama3",
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120.0,
        )
        if response.status_code != 200:
            raise Exception(f"Erreur Ollama ({response.status_code}): {response.text}")
        data = response.json()
        return data["choices"][0]["message"]["content"]
