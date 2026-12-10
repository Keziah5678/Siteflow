"""Assistant Clipper : le contact unique des clients (questions, problèmes, transmission à l'équipe).

Un appel à Claude par message : la fiche de l'appli (prompts/assistant.md) est le prompt système,
mis en cache ; le contexte du client (offre, crédits, vidéos) accompagne la dernière question.
Réponse JSON : {answer, escalate}. Si escalate, l'administrateur est prévenu et peut répondre
depuis Réglages → Messages : sa réponse s'affiche dans la conversation du client.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from . import accounts, llm, notify
from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("assistant")

SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "description": "Réponse au client, en français"},
        "escalate": {"type": "boolean", "description": "true si la demande doit être transmise à l'équipe"},
    },
    "required": ["answer", "escalate"],
    "additionalProperties": False,
}

HISTORY = 20          # messages précédents envoyés à Claude
MAX_CHARS = 2000      # longueur maximale d'une question
TEAM_PREFIX = "[Réponse de l'équipe Clipper] "


class AssistantError(Exception):
    """Erreur à montrer telle quelle au client."""


# Appel à Claude : (cfg, system, history, user_text, schema) -> (texte JSON, modèle, jetons entrée, jetons sortie)
Caller = Callable[[Config, str, list[dict], str, dict], llm.ClaudeResult]


def call_claude(cfg: Config, system: str, history: list[dict], user_text: str, schema: dict) -> llm.ClaudeResult:
    import anthropic

    client = anthropic.Anthropic()
    msg = client.beta.messages.create(
        model=cfg.get("assistant.model", "claude-opus-5-5"),
        max_tokens=int(cfg.get("assistant.max_tokens", 4000)),
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        # La fiche ne change pas d'une question à l'autre : elle est mise en cache (moins cher, plus rapide).
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": cfg.get("assistant.effort", "low"),
                       "format": {"type": "json_schema", "schema": schema}},
        messages=history + [{"role": "user", "content": user_text}],
    )
    if msg.stop_reason == "refusal":
        raise AssistantError("Je ne peux pas répondre à cette demande. Reformulez votre question sur Clipper.")
    text = "".join(b.text for b in msg.content if b.type == "text")
    return llm.ClaudeResult(text, msg.model, msg.usage.input_tokens, msg.usage.output_tokens)


caller: Caller = call_claude  # remplacé dans les tests


# --- Contexte du client -----------------------------------------------------------------

def context(cfg: Config, db: DB, user, links_ok: bool) -> str:
    lines = [f"Date : {datetime.now(timezone.utc).strftime('%d/%m/%Y')}",
             f"Lecture des liens de plateformes (page /lien) : {'ouverte' if links_ok else 'bientôt disponible'}"]
    if user is None:
        lines.append("Visiteur sans compte (pas encore inscrit).")
        return "\n".join(lines)
    if user["is_admin"]:
        lines.append("C'est l'administrateur de Clipper.")
    plan = accounts.plans(cfg).get(user["plan"] or "", {})
    if accounts.is_active(user):
        lim = accounts.limit_credits(cfg, user)
        used = accounts.used_credits(cfg, db, user["id"])
        hours = accounts.used_seconds(db, user["id"]) / 3600
        lines.append(f"Offre : {plan.get('name', user['plan'])} ({'annuelle' if user['billing'] == 'year' else 'mensuelle'})"
                     + (", résiliation prévue en fin de période" if user["cancel_at_end"] else ""))
        if not user["is_admin"]:
            lines.append(f"Ce mois-ci : {used} crédits utilisés sur {int(lim)}, {hours:.1f} h de vidéo sur {plan.get('hours', 0)} h")
    else:
        lines.append(f"Compte créé, sans abonnement actif (statut de paiement : {user['sub_status'] or 'aucun'}).")
    if accounts.has_youtube(cfg, user) and not user["is_admin"]:
        if user["yt_channel"]:
            lines.append(f"Chaîne YouTube connectée : {user['yt_channel']} ; publication automatique : "
                         + (f"{user['auto_pub']} clip(s) par vidéo" if user["auto_pub"] else "désactivée"))
        else:
            lines.append("Offre Pro, chaîne YouTube pas encore connectée.")
    labels = {"en_revue": "clips prêts", "attente_fichier": "nouvelle vidéo de la chaîne, fichier à envoyer"}
    videos = db.user_videos(user["id"], False)[:8]
    if videos:
        lines.append("Dernières vidéos :")
        for v in videos:
            if v["error"]:
                state = "Problème (le traitement a échoué)"
            elif v["paused"]:
                state = "En file d'attente (traitement momentanément interrompu de notre côté)"
            else:
                state = labels.get(v["status"], "l'IA prépare les clips")
            n = sum(c["status"] not in ("hors_duree",) for c in db.clips(v["id"]))
            lines.append(f"- « {v['title'] or 'sans titre'} », importée le {v['created_at'][:10]} : {state}"
                         + (f", {n} clip(s)" if n else ""))
    else:
        lines.append("Aucune vidéo importée pour l'instant.")
    return "\n".join(lines)


# --- Conversation ------------------------------------------------------------------------

def _history(rows) -> list[dict]:
    out: list[dict] = []
    for r in rows[-HISTORY:]:
        if r["role"] == "user":
            out.append({"role": "user", "content": r["content"]})
        else:
            text = (TEAM_PREFIX if r["role"] == "admin" else "") + r["content"]
            out.append({"role": "assistant", "content": text})
    while out and out[0]["role"] != "user":   # l'API veut un message client en premier
        out.pop(0)
    # Deux messages d'affilée du même rôle sont acceptés (fusionnés par l'API).
    return out


def check_rate(cfg: Config, db: DB, owner: tuple[int | None, str | None]) -> None:
    uid, guest = owner
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
    n = db.support_count(uid, guest, since)
    limit = int(cfg.get("assistant.daily_limit_guest" if uid is None else "assistant.daily_limit", 15 if uid is None else 60))
    if n >= limit:
        raise AssistantError("Vous avez posé beaucoup de questions aujourd'hui : réessayez demain. "
                             "Votre dernière demande a bien été enregistrée.")


def ask(cfg: Config, db: DB, user, guest: str | None, message: str, links_ok: bool) -> dict:
    """Pose une question à l'assistant. Renvoie {answer, escalated}."""
    message = (message or "").strip()
    if not message:
        raise AssistantError("Écrivez votre question.")
    if len(message) > MAX_CHARS:
        raise AssistantError(f"Message trop long : {MAX_CHARS} caractères au maximum.")
    uid = user["id"] if user is not None else None
    owner = (uid, None if uid is not None else guest)
    check_rate(cfg, db, owner)
    history = _history(db.support_messages(*owner))
    db.add_support_message(*owner, "user", message)
    system, template = llm.load_prompt(cfg, "assistant")
    user_text = llm.render(template, {"context": context(cfg, db, user, links_ok), "message": message})
    try:
        res = caller(cfg, system, history, user_text, SCHEMA)
        data = llm.extract_json(res.text)
        answer = str(data.get("answer") or "").strip()
        escalate = bool(data.get("escalate"))
        if not answer:
            raise ValueError("réponse vide")
    except AssistantError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("Assistant indisponible : %s", exc)
        answer = ("Je n'arrive pas à répondre pour le moment. Votre message est transmis à l'équipe Clipper, "
                  "qui vous répondra ici même.")
        escalate, res = True, None
    if res is not None:
        db.add_cost(None, "anthropic", "assistant", llm.claude_cost(cfg, res),
                    {"model": res.model, "in": res.input_tokens, "out": res.output_tokens, "user": uid})
    db.add_support_message(*owner, "assistant", answer, escalated=escalate)
    if escalate:
        who = user["email"] if user is not None else "un visiteur"
        try:
            notify.notify(cfg, db, None, "💬 Question d'un client",
                          f"{who} : {message[:120]}", "/messages")
        except Exception as exc:  # noqa: BLE001
            log.warning("Notification « question » : %s", exc)
    return {"answer": answer, "escalated": escalate}


def reply(cfg: Config, db: DB, uid: int | None, guest: str | None, text: str) -> None:
    """Réponse de l'équipe : ajoutée à la conversation, le client est prévenu."""
    text = (text or "").strip()
    if not text:
        raise AssistantError("Réponse vide")
    db.add_support_message(uid, guest, "admin", text)
    db.close_support(uid, guest)
    if uid is not None:
        notify.notify(cfg, db, uid, "💬 L'équipe Clipper vous a répondu", text[:140], "/assistant")


def thread(db: DB, uid: int | None, guest: str | None) -> list[dict]:
    return [{"role": r["role"], "content": r["content"], "at": r["created_at"]}
            for r in db.support_messages(uid, guest)]

