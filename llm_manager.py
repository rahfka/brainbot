import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

import db
import security
from bots.registry import manager

try:
    from ddgs import DDGS as _DDGS
except Exception:
    _DDGS = None

PROVIDER_URLS = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}

DEFAULT_MODELS = {
    "groq": "llama-3.1-8b-instant",
    "gemini": "gemini-2.5-flash",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
    "openai": "gpt-4o-mini",
    "openrouter": "openrouter/free",
    "ollama": "llama3.2",
}

# Priorité orientée vitesse + fiabilité pour le mode 'auto'
AUTO_PROVIDER_PRIORITY = [
    "groq",
    "gemini",
    "deepseek",
    "mistral",
    "openai",
    "openrouter",
]

MEMORY_DIR = Path(__file__).resolve().parent / "bots" / "memory"

_CHAT_CONVERSATION_HISTORY: list[dict[str, str]] = []
MAX_CHAT_HISTORY_TURNS = 8
_SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None
_HTTP_CLIENT_LOCK = asyncio.Lock()

_ECOSYSTEM_KEYWORDS = (
    "bot",
    "bots",
    "cerveau",
    "crypto",
    "hyperliquid",
    "actu",
    "actutv",
    "bmed",
    "pronostic",
    "pronostics",
    "tennis",
    "foot",
    "football",
    "nailsbypam",
    "rendez-vous",
    "assistant_perso",
    "assistantperso",
    "statut",
    "état",
    "etat",
    "rapport",
    "erreur",
    "alerte",
    "commande",
    "supprimer",
    "annul",
)

_WEB_SEARCH_TRIGGERS = (
    "météo",
    "meteo",
    "temps qu'il fait",
    "température",
    "temperature",
    "actualité",
    "actualités",
    "actualite",
    "actualites",
    "news",
    "aujourd'hui",
    "aujourdhui",
    "demain",
    "hier",
    "cette semaine",
    "en ce moment",
    "actuellement",
    "prix",
    "cours",
    "score",
    "résultat",
    "resultat",
    "classement",
    "cherche",
    "recherche",
    "internet",
    "en ligne",
    "sur le web",
    "qui est",
    "c'est quoi",
    "quand",
    "dernière",
    "dernier",
    "2025",
    "2026",
)


async def _get_http_client() -> httpx.AsyncClient:
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed:
        return _SHARED_HTTP_CLIENT
    async with _HTTP_CLIENT_LOCK:
        if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
            _SHARED_HTTP_CLIENT = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
                follow_redirects=True,
            )
    return _SHARED_HTTP_CLIENT


async def close_http_client() -> None:
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed:
        await _SHARED_HTTP_CLIENT.aclose()
    _SHARED_HTTP_CLIENT = None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content") or ""
                if txt:
                    parts.append(str(txt))
        return "".join(parts)
    return str(value)


def _needs_web_search(prompt: str) -> bool:
    low = _as_text(prompt).lower().strip()
    if not low or len(low) < 4:
        return False
    return any(t in low for t in _WEB_SEARCH_TRIGGERS)


async def _run_web_search(query: str, max_results: int = 5) -> str:
    clean_q = _as_text(query).strip()
    if not clean_q:
        return ""
    if _DDGS is None:
        return "Recherche web non disponible (paquet 'ddgs' non installé)."

    def _sync_search() -> list[dict[str, Any]]:
        with _DDGS() as ddgs:
            return list(ddgs.text(clean_q, region="fr-fr", max_results=max_results))

    try:
        results = await asyncio.wait_for(asyncio.to_thread(_sync_search), timeout=5.5)
    except Exception as e:
        return f"Recherche web indisponible ({e})."

    if not results:
        return "Aucun résultat récent trouvé sur le web."

    lines = [f"[RÉSULTATS RECHERCHE WEB POUR : {clean_q}]"]
    for idx, r in enumerate(results, start=1):
        if not isinstance(r, dict):
            continue
        title = _as_text(r.get("title")).strip()
        body = _as_text(r.get("body")).strip()
        href = _as_text(r.get("href")).strip()
        lines.append(f"{idx}. {title} — {body} ({href})")
    return "\n".join(lines)


def _needs_ecosystem_context(prompt: str, context: dict[str, Any] | None) -> bool:
    if context and isinstance(context, dict) and context.get("bot") == "assistant_perso":
        return False
    if context and isinstance(context, dict) and context.get("bot"):
        return True
    low = _as_text(prompt).lower()
    return any(kw in low for kw in _ECOSYSTEM_KEYWORDS)


def _get_orchestrator_secret() -> str:
    return (
        os.environ.get("ORCHESTRATOR_SECRET", "").strip()
        or os.environ.get("BRAIN_TOKEN", "").strip()
        or os.environ.get("API_SECRET", "").strip()
    )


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
            content = _as_text(file_path.read_text(encoding="utf-8")).strip()
        except Exception:
            continue
        if not content:
            continue
        bot_id = file_path.stem
        sections.append(f"### Consignes pour le bot '{bot_id}' ({file_path.name})\n{content[:1200]}")

    if not sections:
        return ""
    return "[CONSIGNES MÉTIER DES BOTS — FICHIERS bots/memory]\n" + "\n\n".join(sections)


def _extract_bot_live_url(bot_key: str, memoire_bots: str, memoire_fichiers: str) -> str | None:
    """
    URL directe d'un satellite : variables d'environnement uniquement.

    Le secret orchestrateur est envoyé à cette URL : elle ne doit jamais
    venir de la mémoire des bots ni d'un texte produit par le LLM (chaîne
    d'injection). Seul BOT_<BOT>_URL, défini par le propriétaire sur
    Render, est accepté.
    """
    safe_key = _as_text(bot_key).strip()
    if not safe_key:
        return None
    env_key = f"BOT_{safe_key.upper()}_URL"
    env_url = os.environ.get(env_key, "").strip()
    if env_url.startswith(("http://", "https://")):
        return env_url

    return None


async def fetch_live_bot_status(bot_key: str) -> dict[str, Any]:
    """Interroge directement un bot satellite (ou compile son état live) à la demande."""
    resolved = manager._resolve_key(_as_text(bot_key))
    memoire_bots = _as_text(await db.get_all_bots_memory())
    memoire_fichiers = _load_file_memories()
    live_url = _extract_bot_live_url(resolved, memoire_bots, memoire_fichiers)

    result: dict[str, Any] = {
        "bot": resolved,
        "live_url": live_url,
        "current_state": manager.bots_state.get(resolved, {}),
        "recent_events": await db.get_recent_events_for_bot(resolved, limit=6),
    }

    if not live_url:
        result["pull_status"] = "no_endpoint_configured"
        result["note"] = (
            f"Aucune URL directe configurée pour '{resolved}'. "
            f"Définis BOT_{resolved.upper()}_URL dans les variables d'environnement Render pour un ping HTTP direct."
        )
        return result

    secret = _get_orchestrator_secret()
    headers = {"Accept": "application/json"}
    if secret:
        headers["X-Orchestrator-Secret"] = secret
        headers["X-Brain-Token"] = secret
        headers["Authorization"] = f"Bearer {secret}"

    try:
        client = await _get_http_client()
        resp = await client.get(live_url, headers=headers, timeout=5.0)
        body: Any
        try:
            body = resp.json()
        except Exception:
            body = _as_text(resp.text)[:1200]

        result["pull_status"] = "ok" if resp.status_code < 400 else f"http_{resp.status_code}"
        result["http_status"] = resp.status_code
        result["remote_response"] = body

        event_payload = {
            "source": "brainbot_active_pull",
            "status": "ok" if resp.status_code < 400 else "error",
            "http_status": resp.status_code,
            "remote_data": body,
        }
        manager.record_bot_event(resolved, event_payload)
        await db.record_bot_event_db(resolved, event_payload)
    except Exception as e:
        result["pull_status"] = "unreachable"
        result["error"] = str(e)

    return result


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
    """
    Combine toutes les clés d'un fournisseur depuis l'environnement Render (prioritaires)
    et depuis la base de données PostgreSQL (dédupliquées).
    """
    prov_clean = _as_text(provider).strip().lower()
    if not prov_clean:
        return []

    combined: list[str] = []
    seen: set[str] = set()

    for env_key in db.get_env_keys_for_provider(prov_clean):
        if env_key not in seen:
            seen.add(env_key)
            combined.append(env_key)

    pool = db.get_pool()
    if pool is not None:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT encrypted_key FROM api_keys WHERE TRIM(LOWER(provider)) = $1 AND enabled = TRUE ORDER BY id DESC",
                prov_clean,
            )
        for r in rows:
            try:
                dec = security.decrypt(_as_text(r["encrypted_key"]))
                if dec and dec not in seen:
                    seen.add(dec)
                    combined.append(dec)
            except Exception:
                continue

    return combined


async def get_all_provider_keys() -> list[tuple[str, str]]:
    """Retourne les paires (provider, key) ordonnées selon AUTO_PROVIDER_PRIORITY."""
    grouped: dict[str, list[str]] = {}
    seen_global: set[str] = set()

    for prov in PROVIDER_URLS:
        for k in await get_keys_for_provider(prov):
            if k not in seen_global:
                seen_global.add(k)
                grouped.setdefault(prov, []).append(k)

    ordered: list[tuple[str, str]] = []
    for p in AUTO_PROVIDER_PRIORITY:
        for k in grouped.pop(p, []):
            ordered.append((p, k))

    for p, keys in grouped.items():
        for k in keys:
            ordered.append((p, k))

    return ordered


async def _load_persistent_history() -> list[dict[str, str]]:
    global _CHAT_CONVERSATION_HISTORY
    if _CHAT_CONVERSATION_HISTORY:
        return list(_CHAT_CONVERSATION_HISTORY)[-MAX_CHAT_HISTORY_TURNS * 2 :]
    persisted = await db.get_recent_chat_history_db(limit=MAX_CHAT_HISTORY_TURNS * 2)
    if persisted:
        _CHAT_CONVERSATION_HISTORY = persisted[-MAX_CHAT_HISTORY_TURNS * 2 :]
    return list(_CHAT_CONVERSATION_HISTORY)


async def _record_turn_history(user_prompt: str, assistant_reply: str) -> None:
    global _CHAT_CONVERSATION_HISTORY
    if not user_prompt or not assistant_reply:
        return
    _CHAT_CONVERSATION_HISTORY.append({"role": "user", "content": user_prompt})
    _CHAT_CONVERSATION_HISTORY.append({"role": "assistant", "content": assistant_reply})
    if len(_CHAT_CONVERSATION_HISTORY) > MAX_CHAT_HISTORY_TURNS * 2:
        del _CHAT_CONVERSATION_HISTORY[: -MAX_CHAT_HISTORY_TURNS * 2]
    await db.append_chat_message_db("user", user_prompt, keep_last=MAX_CHAT_HISTORY_TURNS * 2)
    await db.append_chat_message_db("assistant", assistant_reply, keep_last=MAX_CHAT_HISTORY_TURNS * 2)


async def _build_system_prompt(
    prompt: str,
    context: dict[str, Any] | None,
    force_full_context: bool = False,
) -> str:
    web_block = ""
    if context and isinstance(context, dict) and context.get("web_search_results"):
        web_block = (
            "\n\n[RÉSULTATS WEB — UTILISE-LES POUR RÉPONDRE À JOUR]\n"
            f"{_as_text(context['web_search_results'])[:2400]}"
        )

    if context and isinstance(context, dict) and context.get("bot") == "assistant_perso":
        return (
            "Tu es l'assistant pédagogique de BrainBot (professeur particulier rapide, clair et bienveillant "
            "pour un élève de 4ème, ~13 ans). "
            "Déduis l'intention probable même si la question est courte, incomplète ou comporte des fautes. "
            "Explique simplement étape par étape et termine par une mini-vérification ou suite courte."
            f"{web_block}"
        )

    if not force_full_context and not _needs_ecosystem_context(prompt, context):
        return (
            "Tu es l'assistant IA de BrainBot : polyvalent, rapide et précis. "
            "Réponds de façon claire, structurée et directe en français, en tenant compte du fil de la conversation."
            f"{web_block}"
        )

    memoire_bots = _as_text(await db.get_all_bots_memory())
    memoire_fichiers = _load_file_memories()
    heartbeats = await db.get_all_heartbeats_db()

    base = (
        "Tu es l'assistant central du projet BrainBot (Crypto, ActuTV, BMED, Nailsbypam, AssistantPerso) "
        "et une IA polyvalente. "
        "Rappelle que les bots événementiels/planifiés (ActuTV, BMED, Nailsbypam, AssistantPerso) sont normaux "
        "quand ils n'ont pas eu d'événement récent ; seul Crypto tourne en continu toutes les 30s. "
        "Ne révèle jamais de clés API brutes et n'invente jamais de chiffres absents du contexte.\n\n"
        "BALISES INTERNES OPTIONNELLES (uniquement si explicitement nécessaire) :\n"
        "- Recherche web : [WEB_SEARCH: requête courte]\n"
        "- Inspection live : [FETCH_BOT: bot_key]\n"
        "- Historique base : [READ_EVENTS: bot_key]\n"
        "- Mémoire durable : [SAVE_BOT: NomDuBot | Rôle court | Détails complets]\n"
        '- Commande satellite : [CMD_BOT: bot_key | nom_commande | {"param": "valeur"}]'
    )

    parties = [base]
    if web_block:
        parties.append(web_block.strip())
    if heartbeats:
        hb_text = json.dumps(heartbeats, ensure_ascii=False, default=str)
        if len(hb_text) > 1600:
            hb_text = hb_text[:1600] + "..."
        parties.append(f"[TÉLÉMÉTRIE HEARTBEAT]\n{hb_text}")
    if memoire_fichiers:
        parties.append(memoire_fichiers)
    if memoire_bots:
        parties.append(memoire_bots)

    if context:
        ctx_copy = {k: v for k, v in context.items() if k != "web_search_results"}
        if ctx_copy:
            compact_ctx = json.dumps(ctx_copy, ensure_ascii=False, default=str)
            if len(compact_ctx) > 2800:
                compact_ctx = compact_ctx[:2800] + "..."
            parties.append(f"[CONTEXTE]\n{compact_ctx}")

    return "\n\n".join(parties)


def _extract_and_strip_cmd_bot_tags(text: str) -> tuple[str, list[tuple[str, str, dict[str, Any]]]]:
    """Extrait proprement les balises [CMD_BOT: bot | cmd | {...}] même avec JSON imbriqué."""
    safe_text = _as_text(text)
    if not safe_text:
        return "", []

    decoder = json.JSONDecoder()
    commands: list[tuple[str, str, dict[str, Any]]] = []
    spans_to_remove: list[tuple[int, int]] = []

    prefix_pattern = re.compile(r"\[CMD_BOT:\s*([^|\]]+?)\s*\|\s*([^|\]]+?)\s*\|\s*", flags=re.DOTALL)
    for m in prefix_pattern.finditer(safe_text):
        bot_key = _as_text(m.group(1)).strip()
        cmd_name = _as_text(m.group(2)).strip()
        json_start = m.end()
        while json_start < len(safe_text) and safe_text[json_start].isspace():
            json_start += 1
        if json_start >= len(safe_text) or safe_text[json_start] != "{":
            continue
        try:
            params, json_end = decoder.raw_decode(safe_text[json_start:])
            close_idx = safe_text.find("]", json_start + json_end)
            if close_idx != -1:
                if not isinstance(params, dict):
                    params = {"value": params}
                commands.append((bot_key, cmd_name, params))
                spans_to_remove.append((m.start(), close_idx + 1))
        except Exception:
            continue

    if not spans_to_remove:
        return safe_text.strip(), commands

    parts: list[str] = []
    cursor = 0
    for start, end in sorted(spans_to_remove):
        if start > cursor:
            parts.append(safe_text[cursor:start])
        cursor = max(cursor, end)
    if cursor < len(safe_text):
        parts.append(safe_text[cursor:])

    return "".join(parts).strip(), commands


# Actions LLM : les analyses autonomes ne déclenchent jamais d'action.
# En chat interactif (propriétaire authentifié), les commandes restent
# bornées : bots connus uniquement, noms de commandes simples, et jamais
# de commande LLM vers le bot financier (crypto) — celui-ci ne reçoit des
# ordres que du dashboard authentifié.
_LLM_COMMAND_NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_LLM_FORBIDDEN_COMMAND_BOTS = {"crypto"}


def _llm_command_allowed(bot_key: str, command_name: str) -> bool:
    resolved = manager._resolve_key(_as_text(bot_key))
    if resolved not in db.KNOWN_BOTS:
        return False
    if resolved in _LLM_FORBIDDEN_COMMAND_BOTS:
        return False
    return bool(_LLM_COMMAND_NAME_RE.match(_as_text(command_name).strip().lower()))


async def _traiter_et_sauvegarder_memoire(reponse_ia: Any, allow_actions: bool = True) -> str:
    """
    Nettoie la réponse du LLM et, si allow_actions, exécute ses balises
    [SAVE_BOT: ...] et [CMD_BOT: ...] dans les limites de la liste blanche.
    Avec allow_actions=False (analyses autonomes), les balises sont
    retirées sans aucun effet.
    """
    clean_rep = _as_text(reponse_ia)
    if not clean_rep:
        return ""

    save_pattern = r"\[SAVE_BOT:\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\]"
    if allow_actions:
        for match in re.finditer(save_pattern, clean_rep, flags=re.DOTALL):
            nom, role, details = (_as_text(g).strip() for g in match.groups())
            if nom and manager._resolve_key(nom) in db.KNOWN_BOTS:
                await db.upsert_bot_memory(manager._resolve_key(nom), role, details)
    clean_rep = re.sub(save_pattern, "", clean_rep, flags=re.DOTALL).strip()

    clean_rep, commands = _extract_and_strip_cmd_bot_tags(clean_rep)
    if allow_actions:
        for bot_key, command_name, params in commands:
            if not _llm_command_allowed(bot_key, command_name):
                continue
            cmd_obj = await manager.enqueue_command(bot_key, command_name, params, source="cerveau_llm")
            await manager.broadcast({
                "type": "bot_command",
                "bot": cmd_obj["bot"],
                "command": cmd_obj,
            })

    return clean_rep


# Analyses autonomes : au plus 2 en parallèle, jamais deux pour le même bot.
_AUTONOMOUS_SEMAPHORE = asyncio.Semaphore(2)
_AUTONOMOUS_RUNNING: set[str] = set()

# Délais LLM : chaque appel fournisseur est borné, et la recherche globale aussi.
_LLM_CALL_TIMEOUT_SECONDS = 30.0
_LLM_GLOBAL_DEADLINE_SECONDS = 90.0


async def _call_provider_bounded(coro):
    return await asyncio.wait_for(coro, timeout=_LLM_CALL_TIMEOUT_SECONDS)


async def analyze_bot_event_autonomously(bot_key: str, payload: dict[str, Any]) -> str | None:
    """Analyse autonome d'un événement reçu (Crypto, Nailsbypam, ActuTV ou BMED)."""
    resolved = manager._resolve_key(_as_text(bot_key))
    if resolved not in {"crypto", "nailsbypam", "actu", "bmed"}:
        return None
    if resolved in _AUTONOMOUS_RUNNING:
        return None
    _AUTONOMOUS_RUNNING.add(resolved)
    try:
        async with _AUTONOMOUS_SEMAPHORE:
            return await _analyze_bot_event_inner(resolved, payload)
    finally:
        _AUTONOMOUS_RUNNING.discard(resolved)


async def _analyze_bot_event_inner(resolved: str, payload: dict[str, Any]) -> str | None:
    if resolved == "crypto":
        status_low = str(payload.get("status") or "").lower()
        has_alert = bool(payload.get("error")) or any(
            w in status_low for w in ("error", "erreur", "stop", "sl", "tp", "long", "short", "alerte")
        )
        if not has_alert:
            return None

    prompt = (
        f"Un événement vient d'être reçu du bot '{resolved}'. "
        "Vérifie s'il y a une anomalie ou une alerte à signaler. "
        "Réponds en 2 phrases maximum en commençant par 'OK :' ou 'ALERTE :'."
    )
    context = {
        "bot": resolved,
        "event": payload,
        "bot_state": manager.bots_state.get(resolved, {}),
    }
    try:
        # Analyse autonome : mode sans actions. Le payload satellite est
        # une donnée non fiable ; il ne doit jamais déclencher de commande
        # ni d'écriture mémoire via la sortie du LLM.
        verdict = await generate_response(
            prompt, provider="auto", context=context, use_chat_history=False,
            allow_actions=False,
        )
        manager.record_brain_audit(resolved, verdict)
        return verdict
    except Exception:
        return None


async def _call_single_model(
    prompt: str,
    provider: str,
    model: str | None,
    system_prompt: str,
    history_messages: list[dict[str, str]] | None = None,
    failed_keys: set[str] | None = None,
    direct_api_key: str | None = None,
) -> str:
    provider = _as_text(provider).strip().lower() or "auto"
    erreurs: list[str] = []
    tried = failed_keys if failed_keys is not None else set()
    clean_direct_key = _as_text(direct_api_key).strip()
    deadline = asyncio.get_event_loop().time() + _LLM_GLOBAL_DEADLINE_SECONDS

    def _deadline_exceeded() -> bool:
        return asyncio.get_event_loop().time() >= deadline

    if provider == "ollama":
        return await _call_provider_bounded(_call_ollama(prompt, model, system_prompt, history_messages))

    if clean_direct_key and provider in PROVIDER_URLS and clean_direct_key not in tried:
        resolved_model = model or DEFAULT_MODELS.get(provider, "gpt-4o-mini")
        try:
            return await _call_provider_bounded(_call_openai_format(
                provider, clean_direct_key, prompt, resolved_model, system_prompt, history_messages
            ))
        except Exception as e:
            tried.add(clean_direct_key)
            erreurs.append(f"{provider} (clé directe): {e}")

    if provider == "auto":
        pool_candidates = await get_all_provider_keys()
        if pool_candidates:
            for p_name, api_key in pool_candidates:
                if api_key in tried:
                    continue
                if _deadline_exceeded():
                    erreurs.append("Délai global LLM dépassé")
                    break
                resolved_model = model or DEFAULT_MODELS.get(p_name, "gpt-4o-mini")
                try:
                    return await _call_provider_bounded(_call_openai_format(
                        p_name, api_key, prompt, resolved_model, system_prompt, history_messages
                    ))
                except Exception as e:
                    tried.add(api_key)
                    erreurs.append(f"{p_name}: {e}")
                    continue
        elif not erreurs:
            erreurs.append("Aucune clé API trouvée dans l'environnement ni en base.")
    else:
        resolved_model = model or DEFAULT_MODELS.get(provider, "gpt-4o-mini")
        keys = await get_keys_for_provider(provider)

        for key in keys:
            if key in tried:
                continue
            if _deadline_exceeded():
                erreurs.append("Délai global LLM dépassé")
                break
            try:
                return await _call_provider_bounded(_call_openai_format(
                    provider, key, prompt, resolved_model, system_prompt, history_messages
                ))
            except Exception as e:
                tried.add(key)
                erreurs.append(str(e))
                continue

        if not keys and not erreurs:
            raise Exception(
                f"Aucune clé API trouvée pour '{provider}'. Ajoute-la dans Render ou via la gestion des clés."
            )

    if os.environ.get("OLLAMA_URL", "").strip():
        try:
            return await _call_provider_bounded(_call_ollama(prompt, None, system_prompt, history_messages))
        except Exception as e:
            err_details = " | ".join(erreurs) if erreurs else "Aucune source disponible"
            raise Exception(
                f"Les clés ({provider}) ont échoué et Ollama est indisponible "
                f"({e}). Détail : {err_details}"
            )

    err_details = " | ".join(erreurs) if erreurs else "Aucune clé API active"
    raise Exception(f"Échec des fournisseurs ({provider}). Détail : {err_details}")


async def generate_response(
    prompt: str,
    provider: str = "auto",
    model: str | None = None,
    context: dict[str, Any] | None = None,
    use_chat_history: bool = True,
    direct_api_key: str | None = None,
    extra_messages: list[dict[str, str]] | None = None,
    allow_actions: bool = True,
) -> str:
    clean_prompt = _as_text(prompt).strip()
    if not clean_prompt:
        return ""

    provider = _as_text(provider).strip().lower() or "auto"
    working_ctx: dict[str, Any] = dict(context or {})
    current_prompt = clean_prompt
    read_pattern = r"\[READ_EVENTS:\s*(.*?)\s*\]"
    fetch_pattern = r"\[FETCH_BOT:\s*(.*?)\s*\]"
    search_pattern = r"\[WEB_SEARCH:\s*(.*?)\s*\]"
    max_rounds = 2
    failed_keys: set[str] = set()
    force_full = False

    if _needs_web_search(clean_prompt) and "web_search_results" not in working_ctx:
        working_ctx["web_search_results"] = await _run_web_search(clean_prompt)
        force_full = True

    if extra_messages:
        history_snapshot = [
            {"role": _as_text(m.get("role")).strip(), "content": _as_text(m.get("content")).strip()}
            for m in extra_messages
            if isinstance(m, dict)
            and _as_text(m.get("role")).strip() in {"user", "assistant"}
            and _as_text(m.get("content")).strip()
        ][-MAX_CHAT_HISTORY_TURNS * 2 :]
    elif use_chat_history:
        history_snapshot = await _load_persistent_history()
    else:
        history_snapshot = []

    for _ in range(max_rounds):
        system_prompt = await _build_system_prompt(
            clean_prompt, working_ctx, force_full_context=force_full
        )
        raw_rep = _as_text(
            await _call_single_model(
                current_prompt,
                provider,
                model,
                system_prompt,
                history_snapshot,
                failed_keys,
                direct_api_key=direct_api_key,
            )
        )

        read_matches = list(re.finditer(read_pattern, raw_rep, flags=re.IGNORECASE))
        fetch_matches = list(re.finditer(fetch_pattern, raw_rep, flags=re.IGNORECASE))
        search_matches = list(re.finditer(search_pattern, raw_rep, flags=re.IGNORECASE))

        if not read_matches and not fetch_matches and not search_matches:
            final_clean = await _traiter_et_sauvegarder_memoire(raw_rep, allow_actions=allow_actions)
            if use_chat_history and not extra_messages and final_clean:
                await _record_turn_history(clean_prompt, final_clean)
            return final_clean

        force_full = True

        if search_matches and "web_search_results" not in working_ctx:
            q_text = _as_text(search_matches[0].group(1)).strip() or clean_prompt
            working_ctx["web_search_results"] = await _run_web_search(q_text)

        if read_matches:
            fetched_events: dict[str, list[dict]] = {}
            for m in read_matches:
                target_bot = manager._resolve_key(_as_text(m.group(1)).strip())
                fetched_events[target_bot] = await db.get_recent_events_for_bot(target_bot, limit=8)
            existing_fetched = working_ctx.get("fetched_events", {})
            existing_fetched.update(fetched_events)
            working_ctx["fetched_events"] = existing_fetched

        if fetch_matches:
            live_pulls: dict[str, Any] = {}
            for m in fetch_matches:
                target_bot = manager._resolve_key(_as_text(m.group(1)).strip())
                live_pulls[target_bot] = await fetch_live_bot_status(target_bot)
            existing_pulls = working_ctx.get("live_bot_pulls", {})
            existing_pulls.update(live_pulls)
            working_ctx["live_bot_pulls"] = existing_pulls

        cleaned_partial = re.sub(read_pattern, "", raw_rep, flags=re.IGNORECASE)
        cleaned_partial = re.sub(fetch_pattern, "", cleaned_partial, flags=re.IGNORECASE)
        cleaned_partial = re.sub(search_pattern, "", cleaned_partial, flags=re.IGNORECASE).strip()
        current_prompt = (
            f"Question initiale : {clean_prompt}\n"
            f"Ébauche précédente : {cleaned_partial}\n"
            "Les données demandées ont été ajoutées au contexte. "
            "Rédige maintenant la réponse finale complète et concise sans balise interne."
        )

    final_prompt = await _build_system_prompt(
        clean_prompt, working_ctx, force_full_context=True
    )
    final_raw = _as_text(
        await _call_single_model(
            current_prompt,
            provider,
            model,
            final_prompt,
            history_snapshot,
            failed_keys,
            direct_api_key=direct_api_key,
        )
    )
    cleaned_final = re.sub(read_pattern, "", final_raw, flags=re.IGNORECASE)
    cleaned_final = re.sub(fetch_pattern, "", cleaned_final, flags=re.IGNORECASE)
    cleaned_final = re.sub(search_pattern, "", cleaned_final, flags=re.IGNORECASE).strip()
    final_clean = await _traiter_et_sauvegarder_memoire(cleaned_final, allow_actions=allow_actions)

    if use_chat_history and not extra_messages and final_clean:
        await _record_turn_history(clean_prompt, final_clean)

    return final_clean


def _assemble_messages(
    system_prompt: str,
    prompt: str,
    history_messages: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": _as_text(system_prompt)}]
    if history_messages:
        for h in history_messages[-MAX_CHAT_HISTORY_TURNS * 2 :]:
            role = _as_text(h.get("role")).strip()
            content = _as_text(h.get("content"))
            if role in {"user", "assistant"} and content:
                messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": _as_text(prompt)})
    return messages


async def _call_openai_format(
    provider: str,
    key: str,
    prompt: str,
    model: str,
    system_prompt: str,
    history_messages: list[dict[str, str]] | None = None,
) -> str:
    url = PROVIDER_URLS.get(provider, PROVIDER_URLS["openai"])
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://brainbot.local"
        headers["X-Title"] = "BrainBot Chat"

    client = await _get_http_client()
    response = await client.post(
        url,
        headers=headers,
        json={
            "model": model,
            "temperature": 0.45,
            "max_tokens": 1400,
            "messages": _assemble_messages(system_prompt, prompt, history_messages),
        },
        timeout=7.5,
    )

    if response.status_code != 200:
        raise Exception(f"Erreur API ({response.status_code}): {_as_text(response.text)[:240]}")

    data = response.json()
    try:
        msg = data["choices"][0]["message"] or {}
        content = _as_text(msg.get("content"))
        if not content:
            tool_calls = msg.get("tool_calls")
            if tool_calls:
                return json.dumps(tool_calls, ensure_ascii=False)
        return content
    except (KeyError, IndexError, TypeError) as e:
        raise Exception(f"Format de réponse invalide : {e}")


async def _call_ollama(
    prompt: str,
    model: str | None,
    system_prompt: str,
    history_messages: list[dict[str, str]] | None = None,
) -> str:
    url, default_model = _get_ollama_config()
    resolved_model = (_as_text(model).strip() or default_model)

    client = await _get_http_client()
    response = await client.post(
        url,
        headers={"Content-Type": "application/json"},
        json={
            "model": resolved_model,
            "messages": _assemble_messages(system_prompt, prompt, history_messages),
        },
        timeout=8.0,
    )
    if response.status_code != 200:
        raise Exception(f"Erreur Ollama ({response.status_code}): {_as_text(response.text)[:240]}")
    data = response.json()
    try:
        msg = data["choices"][0]["message"] or {}
        return _as_text(msg.get("content"))
    except (KeyError, IndexError, TypeError) as e:
        raise Exception(f"Format de réponse Ollama invalide : {e}")
