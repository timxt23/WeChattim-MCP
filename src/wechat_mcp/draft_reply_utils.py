"""
Put a reply into the WeChat input box WITHOUT sending it.

This fork never presses Return or clicks Send: the person reads the draft
in WeChat and sends it themselves.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from ApplicationServices import kAXTextAreaRole, kAXValueAttribute

from .logging_config import logger
from .wechat_accessibility import (
    ID_CHAT_INPUT,
    ax_get,
    chat_names_match,
    ensure_chats_tab,
    find_by_identifier,
    get_current_chat_name,
    get_wechat_ax_app,
    is_wechat_frontmost,
    set_text_value,
    wait_for_user_idle,
)

MAX_DRAFT_CHARS = 2000
# Zero-width joiner is part of ordinary emoji sequences; every other
# invisible "format" character (bidi overrides, zero-width spaces, ...) is
# refused so a draft cannot carry text the person does not see.
_ALLOWED_FORMAT_CHARS = {"‍"}
_ALLOWED_CONTROL_CHARS = {"\n", "\t"}


def check_draft_text(text: str) -> None:
    """Raise ValueError when ``text`` must not be placed in the input box."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Draft text is empty")
    if len(text) > MAX_DRAFT_CHARS:
        raise ValueError(
            f"Draft is {len(text)} characters long; the limit is {MAX_DRAFT_CHARS}"
        )
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cc" and ch not in _ALLOWED_CONTROL_CHARS:
            raise ValueError(f"Draft contains a control character (U+{ord(ch):04X})")
        if category == "Cf" and ch not in _ALLOWED_FORMAT_CHARS:
            raise ValueError(
                f"Draft contains an invisible formatting character (U+{ord(ch):04X})"
            )


def find_input_field(ax_app: Any):
    """Locate the chat input text area in the main WeChat window."""
    main_window = ensure_chats_tab(ax_app)
    input_field = find_by_identifier(main_window, ID_CHAT_INPUT, kAXTextAreaRole)
    if input_field is None:
        raise RuntimeError("Could not find WeChat chat input field via Accessibility API")
    return input_field


def draft_message(
    text: str,
    expected_chat: str,
    replace_existing: bool = False,
) -> dict[str, Any]:
    """
    Put ``text`` into the input box of the open chat and stop.

    Refuses when the open chat is not ``expected_chat``, and when the box
    already holds different text (the person may be typing) unless
    ``replace_existing`` is set. Nothing is ever sent.
    """
    check_draft_text(text)
    # The draft is written through Accessibility, which needs neither
    # focus nor pointer: WeChat stays where it is. Only when the person
    # is inside WeChat right now do we wait for a pause in their typing.
    if is_wechat_frontmost():
        wait_for_user_idle()
    ax_app = get_wechat_ax_app(activate=False)

    current = get_current_chat_name(ax_app)
    if not chat_names_match(current, expected_chat):
        raise RuntimeError(
            f"Refusing to draft: the open chat is {current!r}, not {expected_chat!r}"
        )

    input_field = find_input_field(ax_app)
    existing = ax_get(input_field, kAXValueAttribute)
    existing = existing if isinstance(existing, str) else ""
    if existing.strip() and existing != text and not replace_existing:
        return {
            "drafted": False,
            "sent": False,
            "error": (
                "The input box already contains text; nothing was changed. "
                "Ask the user before calling again with replace_existing=true."
            ),
            "existing_draft": existing,
        }

    if not set_text_value(input_field, text):
        raise RuntimeError("Failed to put the draft into the WeChat input field")

    # The chat must still be the expected one after the text went in.
    after = get_current_chat_name(ax_app)
    if not chat_names_match(after, expected_chat):
        set_text_value(input_field, "", click_fallback=False)
        raise RuntimeError(
            f"Chat changed to {after!r} while drafting; the draft was cleared"
        )

    logger.info("Draft of %d characters placed in the input box (not sent)", len(text))
    return {"drafted": True, "sent": False, "chat_name": after, "draft": text}
