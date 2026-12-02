from __future__ import annotations

import pytest

from wechat_mcp import mcp_server


def _quiet_focus(monkeypatch):
    monkeypatch.setattr(mcp_server, "get_mouse_location", lambda: (0.0, 0.0))
    monkeypatch.setattr(mcp_server, "move_mouse", lambda x, y: None)
    monkeypatch.setattr(mcp_server, "get_frontmost_bundle_id", lambda: "com.example.terminal")
    monkeypatch.setattr(mcp_server, "activate_bundle", lambda bundle_id: True)
    monkeypatch.setattr(mcp_server, "version_warnings", lambda: [])
    monkeypatch.setattr(mcp_server, "get_wechat_ax_app", lambda activate=True: object())


def test_draft_does_nothing_when_chat_cannot_be_opened(monkeypatch):
    _quiet_focus(monkeypatch)
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda ax_app=None: "Other")
    monkeypatch.setattr(
        mcp_server,
        "open_chat_for_contact",
        lambda name: {"error": "no exact match", "chat_name": name, "candidates": {}},
    )
    drafted = []
    monkeypatch.setattr(
        mcp_server, "draft_message", lambda text, expected_chat, replace_existing=False: drafted.append(text)
    )
    result = mcp_server.draft_reply("Alice", "hi")
    assert result["drafted"] is False and result["sent"] is False and drafted == []
    assert result["tool"] == "draft_reply"


def test_draft_passes_expected_chat_guard(monkeypatch):
    _quiet_focus(monkeypatch)
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda ax_app=None: "Alice")
    calls = []

    def fake_draft(text, expected_chat, replace_existing=False):
        calls.append((text, expected_chat, replace_existing))
        return {"drafted": True, "sent": False, "chat_name": expected_chat, "draft": text}

    monkeypatch.setattr(mcp_server, "draft_message", fake_draft)
    result = mcp_server.draft_reply("Alice", "hi")
    assert result["drafted"] and result["sent"] is False
    assert calls == [("hi", "Alice", False)]


def test_draft_error_carries_diagnostics(monkeypatch):
    _quiet_focus(monkeypatch)
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda ax_app=None: "Alice")

    def boom(text, expected_chat, replace_existing=False):
        raise RuntimeError("Refusing to draft: the open chat is 'Bob', not 'Alice'")

    monkeypatch.setattr(mcp_server, "draft_message", boom)
    monkeypatch.setattr(mcp_server, "failure_context", lambda exc: {"version_status": "tested"})
    result = mcp_server.draft_reply("Alice", "hi")
    assert result["drafted"] is False and result["sent"] is False and "Refusing" in result["error"]
    assert result["diagnostics"]["version_status"] == "tested"


def test_server_exposes_no_way_to_send_or_reach_beyond_chats():
    import asyncio

    names = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert names == {
        "fetch_messages_by_chat",
        "draft_reply",
        "open_chat",
        "list_chats",
        "check_wechat_compatibility",
    }
    for gone in ("reply_to_messages_by_chat", "add_contact_by_wechat_id", "publish_moment_without_media"):
        assert not hasattr(mcp_server, gone)


def test_a_busy_user_is_told_apart_from_a_failure(monkeypatch):
    from wechat_mcp.wechat_accessibility import UserBusy

    _quiet_focus(monkeypatch)
    monkeypatch.setattr(mcp_server, "failure_context", lambda exc: {})

    def typing(chat_name, tool):
        raise UserBusy("The keyboard or mouse is in use")

    monkeypatch.setattr(mcp_server, "_open_target_chat", typing)
    assert mcp_server.open_chat("Alice")["code"] == "busy"
    assert mcp_server.draft_reply("Alice", "hi")["code"] == "busy"

    def broken(chat_name, tool):
        raise RuntimeError("Could not find the main WeChat window")

    monkeypatch.setattr(mcp_server, "_open_target_chat", broken)
    assert "code" not in mcp_server.open_chat("Alice")


def test_read_open_chat_does_not_take_the_foreground(monkeypatch):
    # No ui_session: nothing to wait for and nothing to give back.
    monkeypatch.setattr(mcp_server, "wait_for_user_idle", lambda: pytest.fail("waited"))
    monkeypatch.setattr(mcp_server, "version_warnings", lambda: [])
    monkeypatch.setattr(
        mcp_server, "fetch_visible_messages", lambda: ("Alice", [mcp_server.ChatMessage("OTHER", "hi")])
    )
    result = mcp_server.read_open_chat()
    assert result["chat_name"] == "Alice" and result["messages"][0]["text"] == "hi"

    def broken():
        raise RuntimeError("no window")

    monkeypatch.setattr(mcp_server, "fetch_visible_messages", broken)
    monkeypatch.setattr(mcp_server, "failure_context", lambda exc: {})
    assert mcp_server.read_open_chat()["error"] == "no window"


def test_ui_session_waits_for_idle_when_user_is_in_wechat(monkeypatch):
    monkeypatch.setattr(mcp_server, "get_mouse_location", lambda: (0.0, 0.0))
    monkeypatch.setattr(mcp_server, "move_mouse", lambda x, y: None)
    monkeypatch.setattr(mcp_server, "get_frontmost_bundle_id", lambda: mcp_server.WECHAT_BUNDLE_ID)
    waits = []
    monkeypatch.setattr(mcp_server, "wait_for_user_idle", lambda: waits.append(1))
    with mcp_server.ui_session():
        pass
    with mcp_server.ui_session(wait_if_wechat_in_front=False):
        pass
    assert waits == [1]


def test_fetch_prepends_version_warnings(monkeypatch):
    _quiet_focus(monkeypatch)
    monkeypatch.setattr(mcp_server, "version_warnings", lambda: ["WeChat 9.9 is newer"])
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda ax_app=None: "Alice")
    monkeypatch.setattr(
        mcp_server,
        "fetch_recent_messages",
        lambda last_n: [mcp_server.ChatMessage("ME", "hi")],
    )
    rows = mcp_server.fetch_messages_by_chat("Alice", last_n=1)
    assert rows[0] == {"warnings": ["WeChat 9.9 is newer"]}
    assert rows[1]["text"] == "hi" and rows[1]["kind"] == "text"


def test_ui_session_restores_previous_app(monkeypatch):
    monkeypatch.setattr(mcp_server, "get_mouse_location", lambda: (0.0, 0.0))
    monkeypatch.setattr(mcp_server, "move_mouse", lambda x, y: None)
    state = {"front": "com.example.terminal"}
    monkeypatch.setattr(mcp_server, "get_frontmost_bundle_id", lambda: state["front"])
    restored = []

    def activate(bundle_id):
        restored.append(bundle_id)
        state["front"] = bundle_id
        return True

    monkeypatch.setattr(mcp_server, "activate_bundle", activate)
    with mcp_server.ui_session():
        state["front"] = mcp_server.WECHAT_BUNDLE_ID
    assert restored == ["com.example.terminal"]


def test_open_target_chat_reads_title_without_activating(monkeypatch):
    _quiet_focus(monkeypatch)
    seen = []
    monkeypatch.setattr(mcp_server, "get_wechat_ax_app", lambda activate=True: seen.append(activate) or object())
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda ax_app=None: "Alice")
    assert mcp_server._open_target_chat("alice", "fetch_messages_by_chat") is None
    assert seen == [False]


def test_ui_session_leaves_the_pointer_alone_after_background_work(monkeypatch):
    monkeypatch.setattr(mcp_server, "get_frontmost_bundle_id", lambda: "com.example.terminal")
    monkeypatch.setattr(mcp_server, "get_mouse_location", lambda: (100.0, 200.0))
    restored = []
    monkeypatch.setattr(mcp_server, "move_mouse", lambda x, y: restored.append((x, y)))
    moves = {"n": 0}
    monkeypatch.setattr(mcp_server, "pointer_move_count", lambda: moves["n"])
    with mcp_server.ui_session():
        pass  # read / draft through Accessibility only
    assert restored == []
    with mcp_server.ui_session():
        moves["n"] += 1  # a synthetic click or scroll happened
    assert restored == [(100.0, 200.0)]
