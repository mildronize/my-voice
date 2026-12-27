"""POST /v1/events: a plugin reports that the target replied (contract section 4)."""
import json

from .auth import webhook_ok
from .conversation import ConversationError, Core

MAX_BODY = 1024 * 1024


def accept_event(core: Core, headers, body: bytes) -> dict:
    consumer = core.config.consumers.get(headers.get("x-myvoice-consumer", ""))
    if (consumer is None or consumer.manifest is None or not webhook_ok(
            consumer.manifest.webhook_secret, headers.get("x-myvoice-timestamp", ""),
            headers.get("x-myvoice-signature", ""), body, core.clock())):
        raise ConversationError(401, "bad signature")
    try:
        event = json.loads(body)
        kind, ref, text = event["type"], event["ref"], event.get("text")
        source, status = event.get("source", "hook"), event.get("status")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ConversationError(400, "not an event") from None
    if (kind != "reply_done" or not isinstance(ref, str) or not isinstance(text, (str, type(None)))
            or source not in ("hook", "status") or status not in (None, "idle", "stopped")):
        raise ConversationError(400, "unsupported event")
    row = core.store.get_ref(ref, consumer.name)
    if row is None:
        raise ConversationError(404, "unknown ref")
    if not core.store.claim_ref(ref, consumer.name, core.clock()):
        return {"ok": True, "duplicate": True}
    raw = text if text and text.strip() else None
    if raw:  # stored before we answer 200, so a restart cannot lose it
        core.store.add_turn(row["session_id"], "reply_raw", raw, core.clock(), draft_version=row["draft_version"])
    undelivered = event.get("undelivered") is True  # the message never reached the target, now gone
    core.spawn(core.reply(row["session_id"], ref, raw, source, undelivered))
    return {"ok": True}
