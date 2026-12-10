"""Consumer key -> session -> short-lived widget token, and what the token may touch."""
import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import API_KEY, ORIGIN, OTHER_KEY, bearer, new_session


def test_session_needs_a_known_api_key(client):
    body = {"owner": "mild", "target": "ship:raven"}
    assert client.post("/v1/sessions", json=body).status_code == 401
    assert client.post("/v1/sessions", json=body, headers=bearer("wrong")).status_code == 401
    assert client.post("/v1/sessions", json=body, headers=bearer(API_KEY)).status_code == 200


def test_session_resumes_per_owner_consumer_target(client):
    sid, _, _ = new_session(client, mode="dictate")
    assert new_session(client, mode="dictate")[0] == sid
    assert new_session(client, mode="dictate", owner="other")[0] != sid
    assert new_session(client, mode="dictate", target="ship:zoe")[0] != sid
    assert new_session(client, mode="dictate", key=OTHER_KEY)[0] != sid


def test_converse_needs_a_plugin(client):
    r = client.post("/v1/sessions", headers=bearer(OTHER_KEY),
                    json={"owner": "mild", "target": "x:y", "mode": "converse"})
    assert r.status_code == 400
    new_session(client, mode="talk-through", key=OTHER_KEY)


def test_token_is_bound_to_its_session(client):
    a, token_a, _ = new_session(client, mode="dictate")
    b, token_b, _ = new_session(client, mode="dictate", target="ship:zoe")
    assert client.get(f"/v1/sessions/{a}", headers=bearer(token_a)).status_code == 200
    assert client.get(f"/v1/sessions/{b}", headers=bearer(token_a)).status_code == 403
    assert client.post(f"/v1/sessions/{b}/final", headers=bearer(token_a)).status_code == 403
    assert client.get(f"/v1/sessions/{a}", headers=bearer(API_KEY)).status_code == 401


def test_token_expires_after_15_minutes(client, app):
    now = int(app.state.core.clock())
    app.state.core.clock = lambda: now
    sid, token, data = new_session(client, mode="dictate")
    assert data["expires_at"] == now + 900
    app.state.core.clock = lambda: now + 899
    assert client.get(f"/v1/sessions/{sid}", headers=bearer(token)).status_code == 200
    app.state.core.clock = lambda: now + 900
    assert client.get(f"/v1/sessions/{sid}", headers=bearer(token)).status_code == 401
    with client.websocket_connect(f"/v1/sessions/{sid}/stream", headers={"origin": ORIGIN}) as ws:
        ws.send_json({"type": "auth", "token": token})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
    assert e.value.code == 4401


def test_token_is_stored_hashed(client, app):
    _, token, _ = new_session(client, mode="dictate")
    dump = "\n".join(app.state.core.store.db.iterdump())
    assert "INSERT INTO \"tokens\"" in dump and token not in dump


def test_ws_refuses_cross_session_token(client, connect):
    a, token_a, _ = new_session(client, mode="dictate")
    b, token_b, _ = new_session(client, mode="dictate", target="ship:zoe")
    with connect(b, token_b):
        pass
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(b, token_a):
            pass
    assert e.value.code == 4401


def test_ws_refuses_a_disallowed_origin(client, connect):
    sid, token, _ = new_session(client, mode="dictate")
    with connect(sid, token, origin=ORIGIN) as v:
        assert v.ready["session"]["id"] == sid
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(sid, token, origin="https://evil.example"):
            pass
    assert e.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(sid, token, origin="null"):
            pass
    assert e.value.code == 4403


def test_cors_allows_only_configured_origins(client):
    h = {"Origin": ORIGIN, "Access-Control-Request-Method": "POST",
         "Access-Control-Request-Headers": "authorization,content-type"}
    assert client.options("/v1/tts", headers=h).headers.get("access-control-allow-origin") == ORIGIN
    h["Origin"] = "https://evil.example"
    assert "access-control-allow-origin" not in client.options("/v1/tts", headers=h).headers


def test_health_engines_voices_and_tts(client):
    h = client.get("/v1/health").json()
    assert h["ok"] and h["engines_loaded"] == {"stt": "fake", "tts": "fake"}
    assert client.get("/v1/engines").status_code == 401
    e = client.get("/v1/engines", headers=bearer(API_KEY)).json()
    assert e["stt"]["model"] == "fake-stt" and e["tts"]["engine"] == "fake"
    _, token, _ = new_session(client, mode="dictate")
    v = client.get("/v1/voices", headers=bearer(token)).json()
    assert v["default"] == "fake_a" and v["voices"][0]["engine"] == "fake"
    assert client.post("/v1/tts", json={"text": "hi"}).status_code == 401
    r = client.post("/v1/tts", headers=bearer(token), json={"text": "hi", "speed": 1.2})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert client.post("/v1/tts", headers=bearer(token), json={"text": "hi", "voice": "../x"}).status_code == 400
    assert client.post("/v1/tts", headers=bearer(token), json={"text": "x" * 5000}).status_code == 422


def test_widget_bundle_route(client, app, tmp_path):
    app.state.core.widget_path = tmp_path / "missing.js"
    assert client.get("/widget/my-voice.js").status_code == 404
    (tmp_path / "w.js").write_text("export{}")
    app.state.core.widget_path = tmp_path / "w.js"
    r = client.get("/widget/my-voice.js", headers={"Origin": ORIGIN})
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["access-control-allow-origin"] == ORIGIN
