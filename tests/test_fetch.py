from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from conftest import FakeElement
from PIL import Image, ImageDraw

from wechat_mcp import capture as cap
from wechat_mcp import fetch_messages_by_chat_utils as fm

LIST_ORIGIN = (0.0, 0.0)
WIDTH, HEIGHT = 740, 200


def _canvas(background, size=(WIDTH, HEIGHT)):
    return Image.new("RGB", size, background)


def _sender(img, top, background):
    return fm.classify_sender_detail(img, LIST_ORIGIN, (0, top), (WIDTH, 90), background)[0]


def _bubble(image, box, colour):
    ImageDraw.Draw(image).rounded_rectangle(box, radius=8, fill=colour)


def test_classifier_light_theme_other_and_me():
    bg = (250, 250, 250)
    img = _canvas(bg)
    _bubble(img, (20, 20, 56, 56), (40, 40, 40))  # avatar left
    _bubble(img, (70, 20, 320, 90), (238, 238, 240))  # grey bubble left
    _bubble(img, (400, 110, 700, 180), (149, 236, 105))  # green bubble right
    _bubble(img, (704, 110, 736, 146), (40, 40, 40))  # avatar right
    assert _sender(img, 10, bg) == "OTHER"
    assert _sender(img, 100, bg) == "ME"


def test_classifier_dark_theme():
    bg = (25, 25, 25)
    img = _canvas(bg)
    _bubble(img, (20, 20, 56, 56), (200, 200, 200))
    _bubble(img, (70, 20, 320, 90), (44, 44, 44))
    _bubble(img, (400, 110, 700, 180), (60, 150, 80))
    _bubble(img, (704, 110, 736, 146), (200, 200, 200))
    assert _sender(img, 10, bg) == "OTHER"
    assert _sender(img, 100, bg) == "ME"


def test_classifier_ignores_overlay_scrollbar():
    bg = (250, 250, 250)
    img = _canvas(bg)
    _bubble(img, (20, 20, 56, 56), (40, 40, 40))
    _bubble(img, (70, 20, 320, 90), (238, 238, 240))
    ImageDraw.Draw(img).rectangle((733, 0, 737, HEIGHT), fill=(180, 180, 180))  # scrollbar
    assert _sender(img, 10, bg) == "OTHER"


def test_classifier_unknown_for_empty_or_offscreen_rows():
    bg = (250, 250, 250)
    img = _canvas(bg)
    assert _sender(img, 10, bg) == "UNKNOWN"
    assert _sender(img, -300, bg) == "UNKNOWN"


# Geometry measured on WeChat 4.1.15, dark theme, message list 432 points wide:
# incoming avatar x 20-56, incoming bubble from x 70 (up to 388 for quotes and
# built-in translations), own bubble up to x 360, own avatar x 373-409.
REAL_W = 432
DARK = (30, 30, 31)
GREY = (44, 44, 44)
GREEN = (60, 150, 80)


def _real(height=200):
    return _canvas(DARK, (REAL_W, height))


def _detail(img, top=0, height=None):
    height = img.height if height is None else height
    return fm.classify_sender_detail(img, LIST_ORIGIN, (0, top), (REAL_W, height), DARK)


def test_wide_incoming_quote_is_not_mistaken_for_own_message():
    img = _real()
    _bubble(img, (20, 6, 56, 42), (200, 200, 200))   # avatar
    _bubble(img, (70, 6, 388, 120), GREY)            # reply bubble, almost to the right edge
    _bubble(img, (70, 126, 356, 190), GREY)          # quoted message
    assert _detail(img) == ("OTHER", True)


def test_wide_incoming_row_with_the_avatar_scrolled_out():
    # Top of the row is above the viewport: only the bubble is visible.
    img = _real()
    _bubble(img, (70, 0, 388, 120), GREY)
    _bubble(img, (70, 126, 356, 190), GREY)
    assert _detail(img) == ("OTHER", False)          # content in the gap own bubbles never reach
    plain = _real()
    _bubble(plain, (70, 0, 358, 190), GREY)           # ordinary wide bubble, no avatar: undecidable
    assert _detail(plain) == ("UNKNOWN", False)


def test_own_rows_by_avatar_colour_and_alignment():
    img = _real()
    _bubble(img, (71, 6, 360, 90), GREEN)
    _bubble(img, (373, 6, 409, 42), (200, 200, 200))
    assert _detail(img) == ("ME", True)
    cut = _real()
    _bubble(cut, (71, 0, 360, 90), GREEN)             # avatar scrolled out: the green decides
    assert _detail(cut) == ("ME", False)
    picture = _real()
    _bubble(picture, (147, 0, 359, 180), (240, 240, 240))  # own image, right-aligned, no avatar
    assert _detail(picture) == ("ME", False)


def test_incoming_translation_block_below_a_short_bubble():
    img = _real(140)
    _bubble(img, (20, 6, 56, 42), (200, 200, 200))
    _bubble(img, (70, 6, 163, 44), GREY)
    _bubble(img, (70, 50, 236, 130), GREY)            # "Translated by WeChat" block
    assert _detail(img) == ("OTHER", True)


def test_sender_is_corrected_when_a_cut_off_row_is_seen_whole():
    known = [fm.ChatMessage("ME", "quote row"), fm.ChatMessage("OTHER", "b", by_avatar=True)]
    visible = [fm.ChatMessage("OTHER", "older", by_avatar=True),
               fm.ChatMessage("OTHER", "quote row", by_avatar=True),
               fm.ChatMessage("UNKNOWN", "b")]
    assert [m.text for m in fm._merge_older(visible, known)] == ["older"]
    # The row first seen cut off takes the sender of the whole sighting; a
    # weaker sighting never replaces an avatar-based one.
    assert [(m.sender, m.by_avatar) for m in known] == [("OTHER", True), ("OTHER", True)]
    # The flag is internal.
    assert "by_avatar" not in known[0].to_dict()
    assert fm.ChatMessage("ME", "x") == fm.ChatMessage("ME", "x", by_avatar=True)


def test_oldest_returned_row_must_have_a_settled_sender():
    cut_off = fm.ChatMessage("UNKNOWN", "a")
    whole = fm.ChatMessage("OTHER", "b", by_avatar=True)
    stamp = fm.ChatMessage("SYSTEM", "16:10", kind="system")
    assert not fm._oldest_sender_is_settled([cut_off, whole], last_n=2)
    assert fm._oldest_sender_is_settled([cut_off, whole], last_n=1)  # the cut-off row is not returned
    assert fm._oldest_sender_is_settled([whole, cut_off], last_n=2)
    assert fm._oldest_sender_is_settled([stamp, whole], last_n=2)     # timestamps have no sender
    assert not fm._oldest_sender_is_settled([], last_n=2)


def test_estimate_background_uses_dominant_colour():
    img = _canvas((250, 250, 250))
    _bubble(img, (70, 20, 320, 90), (238, 238, 240))
    assert fm.estimate_background(img) == (250, 250, 250)


def test_merge_older_uses_longest_overlap():
    known = [fm.ChatMessage("ME", t) for t in ["c", "d", "e"]]
    visible = [fm.ChatMessage("ME", t) for t in ["a", "b", "c", "d"]]
    assert [m.text for m in fm._merge_older(visible, known)] == ["a", "b"]
    # Repeated messages: overlap is matched as a sequence, not a single anchor.
    known = [fm.ChatMessage("ME", t) for t in ["x", "x", "y"]]
    visible = [fm.ChatMessage("ME", t) for t in ["w", "x", "x"]]
    assert [m.text for m in fm._merge_older(visible, known)] == ["w"]
    # No overlap: everything visible is treated as older.
    assert len(fm._merge_older(visible, [fm.ChatMessage("ME", "z")])) == 3


def test_message_kind_detection():
    assert fm.message_kind("File\nreport.pdf\n2.1M\n微信电脑版", "OTHER") == "file"
    assert fm.message_kind("Image", "OTHER") == "image"
    assert fm.message_kind("Video", "ME") == "video"
    assert fm.message_kind("Animated Stickers [Thank You]", "OTHER") == "sticker"
    assert fm.message_kind("Voice CallDuration: 00:23", "OTHER") == "voice"
    assert fm.message_kind("[Sticker] Yes", "OTHER") == "sticker"
    assert fm.message_kind("ChannelsWHEAT-Mia", "ME") == "link"
    assert fm.message_kind("https://example.com/x", "ME") == "link"
    assert fm.message_kind("Images are ready", "ME") == "text"
    assert fm.message_kind("16:10", "SYSTEM") == "system"


def test_preview_matches_text():
    assert fm.preview_matches_text("Ivy: [Sticker] Thank\xa0You", "Animated Stickers [Thank\xa0You]")
    assert fm.preview_matches_text("[File] YES-Final.pdf", "File\nYES-Final.pdf\n2.1M\n微信电脑版")
    assert fm.preview_matches_text("wechat-mcp v4 reply test ✅", "wechat-mcp v4 reply test ✅")
    assert not fm.preview_matches_text("[Photo]", "Image")
    assert not fm.preview_matches_text("hello there friend", "completely different")


# ---------------------------------------------------------------------------
# Quotes and WeChat's built-in translation
# ---------------------------------------------------------------------------


def _bubbles(img, sender="OTHER", top=0, height=None):
    height = img.height if height is None else height
    return fm.count_bubbles(img, LIST_ORIGIN, (0, top), (REAL_W, height), sender, DARK)


def test_bubbles_in_a_row_are_counted():
    plain = _real(60)
    _bubble(plain, (70, 8, 200, 45), GREY)
    assert _bubbles(plain) == 1
    translated = _real(140)
    _bubble(translated, (70, 8, 163, 45), GREY)
    _bubble(translated, (70, 49, 236, 128), GREY)     # "Translated by WeChat" block, 4 points below
    assert _bubbles(translated) == 2
    own = _real(140)
    _bubble(own, (300, 8, 360, 45), GREEN)
    _bubble(own, (250, 49, 360, 128), GREEN)
    assert _bubbles(own, "ME") == 2
    assert _bubbles(own) == 0                          # nothing on the incoming side


def test_text_around_a_bubble_is_not_a_bubble():
    img = _real(120)
    draw = ImageDraw.Draw(img)
    for y in range(4, 16, 3):                          # sender name above the bubble in a group chat
        draw.line((70, y, 150, y), fill=(140, 140, 140))
    _bubble(img, (70, 30, 300, 70), GREY)
    draw.line((70, 80, 70, 110), fill=(90, 90, 90))    # the bar of a quote under the bubble
    for y in range(84, 108, 3):
        draw.line((82, y, 260, y), fill=(140, 140, 140))
    assert _bubbles(img) == 1


def test_bubbles_are_unknown_for_a_row_not_whole_in_the_capture():
    img = _real(100)
    _bubble(img, (70, 0, 236, 90), GREY)
    assert _bubbles(img, top=-40, height=140) is None  # the first bubble may be above the viewport
    assert _bubbles(img, top=20, height=140) is None
    assert _bubbles(img, "UNKNOWN") is None


def test_translation_is_split_from_the_message():
    split = fm.split_translation
    assert split("你好，样品已经寄出 Здравствуйте, образцы отправлены") == (
        "你好，样品已经寄出", "Здравствуйте, образцы отправлены")
    # A number or a model code stays with the side it was written on.
    assert split("价格是700 Цена 700") == ("价格是700", "Цена 700")
    assert split("型号 AB-10 Модель AB-10") == ("型号 AB-10", "Модель AB-10")
    assert split("交货期 5 天 Срок 5 дней") == ("交货期 5 天", "Срок 5 дней")
    assert split("好的 ok Хорошо, ok") == ("好的 ok", "Хорошо, ok")
    assert split("第一行 \n第二行 Первая строка\nВторая строка ") == (
        "第一行 \n第二行", "Первая строка\nВторая строка")
    # One language, or two mixed throughout: not a message and its translation.
    assert split("Когда будет готов образец?") is None
    assert split("好的没问题") is None
    assert split("你好Иван，报价是500 Здравствуйте, Иван") is None


def test_quote_is_split_from_the_message():
    assert fm.split_quote("好的\nQuote Alice's message: 价格多少") == ("好的", "Alice: 价格多少")
    assert fm.split_quote("ok\nQuote 's message: Quoted content does not exist.") == (
        "ok", "Quoted content does not exist.")
    assert fm.split_quote("Quote of the day") == ("Quote of the day", None)


def test_parts_are_split_only_on_evidence():
    glued = "样品已经寄出 Образцы отправлены"
    rows = fm._split_parts([
        fm.ChatMessage("OTHER", glued, bubbles=2),
        fm.ChatMessage("OTHER", glued, bubbles=1),     # one bubble: the sender wrote both languages
        fm.ChatMessage("OTHER", "备用件 Запчасть"),      # never seen whole: split, the chat is translated
        fm.ChatMessage("OTHER", "好的 Хорошо\nQuote Bob's message: 可以吗", bubbles=2),
        fm.ChatMessage("OTHER", "File\nprice 表.pdf\n1 MB", kind="file", bubbles=2),
    ])
    assert [(m.text, m.wechat_translation, m.quote) for m in rows] == [
        ("样品已经寄出", "Образцы отправлены", None),
        (glued, None, None),
        ("备用件", "Запчасть", None),
        ("好的", "Хорошо", "Bob: 可以吗"),
        ("File\nprice 表.pdf\n1 MB", None, None),
    ]
    assert set(rows[0].to_dict()) == {"sender", "text", "kind", "sender_name", "quote", "wechat_translation"}


def test_a_cut_off_row_is_not_split_without_a_translated_neighbour():
    glued = "样品已经寄出 Образцы отправлены"
    rows = fm._split_parts([fm.ChatMessage("OTHER", glued), fm.ChatMessage("OTHER", "好的", bubbles=1)])
    assert (rows[0].text, rows[0].wechat_translation) == (glued, None)


def test_bubble_count_survives_a_later_cut_off_sighting():
    known = [fm.ChatMessage("OTHER", "a"), fm.ChatMessage("OTHER", "b", by_avatar=True, bubbles=2)]
    visible = [fm.ChatMessage("OTHER", "a", by_avatar=True, bubbles=2), fm.ChatMessage("OTHER", "b")]
    fm._merge_older(visible, known)
    assert [m.bubbles for m in known] == [2, 2]


# ---------------------------------------------------------------------------
# Background reading
# ---------------------------------------------------------------------------

LIST_FRAME = (0.0, 0.0, float(WIDTH), 600.0)


def _row(y, height, text, bubble=True):
    return FakeElement(
        role="AXStaticText",
        identifier=fm.ID_MESSAGE_BUBBLE if bubble else None,
        title=text,
        position=(0.0, float(y)),
        size=(float(WIDTH), float(height)),
    )


def _message_list(rows):
    return FakeElement(
        role="AXList", identifier="chat_message_list",
        position=LIST_FRAME[:2], size=LIST_FRAME[2:], children=rows,
    )


class _Capturer:
    """Stand-in for MessageAreaCapturer: a blank image, or no capture at all."""

    main_window = FakeElement(role="AXWindow")
    window_id = None
    available = True

    def __init__(self, ax_app, msg_list):
        self.calls = []
        _Capturer.last = self

    def capture(self, allow_activate=True):
        self.calls.append(allow_activate)
        if not self.available and not allow_activate:
            raise fm.CaptureUnavailable("no capture")
        return Image.new("RGB", (WIDTH, 600), (250, 250, 250)), (0.0, 0.0), (float(WIDTH), 600.0)


@pytest.fixture
def background(fake_ax, monkeypatch):
    state = {"activated": 0, "scrolled": 0, "preview": False}
    monkeypatch.setattr(fm, "get_wechat_ax_app", lambda activate=True: object())
    monkeypatch.setattr(fm, "get_current_chat_name", lambda ax_app=None: "Alice")
    monkeypatch.setattr(fm, "is_group_chat", lambda ax_app: False)
    monkeypatch.setattr(fm, "MessageAreaCapturer", _Capturer)
    monkeypatch.setattr(fm, "_preview_matches_last_message", lambda *a: state["preview"])
    monkeypatch.setattr(fm, "get_list_center", lambda el: (10.0, 10.0))

    def activate():
        state["activated"] += 1

    def scrolled(*args):
        state["scrolled"] += 1

    monkeypatch.setattr(fm, "activate_wechat", activate)
    monkeypatch.setattr(fm, "scroll_to_bottom", scrolled)
    monkeypatch.setattr(fm, "scroll_up_small", scrolled)
    return state


def _use(monkeypatch, rows):
    msg_list = _message_list(rows)
    monkeypatch.setattr(fm, "get_messages_list", lambda ax_app: msg_list)
    return msg_list


def test_history_fits_viewport(fake_ax):
    short = _message_list([_row(0, 40, "16:10", bubble=False), _row(40, 120, "hello")])
    assert fm.history_fits_viewport(short)
    full = _message_list([_row(0, 300, "a"), _row(300, 290, "b")])
    assert not fm.history_fits_viewport(full)  # reaches the bottom edge: may scroll
    placeholder = _message_list([_row(0, 0, None), _row(0, 120, "hello")])
    assert not fm.history_fits_viewport(placeholder)  # an unrendered older row
    assert not fm.history_fits_viewport(_message_list([]))


def test_short_chat_is_read_without_taking_the_foreground(background, monkeypatch):
    _use(monkeypatch, [_row(0, 40, "16:10", bubble=False), _row(40, 120, "hello"), _row(160, 60, "ok")])
    rows = fm.fetch_recent_messages(last_n=20)
    assert [m.text for m in rows] == ["16:10", "hello", "ok"]
    # Fewer bubbles than requested, yet nothing is activated or scrolled:
    # the whole history is already in the list.
    assert background["activated"] == 0 and background["scrolled"] == 0
    assert _Capturer.last.calls == [False]


def test_long_chat_at_newest_message_is_read_in_the_background(background, monkeypatch):
    _use(monkeypatch, [_row(0, 300, "a"), _row(300, 300, "b")])
    background["preview"] = True
    assert [m.text for m in fm.fetch_recent_messages(last_n=1)] == ["b"]
    assert background["activated"] == 0 and background["scrolled"] == 0


def test_background_read_is_not_attempted_when_the_list_must_be_scrolled(background, monkeypatch):
    _use(monkeypatch, [_row(0, 300, "a"), _row(300, 300, "b")])
    background["preview"] = True
    fm.fetch_recent_messages(last_n=10, max_scrolls=1)
    # Two rows cannot cover ten: no capture is spent on a background attempt.
    assert False not in _Capturer.last.calls


def test_unsettled_top_row_is_not_returned_from_the_background(background, monkeypatch):
    # Exactly as many rows as asked for, the top one without an avatar in view.
    _use(monkeypatch, [_row(0, 300, "a"), _row(300, 300, "b")])
    background["preview"] = True
    fm.fetch_recent_messages(last_n=2, max_scrolls=1)
    assert background["activated"] == 1


def test_long_chat_needing_history_takes_the_foreground(background, monkeypatch):
    _use(monkeypatch, [_row(0, 300, "a"), _row(300, 300, "b")])
    background["preview"] = True
    fm.fetch_recent_messages(last_n=10, max_scrolls=1)
    # To the bottom, one step up, and back to the newest message at the end.
    assert background["activated"] == 1 and background["scrolled"] == 3


def test_visible_rows_are_read_without_activating_or_scrolling(background, monkeypatch):
    # A long chat scrolled somewhere in the middle: fetch would have to scroll.
    _use(monkeypatch, [_row(0, 300, "a"), _row(300, 300, "b\nQuote Bob's message: c")])
    chat, rows = fm.fetch_visible_messages()
    assert chat == "Alice"
    assert [(m.text, m.quote) for m in rows] == [("a", None), ("b", "Bob: c")]
    assert background["activated"] == 0 and background["scrolled"] == 0
    assert _Capturer.last.calls == [False]


def test_signature_of_the_open_chat_changes_with_what_a_read_would_return(background, monkeypatch):
    monkeypatch.setattr(_Capturer, "last", None)
    _use(monkeypatch, [_row(0, 120, "a"), _row(120, 120, "b")])
    first = fm.visible_signature()
    assert first == fm.visible_signature()  # nothing moved: nothing to read again
    # It needs no picture of the window and takes nothing over.
    assert _Capturer.last is None
    assert background["activated"] == 0 and background["scrolled"] == 0
    _use(monkeypatch, [_row(0, 120, "a"), _row(120, 120, "b"), _row(240, 60, "c")])
    longer = fm.visible_signature()
    _use(monkeypatch, [_row(-30, 120, "a"), _row(90, 120, "b"), _row(210, 60, "c")])
    scrolled = fm.visible_signature()
    monkeypatch.setattr(fm, "get_current_chat_name", lambda ax_app: "Bob")
    other_chat = fm.visible_signature()
    assert len({first, longer, scrolled, other_chat}) == 4


def test_visible_rows_need_a_capture(background, monkeypatch):
    _use(monkeypatch, [_row(0, 300, "a")])
    monkeypatch.setattr(_Capturer, "available", False)
    # The reason names what the user can do about it: the permission, or the window.
    for allowed, reason in ((False, "Screen Recording is not allowed"), (True, "minimised")):
        monkeypatch.setattr(fm, "screen_recording_allowed", lambda: allowed)
        with pytest.raises(RuntimeError, match=f"cannot be captured in the background: .*{reason}"):
            fm.fetch_visible_messages()
    assert background["activated"] == 0


def test_background_read_falls_back_when_the_window_cannot_be_captured(background, monkeypatch):
    _use(monkeypatch, [_row(0, 40, "16:10", bubble=False), _row(40, 120, "hello")])
    monkeypatch.setattr(_Capturer, "available", False)
    rows = fm.fetch_recent_messages(last_n=20, max_scrolls=1)
    assert [m.text for m in rows] == ["16:10", "hello"]
    assert background["activated"] == 1
    assert _Capturer.last.calls[0] is False and True in _Capturer.last.calls


def test_find_window_id_falls_back_to_windows_off_screen(monkeypatch):
    main = {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0, "kCGWindowNumber": 5770,
            "kCGWindowBounds": {"X": 992.0, "Y": 33.0, "Width": 736.0, "Height": 1028.0}}
    popup = {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0, "kCGWindowNumber": 5762,
             "kCGWindowBounds": {"X": 724.0, "Y": 324.0, "Width": 280.0, "Height": 380.0}}
    other = {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowNumber": 1,
             "kCGWindowBounds": {"X": 0.0, "Y": 0.0, "Width": 1728.0, "Height": 1117.0}}
    listings = {"on_screen": [other], "all": [popup, main, other]}

    def window_info(options, relative_to):
        return listings["all" if options == cap.Quartz.kCGWindowListOptionAll else "on_screen"]

    monkeypatch.setattr(cap.Quartz, "CGWindowListCopyWindowInfo", window_info)
    # WeChat on another Space: nothing of it is on screen.
    assert cap.find_window_id(7, (992.0, 33.0, 736.0, 1028.0)) == 5770
    assert cap.find_window_id(7, None) == 5770  # largest window of the process
    listings["on_screen"] = [other, popup]
    assert cap.find_window_id(7, None) == 5762  # on-screen windows are preferred
    # Main window on another Space while a small WeChat window is on this one:
    # the window that matches the frame wins over the one that is merely visible.
    assert cap.find_window_id(7, (992.0, 33.0, 736.0, 1028.0)) == 5770
    assert cap.find_window_id(3, None) is None


def test_window_capture_runs_screencapture_and_leaves_no_file(monkeypatch):
    seen = {}

    def run(command, **options):
        seen["command"], seen["timeout"] = command, options.get("timeout")
        Image.new("RGB", (200, 100), (10, 20, 30)).save(command[-1])
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", run)
    image = cap.capture_window_region(5770, (100.0, 50.0, 100.0, 50.0), (150.0, 60.0, 40.0, 30.0))
    assert image.size == (40, 30)  # a 2x capture comes back in points
    assert seen["command"][0] == cap.SCREENCAPTURE and seen["command"][-3:-1] == ["-l", "5770"]
    assert seen["timeout"] == cap.CAPTURE_TIMEOUT
    assert not os.path.exists(seen["command"][-1])


def test_screen_grab_uses_the_same_guarded_call(monkeypatch):
    seen = {}

    def run(command, **options):
        seen["command"], seen["timeout"] = command, options.get("timeout")
        Image.new("RGB", (80, 60), (10, 20, 30)).save(command[-1])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cap.subprocess, "run", run)
    assert cap.capture_screen_region((10.0, 20.0, 40.0, 30.0)).size == (40, 30)
    assert seen["command"][-3:-1] == ["-R", "10,20,40,30"] and seen["timeout"] == cap.CAPTURE_TIMEOUT
    monkeypatch.setattr(cap.subprocess, "run", lambda command, **options: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError, match="could not be captured"):
        cap.capture_screen_region((10.0, 20.0, 40.0, 30.0))


def test_window_capture_is_none_when_screencapture_fails_or_hangs(monkeypatch):
    paths = []

    def refused(command, **options):
        paths.append(command[-1])
        return SimpleNamespace(returncode=1, stderr=b"could not create image from window")

    def hung(command, **options):
        paths.append(command[-1])
        raise cap.subprocess.TimeoutExpired(command, options.get("timeout"))

    for run in (refused, hung):
        monkeypatch.setattr(cap.subprocess, "run", run)
        assert cap.capture_window_region(5770, (0.0, 0.0, 100.0, 50.0), (0.0, 0.0, 40.0, 30.0)) is None
    assert paths and not any(os.path.exists(path) for path in paths)
