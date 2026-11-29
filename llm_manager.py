import os
import httpx
import random
import db
import security

PROVIDER_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions"
}

# Modèles par défaut pour chaque fournisseur
DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "groq": "openai/gpt-oss-120b",  # Modèle actuel et gratuit sur Groq
    "openrouter": "meta-llama/llama-3-8b-instruct",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest"
}
}

async def get_keys_for_provider(provider: str) -> list[str]:
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT encrypted_key FROM api_keys WHERE TRIM(LOWER(provider)) = $1", provider)
    return [security.decrypt(r['encrypted_key']) for r in rows]

async def generate_response(prompt: str, provider: str = "openai", model: str = None) -> str:
    provider = provider.strip().lower()
    # Si aucun modèle n'est spécifié, on prend celui par défaut du fournisseur
    if model is None:
        model = DEFAULT_MODELS.get(provider, "gpt-4o-mini")

    keys = await get_keys_for_provider(provider)
    
    if not keys:
        raise Exception(f"Aucune clé API trouvée pour le fournisseur '{provider}'. Vérifie que tu l'as bien ajoutée dans l'onglet Clés API.")

    random.shuffle(keys)
    erreurs = []
    
    for key in keys:
        try:
            return await _call_openai_format(provider, key, prompt, model)
        except Exception as e:
            erreurs.append(str(e))
            continue
            
    # Si on est là, c'est que toutes les clés ont échoué.
    try:
        return await _call_ollama(prompt, model)
    except Exception:
        err_details = " | ".join(erreurs)
        raise Exception(f"Les clés {provider} ont échoué. Détail exact : {err_details}")

async def _call_openai_format(provider: str, key: str, prompt: str, model: str) -> str:
    url = PROVIDER_URLS.get(provider, PROVIDER_URLS["openai"])
    
    async with httpx.AsyncClient() as client:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}]
            },
            timeout=30.0
        )
        
        if response.status_code != 200:
            raise Exception(f"Erreur API ({response.status_code}): {response.text}")
            
        data = response.json()
        return data["choices"][0]["message"]["content"]

async def _call_ollama(prompt: str, model: str) -> str:
    ollama_url = os.environ.get("OLLAMA_URL")
    if not ollama_url:
        raise Exception("Ollama non configuré (variable OLLAMA_URL absente sur Render).")
        
    async with httpx.AsyncClient() as client:
        response = await client.post(
            ollama_url,
            json={
                "model": model if model else "llama3",
                "messages": [{"role": "user", "content": prompt}]
            },
            timeout=120.0
        )
        if response.status_code != 200:
            raise Exception(f"Erreur Ollama ({response.status_code}): {response.text}")
        data = response.json()
        return data["choices"][0]["message"]["content"]
