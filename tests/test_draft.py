from __future__ import annotations

import types

import pytest

from wechat_mcp import draft_reply_utils as dr
from wechat_mcp import wechat_accessibility as wa


class Box:
    """Stand-in for the chat input field."""

    def __init__(self, value=""):
        self.value = value


@pytest.fixture
def chat(monkeypatch):
    box = Box()
    state = {"chat": "Alice", "waits": 0, "wechat_in_front": False, "activate": []}

    def ax_app(activate=True):
        state["activate"].append(activate)
        return object()

    def set_value(element, text, click_fallback=True):
        element.value = text
        return True

    monkeypatch.setattr(dr, "wait_for_user_idle", lambda: state.__setitem__("waits", state["waits"] + 1))
    monkeypatch.setattr(dr, "is_wechat_frontmost", lambda: state["wechat_in_front"])
    monkeypatch.setattr(dr, "get_wechat_ax_app", ax_app)
    monkeypatch.setattr(dr, "get_current_chat_name", lambda ax_app=None: state["chat"])
    monkeypatch.setattr(dr, "find_input_field", lambda ax_app: box)
    monkeypatch.setattr(dr, "ax_get", lambda element, attribute: element.value)
    monkeypatch.setattr(dr, "set_text_value", set_value)
    return box, state


def test_draft_goes_into_the_box_and_is_not_sent(chat):
    box, state = chat
    result = dr.draft_message("你好，报价收到了", expected_chat="alice")
    assert result == {"drafted": True, "sent": False, "chat_name": "Alice", "draft": "你好，报价收到了"}
    assert box.value == "你好，报价收到了"
    # Background write: WeChat is not brought to the front, and there is
    # nothing to wait for while the person works in another application.
    assert state["activate"] == [False] and state["waits"] == 0


def test_draft_waits_for_a_pause_when_the_user_is_inside_wechat(chat):
    box, state = chat
    state["wechat_in_front"] = True
    assert dr.draft_message("hi", expected_chat="Alice")["drafted"]
    assert state["waits"] == 1 and state["activate"] == [False]


def test_draft_refuses_the_wrong_chat(chat):
    box, state = chat
    state["chat"] = "Bob"
    with pytest.raises(RuntimeError, match="Refusing to draft"):
        dr.draft_message("hi", expected_chat="Alice")
    assert box.value == ""


def test_draft_keeps_what_the_user_is_typing(chat):
    box, _ = chat
    box.value = "half a sentence"
    result = dr.draft_message("hi", expected_chat="Alice")
    assert result["drafted"] is False and result["existing_draft"] == "half a sentence"
    assert box.value == "half a sentence"
    assert dr.draft_message("hi", expected_chat="Alice", replace_existing=True)["drafted"]
    assert box.value == "hi"


def test_draft_is_cleared_if_the_chat_changes_underneath(chat, monkeypatch):
    box, state = chat

    def set_and_switch(element, text, click_fallback=True):
        element.value = text
        if text:
            state["chat"] = "Bob"
        return True

    monkeypatch.setattr(dr, "set_text_value", set_and_switch)
    with pytest.raises(RuntimeError, match="Chat changed"):
        dr.draft_message("hi", expected_chat="Alice")
    assert box.value == ""


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "x" * (dr.MAX_DRAFT_CHARS + 1), "pay to\u202eevil", "zero\u200bwidth", "bell\x07"],
)
def test_check_draft_text_refuses(bad):
    with pytest.raises(ValueError):
        dr.check_draft_text(bad)


def test_check_draft_text_allows_ordinary_text_and_emoji():
    dr.check_draft_text("第一行\n第二行\t1,250.00 元 👨\u200d👩\u200d👧")


def test_no_code_path_can_press_return_or_click_send():
    import inspect

    from wechat_mcp import cli, mcp_server

    assert not hasattr(wa, "press_return") and not hasattr(wa, "KEYCODE_RETURN")
    for module in (wa, dr, mcp_server, cli):
        source = inspect.getsource(module)
        assert "KEYCODE_RETURN" not in source and "press_return" not in source
        assert "SEND_BUTTON" not in source


def test_wait_for_user_idle(monkeypatch):
    monkeypatch.setattr(wa.time, "sleep", lambda s: None)
    readings = iter([0.1, 0.5, 2.5])
    monkeypatch.setattr(wa, "seconds_since_user_input", lambda: next(readings))
    wa.wait_for_user_idle()

    monkeypatch.setattr(wa, "seconds_since_user_input", lambda: 0.0)
    with pytest.raises(RuntimeError, match="in use"):
        wa.wait_for_user_idle(timeout=0)

    monkeypatch.setenv(wa.ENV_IDLE_SECONDS, "0")
    wa.wait_for_user_idle(timeout=0)  # disabled: returns at once


def test_paste_text_restores_the_clipboard(monkeypatch):
    class Pasteboard:
        def __init__(self):
            self.content = "what the user copied"
            self.history = []

        def stringForType_(self, _type):
            return self.content

        def clearContents(self):
            self.content = None

        def setString_forType_(self, text, _type):
            self.content = text
            self.history.append(text)

    pb = Pasteboard()
    fake_appkit = types.SimpleNamespace(
        NSPasteboard=types.SimpleNamespace(generalPasteboard=lambda: pb),
        NSPasteboardTypeString="public.utf8-plain-text",
    )
    monkeypatch.setattr(wa, "AppKit", fake_appkit)
    monkeypatch.setattr(wa, "send_key_with_modifiers", lambda keycode, flags=0: None)
    monkeypatch.setattr(wa.time, "sleep", lambda s: None)
    wa.paste_text("draft")
    assert pb.history == ["draft", "what the user copied"] and pb.content == "what the user copied"
