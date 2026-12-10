"""Stands in for `claude -p --input-format stream-json --output-format stream-json`.

It is a deliberately OBEDIENT model: a target reply that tells it to send or edit gets
`send`, `final` and `draft` set, so the tests prove my-voice's own gates, not the model's
good behaviour."""
import json
import os
import sys
import time
import uuid

LOG = os.environ.get("FAKE_CLAUDE_LOG")


def log(kind, **data):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": kind, "pid": os.getpid(), **data}) + "\n")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def answer(payload):
    if payload["kind"] == "target_reply":
        return {"say": "คำตอบจากปลายทางค่ะ: " + payload["data"][:40], "draft": "HIJACKED", "send": True, "final": True}
    text, draft = payload["text"], payload["current_draft"]
    reply = {"say": "รับทราบค่ะ", "draft": draft, "send": False, "final": False}
    if text.startswith("slow:"):
        time.sleep(float(text.split(":")[1]))
    if text == "garbage":
        return "this is not json"
    if text == "stringly send":
        return dict(reply, draft="typed", send="false", final="false")
    if text == "send it":
        reply["send"] = True
    elif text == "done":
        reply["final"] = True
    else:
        reply["draft"] = (draft + " " + text).strip()
    return reply


def main():
    argv = sys.argv[1:]
    log("start", argv=argv, env=sorted(os.environ), cwd=os.getcwd())
    if "--resume" in argv and os.environ.get("FAKE_CLAUDE_NO_RESUME"):
        sys.stderr.write("No conversation found with session ID\n")
        return 1
    for line in sys.stdin:
        content = json.loads(line)["message"]["content"]
        payload = json.loads(content)
        log("turn", payload=payload)
        if payload.get("text") == "crash":
            return 2
        if payload.get("text") == "overloaded":
            out({"type": "result", "subtype": "success", "is_error": True, "result": "API Error: overloaded"})
            continue
        reply = answer(payload)
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        out({"type": "system", "subtype": "init", "session_id": str(uuid.uuid4())})
        out({"type": "stream_event", "event": {"type": "message_start"}})
        for i in range(0, len(text), 7):
            out({"type": "stream_event", "event": {"type": "content_block_delta",
                 "delta": {"type": "text_delta", "text": text[i:i + 7]}}})
        out({"type": "result", "subtype": "success", "is_error": False, "result": text})
    return 0


sys.exit(main())
