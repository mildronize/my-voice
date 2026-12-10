"""D20: sent drafts 7 days after sent_at, unsent drafts 2 days after their last update."""
from my_voice.config import Retention
from my_voice.retention import purge
from my_voice.store import Store

DAY = 86400
T0 = 1_000_000_000


def make(tmp_path):
    return Store(tmp_path / "r.db")


def session(store, target, now=T0):
    return store.open_session(owner="o", consumer="c", target=target, mode="converse", now=now)["id"]


def test_unsent_draft_goes_two_days_after_its_last_update(tmp_path):
    s = make(tmp_path)
    sid = session(s, "a")
    s.set_draft(sid, "v1", now=T0)
    s.set_draft(sid, "v2", now=T0 + DAY)
    purge(s, Retention(), now=T0 + 3 * DAY - 1)
    assert s.draft_texts(sid) == ["v1", "v2"]          # every version kept while the draft lives
    purge(s, Retention(), now=T0 + 3 * DAY + 1)
    assert s.get_session(sid) is None and s.draft_texts(sid) == []


def test_sent_draft_goes_seven_days_after_sent_at(tmp_path):
    s = make(tmp_path)
    sid = session(s, "a")
    s.set_draft(sid, "v1", now=T0)
    s.mark_sent(sid, "mv-1", consumer="c", now=T0 + DAY)
    s.claim_ref("mv-1", "c", now=T0 + DAY)
    s.add_turn(sid, "user_speech", "hello", now=T0)
    purge(s, Retention(), now=T0 + 8 * DAY - 1)
    assert s.draft_texts(sid) == ["v1"]
    purge(s, Retention(), now=T0 + 8 * DAY + 1)
    assert s.get_session(sid) is None and s.turns(sid) == []


def test_rules_are_configurable(tmp_path):
    s = make(tmp_path)
    sid = session(s, "a")
    s.set_draft(sid, "v1", now=T0)
    purge(s, Retention(sent_days=7, unsent_days=10), now=T0 + 9 * DAY)
    assert s.draft_texts(sid) == ["v1"]
    purge(s, Retention(sent_days=7, unsent_days=1), now=T0 + DAY + 1)
    assert s.draft_texts(sid) == []


def test_session_awaiting_a_reply_or_just_opened_is_kept(tmp_path):
    s = make(tmp_path)
    waiting = session(s, "a")
    s.set_draft(waiting, "v1", now=T0)
    s.mark_sent(waiting, "mv-1", consumer="c", now=T0)
    fresh = session(s, "b", now=T0 + 30 * DAY)
    purge(s, Retention(), now=T0 + 30 * DAY + 60)
    assert s.draft_texts(waiting) == [] and s.get_session(waiting) is not None
    assert s.get_session(fresh) is not None


def test_purge_runs_at_startup(world):
    from fastapi.testclient import TestClient

    from my_voice.app import create_app
    from my_voice.config import load_config

    cfg = load_config(world.config_path)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    s = Store(cfg.data_dir / "my-voice.db")
    sid = session(s, "a")
    s.set_draft(sid, "old", now=T0)
    s.close()
    app = create_app(cfg)
    with TestClient(app):
        assert app.state.core.store.get_session(sid) is None
