from __future__ import annotations

import pytest
import conftest
from conftest import FakeElement, make_app, make_main_window, session_item

from wechat_mcp import wechat_accessibility as wa


def test_normalize_chat_title_strips_member_count():
    assert wa._normalize_chat_title("My Group(23)") == "My Group"
    assert wa._normalize_chat_title("  Alice ") == "Alice"
    assert wa._normalize_chat_title("Team (2024)") == "Team"


def test_chat_names_match_is_case_insensitive_and_ignores_count():
    assert wa.chat_names_match("File Transfer", "file transfer")
    assert wa.chat_names_match("Migsoft & Yestech(5)", "Migsoft & Yestech")
    assert not wa.chat_names_match("Migsoft & Yestech", "Migsoft and Yestech")
    assert not wa.chat_names_match(None, "x")


def test_parse_session_title_variants():
    row = wa.parse_session_title("Alice", "Alice\nBob: hello\n16:10\nMute Notifications\n")
    assert row.preview == "Bob: hello" and row.time == "16:10" and row.muted is True
    row = wa.parse_session_title("Bob", "Bob\n🙏\nSaturday\n")
    assert row.preview == "🙏" and row.time == "Saturday" and row.muted is False
    row = wa.parse_session_title("Empty", "Empty\nWednesday\n")
    assert row.preview is None and row.time == "Wednesday"
    assert row.unread == 0


def test_parse_session_title_reads_the_unread_badge():
    row = wa.parse_session_title("Alice", "Alice\n[2]\n好的\n10:48\n")
    assert (row.unread, row.preview, row.time) == (2, "好的", "10:48")
    assert row.to_dict()["unread"] == 2
    # A message that only looks like a badge stays a preview.
    row = wa.parse_session_title("Bob", "Bob\n[3]\n10:48\n")
    assert (row.unread, row.preview) == (0, "[3]")


def test_get_main_window_prefers_standard_window_over_search_dialog(fake_ax):
    main = make_main_window([session_item("Alice", "hi", "16:00", y=256)])
    dialog = FakeElement(role="AXWindow", subrole="AXDialog", title="")
    app = make_app(main, [dialog])
    # The dialog is listed first, as WeChat does while searching.
    app.attrs["AXWindows"] = [dialog, main]
    assert wa.get_main_window(app) is main


def test_get_main_window_fails_at_once_without_a_window(fake_ax):
    app = make_app(make_main_window([]))
    app.attrs["AXWindows"] = []
    with pytest.raises(RuntimeError, match="main WeChat window"):
        wa.get_main_window(app)


def test_get_main_window_on_another_space_uses_ax_main_window(fake_ax):
    main = make_main_window([], current_chat="Alice")
    app = make_app(main)
    # On another Space WeChat lists no windows but still answers AXMainWindow.
    app.attrs["AXWindows"] = []
    app.attrs["AXMainWindow"] = main
    assert wa.get_main_window(app) is main
    assert wa.get_current_chat_name(app) == "Alice"


def test_get_main_window_ignores_a_dialog_reported_as_main_window(fake_ax):
    dialog = FakeElement(role="AXWindow", subrole="AXDialog", title="")
    app = make_app(make_main_window([]))
    app.attrs["AXWindows"] = []
    app.attrs["AXMainWindow"] = dialog
    with pytest.raises(RuntimeError, match="main WeChat window"):
        wa.get_main_window(app)


def _activation(monkeypatch, *, frontmost=False, on_screen, window):
    """Run activate_wechat against scripted answers; returns what it did."""
    app = make_app(window) if window is not None else FakeElement(role="AXApplication")
    did = {"activated": 0, "restored": [], "slept": []}
    polls = iter(on_screen)
    monkeypatch.setattr(wa, "is_wechat_frontmost", lambda: frontmost)
    monkeypatch.setattr(wa, "wait_for_user_idle", lambda: None)
    monkeypatch.setattr(wa, "get_wechat_pid", lambda: 7)
    monkeypatch.setattr(wa, "AXUIElementCreateApplication", lambda pid: app)
    monkeypatch.setattr(wa, "_on_screen_window_pids", lambda: [7] if next(polls) else [9])
    monkeypatch.setattr(
        wa, "AXUIElementSetAttributeValue",
        lambda el, attribute, value: did["restored"].append((attribute, value)) or 0,
    )
    monkeypatch.setattr(wa, "activate_bundle", lambda bundle: did.__setitem__("activated", did["activated"] + 1) or True)
    monkeypatch.setattr(wa.time, "sleep", did["slept"].append)
    wa.activate_wechat()
    return did


def test_activate_wechat_does_nothing_when_already_in_front(fake_ax, monkeypatch):
    did = _activation(monkeypatch, frontmost=True, on_screen=[], window=make_main_window([]))
    assert did == {"activated": 0, "restored": [], "slept": []}


def test_activate_wechat_does_not_wait_for_a_window_that_is_already_visible(fake_ax, monkeypatch):
    did = _activation(monkeypatch, on_screen=[True], window=make_main_window([]))
    assert did == {"activated": 1, "restored": [], "slept": []}


def test_activate_wechat_waits_for_a_window_coming_from_another_space(fake_ax, monkeypatch):
    # Not on screen before activation, then two polls until it has slid in.
    did = _activation(monkeypatch, on_screen=[False, False, True], window=make_main_window([]))
    assert did["activated"] == 1 and did["restored"] == []
    assert did["slept"] == [0.05, wa.WINDOW_SETTLE_SECONDS]


def test_activate_wechat_restores_a_minimised_window(fake_ax, monkeypatch):
    window = make_main_window([])
    window.attrs["AXMinimized"] = True
    did = _activation(monkeypatch, on_screen=[False, True], window=window)
    assert did["restored"] == [("AXMinimized", False)]
    assert did["slept"] == [wa.WINDOW_SETTLE_SECONDS]


def _patch_text_writes(monkeypatch, accepted: bool):
    calls = []

    def set_value(element, attribute, value):
        calls.append(("set", value))
        if accepted:
            element.value = value
            return 0
        return -25200

    monkeypatch.setattr(wa, "AXUIElementSetAttributeValue", set_value)
    monkeypatch.setattr(wa, "AXUIElementPerformAction", lambda el, action: calls.append(("action", action)) or 0)
    monkeypatch.setattr(wa, "activate_wechat", lambda: calls.append(("activate", None)))
    monkeypatch.setattr(wa, "click_element_center", lambda el: calls.append(("click", None)))
    monkeypatch.setattr(wa, "paste_text", lambda text: calls.append(("paste", text)))
    monkeypatch.setattr(wa.time, "sleep", lambda seconds: None)
    return calls


def test_set_text_value_writes_in_the_background(fake_ax, monkeypatch):
    box = FakeElement(role="AXTextArea", value="")
    calls = _patch_text_writes(monkeypatch, accepted=True)
    assert wa.set_text_value(box, "你好") is True
    # One Accessibility write: no raise, no activation, no click, no paste.
    assert calls == [("set", "你好")]


def test_set_text_value_takes_the_foreground_before_clicking(fake_ax, monkeypatch):
    box = FakeElement(role="AXTextArea", value="")
    calls = _patch_text_writes(monkeypatch, accepted=False)
    assert wa.set_text_value(box, "你好") is False
    kinds = [kind for kind, _ in calls]
    assert kinds == ["set", "action", "set", "activate", "click", "paste"]
    # Without the click fallback nothing synthetic happens at all.
    calls.clear()
    assert wa.set_text_value(box, "你好", click_fallback=False) is False
    assert "activate" not in [k for k, _ in calls] and "click" not in [k for k, _ in calls]


def test_synthetic_input_is_refused_unless_wechat_is_in_front(fake_ax, monkeypatch):
    posted = []
    monkeypatch.setattr(wa, "CGEventPost", lambda tap, event: posted.append(event))
    monkeypatch.setattr(wa, "is_wechat_frontmost", lambda: False)
    for send in (lambda: wa.click_at(10.0, 20.0), lambda: wa.post_scroll((10.0, 20.0), -5),
                 wa.press_escape, lambda: wa.send_key_with_modifiers(wa.KEYCODE_V, wa.kCGEventFlagMaskCommand),
                 lambda: wa.long_press_element_center(FakeElement(position=(0.0, 0.0), size=(10.0, 10.0)), 0)):
        with pytest.raises(RuntimeError, match="not the frontmost"):
            send()
    # A paste into the wrong application would replace its content: nothing is sent,
    # and the clipboard is put back.
    board = {"text": "what the user copied"}
    pasteboard = type("Pasteboard", (), {
        "stringForType_": lambda self, kind: board["text"],
        "clearContents": lambda self: board.update(text=None),
        "setString_forType_": lambda self, text, kind: board.update(text=text),
    })()
    monkeypatch.setattr(wa, "AppKit", type("AppKit", (), {
        "NSPasteboard": type("NSPasteboard", (), {"generalPasteboard": staticmethod(lambda: pasteboard)}),
        "NSPasteboardTypeString": "public.utf8-plain-text"}))
    monkeypatch.setattr(wa.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="not the frontmost"):
        wa.paste_text("draft")
    assert posted == [] and board["text"] == "what the user copied"
    # Moving the pointer back to where it was is always allowed.
    monkeypatch.setattr(wa, "CGEventCreateMouseEvent", lambda source, kind, point, button: kind)
    wa.move_mouse(1.0, 2.0)
    assert posted == [wa.kCGEventMouseMoved]


def test_nothing_is_clicked_through_a_window_that_covers_wechat(fake_ax, monkeypatch):
    def window(pid, layer, x, y, width, height, alpha=1.0):
        return {"kCGWindowOwnerPID": pid, "kCGWindowLayer": layer, "kCGWindowAlpha": alpha,
                "kCGWindowBounds": {"X": x, "Y": y, "Width": width, "Height": height}}

    listing = [
        window(9, 1000, 0.0, 0.0, 1728.0, 1117.0),            # an overlay of the system: not second-guessed
        window(8, 3, 0.0, 0.0, 1728.0, 1117.0, alpha=0.0),    # an invisible window takes no click
        window(7, 3, 1000.0, 100.0, 440.0, 700.0),            # a panel floating over WeChat's chat list
        window(42, 0, 990.0, 30.0, 740.0, 1030.0),            # WeChat
    ]
    monkeypatch.setattr(wa.Quartz, "CGWindowListCopyWindowInfo", lambda options, relative: listing)
    monkeypatch.setattr(wa, "window_owner_at", conftest.window_owner_at)
    monkeypatch.setattr(wa, "get_wechat_pid", lambda: 42)
    monkeypatch.setattr(wa, "is_wechat_frontmost", lambda: True)
    posted = []
    monkeypatch.setattr(wa, "CGEventPost", lambda tap, event: posted.append(event))
    monkeypatch.setattr(wa, "CGEventCreateMouseEvent", lambda source, kind, point, button: kind)
    assert wa.window_owner_at(1100.0, 300.0) == 7 and wa.window_owner_at(1600.0, 300.0) == 42
    assert wa.window_owner_at(100.0, 300.0) is None
    for send in (lambda: wa.click_at(1100.0, 300.0), lambda: wa.post_scroll((1100.0, 300.0), 3),
                 lambda: wa.long_press_element_center(FakeElement(position=(1090.0, 290.0), size=(20.0, 20.0)), 0)):
        with pytest.raises(wa.Covered, match="covers WeChat"):
            send()
    assert posted == []  # WeChat is in front, and still nothing went to the panel
    wa.click_at(1600.0, 300.0)  # beside the panel the click reaches WeChat
    assert posted == [wa.kCGEventLeftMouseDown, wa.kCGEventLeftMouseUp]


def test_synthetic_mouse_events_are_all_counted(monkeypatch):
    posted = []
    monkeypatch.setattr(wa, "is_wechat_frontmost", lambda: True)
    monkeypatch.setattr(wa, "CGEventPost", lambda tap, event: posted.append(event))
    monkeypatch.setattr(wa, "CGEventCreateMouseEvent", lambda source, kind, point, button: kind)
    before = wa.pointer_move_count()
    wa.click_at(10.0, 20.0)
    wa.move_mouse(30.0, 40.0)
    assert posted == [wa.kCGEventLeftMouseDown, wa.kCGEventLeftMouseUp, wa.kCGEventMouseMoved]
    assert wa.pointer_move_count() - before == 3


def test_ensure_chats_tab_takes_the_foreground_before_clicking_the_tab(fake_ax, monkeypatch):
    session_list = FakeElement(role="AXList", identifier="session_list")
    tab = FakeElement(role="AXButton", title="WeChat", position=(410.0, 300.0), size=(60.0, 36.0))
    main = FakeElement(
        role="AXWindow", subrole="AXStandardWindow", title="WeChat",
        position=(410.0, 204.0), size=(1044.0, 823.0), children=[tab],
    )
    app = make_app(main)
    order = []
    monkeypatch.setattr(wa, "activate_wechat", lambda: order.append("activate"))

    def click(element):
        order.append("click")
        main.children.append(session_list)

    monkeypatch.setattr(wa, "click_element_center", click)
    monkeypatch.setattr(wa.time, "sleep", lambda seconds: None)
    assert wa.ensure_chats_tab(app) is main
    assert order == ["activate", "click"]


def test_get_current_chat_name_uses_name_label(fake_ax, monkeypatch):
    main = make_main_window([], current_chat="Alice")
    app = make_app(main)
    assert wa.get_current_chat_name(app) == "Alice"


def test_visible_session_items_skip_rows_outside_viewport(fake_ax):
    inside = session_item("Alice", "hi", "16:00", y=256)
    partially = session_item("Bob", "yo", "15:00", y=1000)  # bottom edge 1065 > 1023
    main = make_main_window([inside, partially])
    session_list = main.find("session_list")
    items = wa._visible_session_items(session_list)
    assert set(items) == {"Alice"}


def test_find_chat_element_by_name_without_scroll(fake_ax, monkeypatch):
    main = make_main_window([session_item("Alice", "hi", "16:00", y=256)])
    app = make_app(main)
    assert wa.find_chat_element_by_name(app, "alice", scroll=False) is not None
    assert wa.find_chat_element_by_name(app, "Carol", scroll=False) is None


def _search_dialog(rows: list[tuple[str, str | None, float]]):
    children = [
        FakeElement(
            role="AXStaticText",
            title=text,
            identifier=identifier,
            position=(223.0, y),
            size=(320.0, 32.0),
        )
        for text, identifier, y in rows
    ]
    search_list = FakeElement(role="AXList", identifier="search_list", children=children,
                              position=(223.0, 220.0), size=(320.0, 765.0))
    return FakeElement(role="AXWindow", subrole="AXDialog", children=[search_list])


def test_search_entries_prefer_contacts_and_ignore_other_sections(fake_ax):
    dialog = _search_dialog(
        [
            ("Contacts", None, 220),
            ("Anna", "search_item_Anna", 252),
            ("View All(3)", None, 316),
            ("Group Chats", None, 350),
            ("Anna", "search_item_Anna", 382),
            ("Team Anna", "search_item_Team Anna", 446),
            ("Official Accounts", None, 510),
            ("Anna", "search_item_Anna", 542),
            ("Internet search results", None, 606),
            ("Anna", None, 638),
        ]
    )
    search_list = dialog.children[0]
    entries = wa._collect_search_entries(search_list)
    match = wa._find_exact_match_in_entries(entries, "Anna")
    assert match is search_list.children[1]  # the Contacts row
    candidates = wa._summarize_search_candidates(entries)
    assert candidates == {"contacts": ["Anna"], "group_chats": ["Anna", "Team Anna"]}


def test_search_entries_fall_back_to_group_chats(fake_ax):
    dialog = _search_dialog(
        [
            ("Group Chats", None, 220),
            ("Dev Team", "search_item_Dev Team", 252),
            ("Chat History", None, 316),
            ("Dev Team", None, 348),
        ]
    )
    entries = wa._collect_search_entries(dialog.children[0])
    assert wa._find_exact_match_in_entries(entries, "dev team") is dialog.children[0].children[1]
    assert wa._find_exact_match_in_entries(entries, "Dev") is None


def test_open_chat_refuses_when_search_opens_other_chat(fake_ax, monkeypatch):
    main = make_main_window([], current_chat="Someone Else")
    app = make_app(main)
    monkeypatch.setattr(wa, "get_wechat_ax_app", lambda activate=True: app)
    monkeypatch.setattr(wa, "close_search", lambda ax_app: None)
    monkeypatch.setattr(wa, "find_chat_element_by_name", lambda ax_app, name, scroll=True: None)
    monkeypatch.setattr(wa, "focus_and_type_search", lambda ax_app, text: None)
    monkeypatch.setattr(
        wa,
        "_select_contact_from_search_results",
        lambda ax_app, name: (True, {"contacts": ["Alice"], "group_chats": []}),
    )
    monkeypatch.setattr(wa.time, "sleep", lambda s: None)
    result = wa.open_chat_for_contact("Alice")
    assert result is not None and "different chat" in result["error"]
    assert result["opened_chat"] == "Someone Else"


def test_open_chat_returns_candidates_when_no_exact_match(fake_ax, monkeypatch):
    main = make_main_window([], current_chat="Someone Else")
    app = make_app(main)
    monkeypatch.setattr(wa, "get_wechat_ax_app", lambda activate=True: app)
    monkeypatch.setattr(wa, "close_search", lambda ax_app: None)
    monkeypatch.setattr(wa, "find_chat_element_by_name", lambda ax_app, name, scroll=True: None)
    monkeypatch.setattr(wa, "focus_and_type_search", lambda ax_app, text: None)
    monkeypatch.setattr(
        wa,
        "_select_contact_from_search_results",
        lambda ax_app, name: (False, {"contacts": ["Alice B"], "group_chats": []}),
    )
    result = wa.open_chat_for_contact("Alice")
    assert result["candidates"]["contacts"] == ["Alice B"]


def test_dfs_visits_parents_first_and_children_in_order(fake_ax):
    tree = FakeElement(identifier="root", children=[
        FakeElement(identifier="a", children=[FakeElement(identifier="a1"), FakeElement(identifier="a2")]),
        FakeElement(identifier="b"),
    ])
    order = []
    wa.dfs(tree, lambda el, role, title, identifier: order.append(identifier))
    assert order == ["root", "a", "a1", "a2", "b"]


def test_dfs_ends_on_a_tree_that_lists_an_ancestor_as_a_child(fake_ax):
    # Seen with a view embedded in the WeChat window: the recursive search
    # ran out of stack on every read, for as long as that view was shown.
    root = FakeElement(identifier="root")
    root.children = [FakeElement(identifier="loop", children=[root]), FakeElement(identifier="target")]
    assert [el.identifier for el in wa.iter_tree(root)] == ["root", "loop", "target"]  # each element once
    assert wa.find_by_identifier(root, "missing") is None
    assert wa.find_by_identifier(root, "target").identifier == "target"


def test_a_tree_too_large_to_search_is_an_error_not_an_absent_element(fake_ax, monkeypatch):
    monkeypatch.setattr(wa, "DFS_MAX_ELEMENTS", 50)
    root = FakeElement(identifier="root", children=[FakeElement() for _ in range(60)] + [FakeElement(identifier="x")])
    assert wa.find_by_identifier(root, "root") is root  # found before the limit: no error
    with pytest.raises(wa.AXTreeTooLarge):
        wa.find_by_identifier(root, "x")


def test_dfs_survives_a_tree_deeper_than_the_interpreter_stack(fake_ax):
    root = leaf = FakeElement(identifier="root")
    for _ in range(3000):
        child = FakeElement()
        leaf.children = [child]
        leaf = child
    side = FakeElement(identifier="side")
    root.children.append(side)
    assert wa.find_by_identifier(root, "side") is side
    assert wa.find_by_identifier(root, "missing") is None
