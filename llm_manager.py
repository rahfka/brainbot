import os
import httpx
import random
import db
import security

# Liste des URLs des fournisseurs compatibles avec le format OpenAI
PROVIDER_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions"
}

async def get_keys_for_provider(provider: str) -> list[str]:
    """Récupère et déchiffre toutes les clés d'un fournisseur."""
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT encrypted_key FROM api_keys WHERE provider = $1", provider)
    return [security.decrypt(r['encrypted_key']) for r in rows]

async def generate_response(prompt: str, provider: str = "openai", model: str = "gpt-4o-mini") -> str:
    """Génère une réponse en utilisant la rotation de clés et le fallback Ollama."""
    keys = await get_keys_for_provider(provider)
    
    if keys:
        # Mélange les clés pour répartir la charge (load balancing)
        random.shuffle(keys)
        
        for key in keys:
            try:
                return await _call_openai_format(provider, key, prompt, model)
            except Exception as e:
                print(f"⚠️ Échec avec une clé {provider} : {e}")
                continue  # Passe à la clé suivante
                
    # Si aucune clé n'a fonctionné ou s'il n'y en a pas, on bascule sur Ollama
    print(f"🔄 Basculement sur Ollama pour le prompt...")
    try:
        return await _call_ollama(prompt, model)
    except Exception as e:
        raise Exception(f"Échec total : Plus aucune clé API ne fonctionne et Ollama est injoignable. Détail : {e}")

async def _call_openai_format(provider: str, key: str, prompt: str, model: str) -> str:
    """Appelle une API standard (OpenAI, Groq, DeepSeek...)."""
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
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]

async def _call_ollama(prompt: str, model: str) -> str:
    """Appelle une instance Ollama locale (via son API compatible OpenAI)."""
    # On cherche une variable d'environnement OLLAMA_URL, sinon on suppose que c'est local
    ollama_url = os.environ.get("OLLAMA_URL", "http://localhost:11434/v1/chat/completions")
    
    async with httpx.AsyncClient() as client:
        response = await client.post(
            ollama_url,
            json={
                "model": model if model else "llama3",
                "messages": [{"role": "user", "content": prompt}]
            },
            timeout=120.0 # Ollama peut être lent sur mobile
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]
