"""Appels à Claude : prompts dans prompts/*.md, sorties JSON structurées, cache disque, coût."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("claude")


@dataclass
class ClaudeResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


# Signature d'une fonction d'appel : (cfg, system, user, schema) -> ClaudeResult. Remplaçable dans les tests.
Caller = Callable[[Config, str, str, dict], ClaudeResult]


# --- Prompts -------------------------------------------------------------------

def load_prompt(cfg: Config, name: str) -> tuple[str, str]:
    """Lit prompts/<name>.md et renvoie (système, gabarit utilisateur)."""
    text = (cfg.prompts_dir / f"{name}.md").read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    if "===SYSTEM_END===" not in text:
        return "", text
    system, user = text.split("===SYSTEM_END===", 1)
    return system.strip(), user.strip()


def render(template: str, values: dict[str, Any]) -> str:
    """Remplace les {{variables}}. Une variable inconnue reste telle quelle (visible au débogage)."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def extract_json(text: str) -> Any:
    """Tolère les blocs ```json``` ou du texte autour de l'objet JSON."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("Réponse de Claude sans JSON exploitable")
        return json.loads(text[start:end + 1])


# --- Appel ----------------------------------------------------------------------

def call_claude(cfg: Config, system: str, user: str, schema: dict) -> ClaudeResult:
    import anthropic

    # Sans ANTHROPIC_API_KEY, le client utilise la connexion `ant auth login` si elle existe.
    client = anthropic.Anthropic()
    # Streaming : évite les délais d'attente HTTP sur les longues réponses.
    # Repli côté serveur : si le modèle décline, l'API rejoue la requête sur un autre modèle.
    with client.beta.messages.stream(
        model=cfg.get("claude.model", "claude-opus-5-5"),
        max_tokens=int(cfg.get("claude.max_tokens", 32000)),
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={
            "effort": cfg.get("claude.effort", "high"),
            "format": {"type": "json_schema", "schema": schema},
        },
        system=system,
        messages=[{"role": "user", "content": user}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude a refusé la requête")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Réponse de Claude tronquée (augmente claude.max_tokens)")
    text = "".join(b.text for b in msg.content if b.type == "text")
    return ClaudeResult(text, msg.model, msg.usage.input_tokens, msg.usage.output_tokens)


def claude_cost(cfg: Config, res: ClaudeResult) -> float:
    prices = cfg.get(f"pricing.anthropic.{res.model}") or cfg.get(
        f"pricing.anthropic.{cfg.get('claude.model')}") or {"input": 0, "output": 0}
    return (res.input_tokens * prices["input"] + res.output_tokens * prices["output"]) / 1_000_000


def cached_call(cfg: Config, db: DB, video_id: str, step: str, label: str,
                system: str, user: str, schema: dict, caller: Caller | None = None) -> str:
    """Appelle Claude une seule fois par prompt exact : la réponse est gardée dans data/llm/.

    Une reprise après crash relit le cache au lieu de repayer l'appel.
    """
    caller = caller or call_claude
    key = hashlib.sha256((cfg.get("claude.model", "") + system + user).encode()).hexdigest()[:16]
    cache = cfg.subdir("llm") / f"{video_id}.{label}.{key}.json"
    if cache.exists():
        log.info("[%s] %s : réponse en cache", video_id, label)
        return json.loads(cache.read_text(encoding="utf-8"))["text"]
    log.info("[%s] %s : appel à Claude (%s)…", video_id, label, cfg.get("claude.model"))
    res = caller(cfg, system, user, schema)
    cost = claude_cost(cfg, res)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps({"text": res.text, "model": res.model}, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(cache)
    db.add_cost(video_id, "anthropic", step, cost,
                {"model": res.model, "in": res.input_tokens, "out": res.output_tokens})
    log.info("[%s] %s : %d jetons en entrée, %d en sortie, %.3f $", video_id, label,
             res.input_tokens, res.output_tokens, cost)
    return res.text
