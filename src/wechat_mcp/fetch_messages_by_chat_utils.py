from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from itertools import permutations
from typing import Any, Literal

from ApplicationServices import (
    kAXChildrenAttribute,
    kAXIdentifierAttribute,
    kAXListRole,
    kAXTitleAttribute,
)
from PIL import Image, ImageChops

from .capture import (
    capture_screen_region,
    capture_window_region,
    find_window_id,
    looks_blank,
    screen_recording_allowed,
    recognize_text,
)
from .logging_config import logger
from .wechat_accessibility import (
    ID_MESSAGE_LIST,
    ID_SESSION_ITEM_PREFIX,
    activate_wechat,
    ax_get,
    dfs,
    element_frame,
    element_text,
    ensure_chats_tab,
    find_by_identifier,
    get_current_chat_name,
    get_list_center,
    get_main_window,
    get_session_list,
    get_wechat_ax_app,
    get_wechat_pid,
    post_scroll,
)

ID_MESSAGE_BUBBLE = "chat_bubble_item_view"
ID_CHAT_COUNT_LABEL = "current_chat_count_label"
MESSAGE_LIST_TITLES = ("Messages", "消息")

SenderLabel = Literal["ME", "OTHER", "SYSTEM", "UNKNOWN"]

# Pixels ignored at the edges of the message list when measuring bubbles.
SCROLLBAR_MARGIN_LEFT = 2
SCROLLBAR_MARGIN_RIGHT = 10
MessageKind = Literal[
    "text", "image", "file", "video", "sticker", "voice", "link", "card", "system"
]


def get_messages_list(ax_app: Any) -> Any:
    """
    Find the AX list that contains chat messages in the main WeChat window.
    """
    main_window = ensure_chats_tab(ax_app)

    def is_message_list(el, role, title, identifier):
        return role == kAXListRole and (
            identifier == ID_MESSAGE_LIST or (title or "") in MESSAGE_LIST_TITLES
        )

    msg_list = dfs(main_window, is_message_list)
    if msg_list is None:
        raise RuntimeError("Could not find WeChat 'Messages' list in AX tree")
    return msg_list


def is_group_chat(ax_app: Any) -> bool:
    """WeChat shows a "(N)" member count next to group chat titles."""
    main_window = get_main_window(ax_app)
    label = find_by_identifier(main_window, ID_CHAT_COUNT_LABEL)
    if label is None:
        return False
    value = element_text(label) or ""
    return bool(re.fullmatch(r"\(\d+\)", value.strip()))


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


class CaptureUnavailable(RuntimeError):
    """The window cannot be captured without bringing WeChat to the front."""


class MessageAreaCapturer:
    """
    Captures the message list region, preferring a window-server capture
    (works while WeChat is behind other windows) and falling back to a
    screen grab.
    """

    def __init__(self, ax_app: Any, msg_list: Any):
        self.ax_app = ax_app
        self.msg_list = msg_list
        self.main_window = get_main_window(ax_app)
        self.window_id: int | None = None
        self.uses_window_capture = True
        try:
            self.window_id = find_window_id(get_wechat_pid(), element_frame(self.main_window))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not resolve WeChat window id: %s", exc)

    def capture(
        self, allow_activate: bool = True
    ) -> tuple[Image.Image, tuple[float, float], tuple[float, float]]:
        """
        Capture the message list. With ``allow_activate=False`` WeChat is
        never brought to the front: when the window server cannot deliver
        the window (minimised, no Screen Recording permission) this
        raises CaptureUnavailable instead of falling back to a screen grab.
        """
        frame = element_frame(self.msg_list)
        if frame is None:
            raise RuntimeError("Failed to get bounds for WeChat messages list")
        x, y, w, h = frame
        image: Image.Image | None = None
        window_capture = self.uses_window_capture and self.window_id is not None
        if window_capture:
            window_frame = element_frame(self.main_window)
            if window_frame is not None:
                image = capture_window_region(self.window_id, window_frame, frame)
            if image is not None and looks_blank(image):
                image = None
        if image is None:
            if not allow_activate:
                raise CaptureUnavailable("WeChat window cannot be captured in the background")
            if window_capture:
                logger.info(
                    "Window capture unavailable (Screen Recording permission?); "
                    "falling back to screen grab"
                )
                self.uses_window_capture = False
            activate_wechat()
            time.sleep(0.2)
            image = capture_screen_region(frame)
        return image, (x, y), (w, h)


def capture_message_area(msg_list: Any):
    """
    Backwards compatible helper: capture the visible message area and
    return the image together with the list origin and size (points).
    """
    image = capture_screen_region(element_frame(msg_list))
    frame = element_frame(msg_list)
    return image, (frame[0], frame[1]), (frame[2], frame[3])


# ---------------------------------------------------------------------------
# Scrolling
# ---------------------------------------------------------------------------


def _visible_row_texts(msg_list: Any) -> list[str]:
    texts: list[str] = []
    for child in ax_get(msg_list, kAXChildrenAttribute) or []:
        txt = element_text(child)
        if txt:
            texts.append(txt)
    return texts


def scroll_to_bottom(msg_list: Any, center: tuple[float, float]) -> None:
    """
    Scroll the messages list to the bottom (newest messages) by repeatedly
    sending large negative scroll events until the last visible message
    stabilizes.
    """
    last_text: str | None = None
    stable = 0

    for _ in range(40):
        post_scroll(center, -1000)
        time.sleep(0.05)

        texts = _visible_row_texts(msg_list)
        if not texts:
            continue

        new_last = texts[-1]
        if new_last == last_text:
            stable += 1
            if stable >= 3:
                break
        else:
            last_text = new_last
            stable = 0

    time.sleep(0.2)


def scroll_up_small(center: tuple[float, float]) -> None:
    """
    Scroll slightly upwards to reveal older messages.
    """
    post_scroll(center, 50)
    time.sleep(0.15)


# ---------------------------------------------------------------------------
# Sender classification
# ---------------------------------------------------------------------------


def estimate_background(image) -> tuple[int, int, int]:
    """
    Estimate the chat background colour as the most common colour in the
    capture. Works for both the light and the dark theme.
    """
    pixels = image.load()
    counter: Counter = Counter()
    for y in range(0, image.height, 3):
        for x in range(0, image.width, 3):
            counter[pixels[x, y]] += 1
    if not counter:
        return (250, 250, 250)
    return counter.most_common(1)[0][0]


def _is_wechat_green(pixel) -> bool:
    r, g, b = pixel
    return g > 90 and g > r + 25 and g > b + 25


# Sender geometry, in points from the nearest edge of the message list.
# Measured on WeChat 4.1.15: incoming avatar 20-56 from the left, bubbles
# of either side from 70; own bubbles end 72 before the right edge, the
# own avatar spans 59-23 before it, and the widest incoming bubbles
# (quotes, built-in translations) end 44 before it.

#: Incoming avatars sit within this distance of the left edge.
AVATAR_ZONE_LEFT = 60
#: Own avatars reach into this distance of the right edge; incoming
#: bubbles, even the widest, end before it.
AVATAR_ZONE_RIGHT = 40
#: An avatar is a solid square; anything smaller in a zone is not one.
AVATAR_MIN_SIZE = 10
#: Strip between the end of own bubbles and the own avatar, as distances
#: from the right edge. Content there can only be a wide incoming bubble.
OWN_BUBBLE_GAP_START = 66
OWN_BUBBLE_GAP_END = 61


def _foreground_mask(image, background, tolerance: int = 6):
    """White where the pixel differs from the chat background."""
    diff = ImageChops.difference(image, Image.new("RGB", image.size, background))
    red, green, blue = diff.split()
    strongest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return strongest.point(lambda value: 255 if value > tolerance else 0)


def _has_block(mask, box) -> bool:
    left, top, right, bottom = box
    if right <= left or bottom <= top:
        return False
    bbox = mask.crop(box).getbbox()
    return (
        bbox is not None
        and bbox[2] - bbox[0] >= AVATAR_MIN_SIZE
        and bbox[3] - bbox[1] >= AVATAR_MIN_SIZE
    )


def classify_sender_detail(
    image,
    list_origin,
    message_pos,
    message_size,
    background: tuple[int, int, int] | None = None,
) -> tuple[SenderLabel, bool]:
    """
    Classify a message row as sent by ME or by the OTHER side. The second
    value tells whether the avatar decided it, which is the only reliable
    evidence.

    WeChat 4.x exposes every row as a full-width element, so the AX
    geometry does not reveal the sender; the capture does. The avatar is
    on the left for incoming rows and on the right for own rows. Bubble
    extents alone are ambiguous: a wide incoming bubble (a quote, a
    built-in translation) reaches almost to the right edge, so margins
    flip. When the avatar is cut off by the top of the viewport, fall
    back to the bubble colour and alignment and report the result as not
    avatar-based, so that a later, complete sighting can replace it.
    """
    list_x, list_y = list_origin
    msg_x, msg_y = message_pos
    msg_w, msg_h = message_size

    if background is None:
        background = estimate_background(image)

    rel_top = int(max(0.0, msg_y - list_y))
    rel_bottom = int(min(float(image.height), msg_y - list_y + msg_h))
    if rel_bottom - rel_top < 8:
        return "UNKNOWN", False

    width = image.width
    # WeChat paints an overlay scrollbar along the right edge of the list;
    # ignore that strip (and a hairline on the left).
    x_start = SCROLLBAR_MARGIN_LEFT
    x_end = max(x_start + 1, width - SCROLLBAR_MARGIN_RIGHT)

    row = image.crop((0, rel_top, width, rel_bottom))
    mask = _foreground_mask(row, background)
    height = mask.height

    left_avatar = _has_block(mask, (x_start, 0, AVATAR_ZONE_LEFT, height))
    right_avatar = _has_block(mask, (width - AVATAR_ZONE_RIGHT, 0, x_end, height))
    if left_avatar and not right_avatar:
        return "OTHER", True
    if right_avatar and not left_avatar:
        return "ME", True

    content = mask.crop((x_start, 0, x_end, height))
    bbox = content.getbbox()
    if bbox is None or content.histogram()[255] < 20:
        return "UNKNOWN", False

    pixels, foreground = row.load(), mask.load()
    sampled = green = 0
    for index in range(5):
        y = int(height * (index + 1) / 6)
        for x in range(x_start, x_end):
            if foreground[x, y]:
                sampled += 1
                green += _is_wechat_green(pixels[x, y])
    if sampled and green >= sampled * 0.25:
        return "ME", False

    gap = (width - OWN_BUBBLE_GAP_START, 0, width - OWN_BUBBLE_GAP_END, height)
    if mask.crop(gap).getbbox():
        return "OTHER", False

    left_margin = bbox[0]
    right_margin = content.width - bbox[2]
    if left_margin + 15 < right_margin:
        return "OTHER", False
    if right_margin + 15 < left_margin:
        return "ME", False
    return "UNKNOWN", False


#: Columns every bubble of a side covers: distances from the left edge for
#: incoming rows and from the right edge for own rows.
BUBBLE_COLUMNS_LEFT = (72, 100)
BUBBLE_COLUMNS_RIGHT = (104, 76)
#: The shortest bubble is 37 points tall. The sender name above a bubble in
#: a group chat and a quote under it are text, not a filled shape.
BUBBLE_MIN_HEIGHT = 24


def count_bubbles(
    image,
    list_origin,
    message_pos,
    message_size,
    sender: SenderLabel,
    background: tuple[int, int, int],
) -> int | None:
    """
    How many bubbles a row holds, or None when that cannot be told: the row
    is not whole in the capture or its side is unknown.

    WeChat shows its built-in translation as a second bubble under the
    message, while the row text has the two glued together. The capture is
    the only evidence that a translation is there.
    """
    top = round(message_pos[1] - list_origin[1])
    bottom = round(top + message_size[1])
    if top < 0 or bottom > image.height or sender not in ("ME", "OTHER"):
        return None
    if sender == "OTHER":
        left, right = BUBBLE_COLUMNS_LEFT
    else:
        left, right = (image.width - edge for edge in BUBBLE_COLUMNS_RIGHT)
    if left < 0 or right > image.width or bottom <= top:
        return None
    mask = _foreground_mask(image.crop((left, top, right, bottom)), background)
    # One value per line: the share of the strip that is not background.
    filled = [value >= 230 for value in mask.resize((1, mask.height), Image.BOX).tobytes()]
    count = run = 0
    for line in [*filled, False]:
        if line:
            run += 1
            continue
        count += run >= BUBBLE_MIN_HEIGHT
        run = 0
    return count


# ---------------------------------------------------------------------------
# Message kinds and sender names
# ---------------------------------------------------------------------------

# Bubble titles WeChat 4.x uses for non-text messages.
_EXACT_KINDS: dict[str, MessageKind] = {
    "Image": "image",
    "Video": "video",
    "Sticker": "sticker",
    "Voice": "voice",
}
# Prefixes that need a following separator ("\n", " " or end of text) so
# that ordinary sentences such as "Images are ready" stay text.
_WORD_PREFIXES: tuple[tuple[str, MessageKind], ...] = (
    ("File", "file"),
    ("Image", "image"),
    ("Video", "video"),
    ("Voice", "voice"),
    ("Sticker", "sticker"),
    ("Animated Stickers", "sticker"),
    ("Mini Program", "card"),
    ("Contact Card", "card"),
)
# Prefixes that can be glued to the payload ("ChannelsWHEAT-Mia").
_RAW_PREFIXES: tuple[tuple[str, MessageKind], ...] = (
    ("[File]", "file"),
    ("[Photo]", "image"),
    ("[Image]", "image"),
    ("[Video]", "video"),
    ("[Sticker]", "sticker"),
    ("[Voice]", "voice"),
    ("[Link]", "link"),
    ("Channels", "link"),
    ("[图片]", "image"),
    ("[视频]", "video"),
    ("[动画表情]", "sticker"),
    ("[语音]", "voice"),
    ("[文件]", "file"),
    ("[链接]", "link"),
)


def message_kind(text: str, sender: SenderLabel) -> MessageKind:
    if sender == "SYSTEM":
        return "system"
    stripped = text.strip()
    if stripped in _EXACT_KINDS:
        return _EXACT_KINDS[stripped]
    for prefix, kind in _WORD_PREFIXES:
        if stripped.startswith(prefix) and (
            len(stripped) == len(prefix) or stripped[len(prefix)] in ("\n", " ", "\u00a0")
        ):
            return kind
    for prefix, kind in _RAW_PREFIXES:
        if stripped.startswith(prefix):
            return kind
    if re.match(r"https?://\S+$", stripped):
        return "link"
    return "text"


# Sender name label: painted above the bubble, right of the avatar.
_NAME_STRIP_TOP = 2.0
_NAME_STRIP_HEIGHT = 30.0
_NAME_STRIP_LEFT = 58.0
_NAME_STRIP_WIDTH_RATIO = 0.7


def read_group_sender_name(
    image: Image.Image, list_origin, message_pos, message_size
) -> str | None:
    """
    OCR the sender-name strip above an incoming bubble in a group chat.
    """
    list_x, list_y = list_origin
    msg_x, msg_y = message_pos
    msg_w, msg_h = message_size
    top = msg_y - list_y + _NAME_STRIP_TOP
    bottom = top + _NAME_STRIP_HEIGHT
    if top < 0 or bottom > image.height or msg_h < _NAME_STRIP_HEIGHT + 20:
        return None
    left = _NAME_STRIP_LEFT
    right = min(image.width, left + msg_w * _NAME_STRIP_WIDTH_RATIO)
    strip = image.crop((int(left), int(top), int(right), int(bottom)))
    lines = recognize_text(strip)
    if not lines:
        return None
    name = lines[0].strip()
    return name or None


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


@dataclass
class ChatMessage:
    sender: SenderLabel
    text: str
    kind: MessageKind = "text"
    sender_name: str | None = None
    #: The message this one replies to, as "Name: text".
    quote: str | None = field(default=None, compare=False)
    #: WeChat's own translation shown under the message, when it is there.
    wechat_translation: str | None = field(default=None, compare=False)
    #: The avatar was visible when the sender was decided. Internal: a row
    #: first seen cut off by the viewport is re-labelled when seen whole.
    by_avatar: bool = field(default=False, compare=False, repr=False)
    #: Bubbles counted in the row, None while the row was never seen whole.
    #: Internal, as above.
    bubbles: int | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("by_avatar")
        data.pop("bubbles")
        return data


# The row text is everything the row shows, glued together:
#   "<message> <WeChat translation>\nQuote <name>'s message: <quoted text>"
_QUOTE_RE = re.compile(r"\A(?P<body>.*)\nQuote (?P<name>[^\n]*?)'s message: (?P<quoted>.*)\Z", re.DOTALL)
_TOKEN_RE = re.compile(r"[^\W_]+")
#: Share of letters allowed on the wrong side of the split: a name left in
#: the other alphabet, not a second language.
_STRAY_LETTERS = 0.25


@lru_cache(maxsize=4096)
def _script(char: str) -> str | None:
    """Writing system of a letter ("CJK", "CYRILLIC", "LATIN", ...), None for anything else."""
    if not char.isalpha():
        return None
    return unicodedata.name(char, "").split(" ")[0] or None


def split_quote(text: str) -> tuple[str, str | None]:
    """Separate the message from the message it replies to."""
    match = _QUOTE_RE.match(text)
    if not match:
        return text, None
    name, quoted = match["name"].strip(), match["quoted"].strip()
    return match["body"], f"{name}: {quoted}" if name else quoted


def split_translation(text: str) -> tuple[str, str] | None:
    """
    Split "<message> <translation>" where the two are in different writing
    systems, or return None when the text does not look like such a pair.

    The joint is one of the spaces. The best one leaves the letters of one
    writing system before it and of another after it. Numbers and words in
    a third alphabet (a model code in a Chinese message translated into
    Russian) may sit on either side of several equally good spaces; a
    translation repeats them, so the space that divides them evenly wins,
    and of those the last one, which keeps a doubtful token with the
    message rather than drop it from there.
    """
    scripts = [_script(char) for char in text]
    present = {script for script in scripts if script}
    best_score = 0
    best_pair: tuple[str, str] = ("", "")
    joints: list[int] = []
    for pair in permutations(sorted(present), 2):
        source, target = pair
        total_source, total_target = scripts.count(source), scripts.count(target)
        seen_source = seen_target = 0
        for index, char in enumerate(text):
            if char == " ":
                stray_left, stray_right = seen_target, total_source - seen_source
                kept_left, kept_right = seen_source, total_target - seen_target
                score = kept_left + kept_right - stray_left - stray_right
                if (
                    kept_left
                    and kept_right
                    and stray_left <= (kept_left + stray_left) * _STRAY_LETTERS
                    and stray_right <= (kept_right + stray_right) * _STRAY_LETTERS
                ):
                    if score > best_score:
                        best_score, best_pair, joints = score, pair, []
                    if score == best_score and pair == best_pair:
                        joints.append(index)
            seen_source += scripts[index] == source
            seen_target += scripts[index] == target
    if not joints:
        return None

    def neutral(part: str) -> Counter:
        return Counter(
            token.casefold()
            for token in _TOKEN_RE.findall(part)
            if not any(_script(char) in best_pair for char in token)
        )

    def imbalance(index: int) -> int:
        left, right = neutral(text[:index]), neutral(text[index + 1 :])
        return sum(((left - right) + (right - left)).values())

    joint = min(reversed(joints), key=imbalance) if len(joints) > 1 else joints[0]
    message, translation = text[:joint].rstrip(), text[joint + 1 :].strip()
    return (message, translation) if message and translation else None


def _split_parts(messages: list[ChatMessage]) -> list[ChatMessage]:
    """
    Leave only the message itself in ``text`` and move the quote and
    WeChat's translation to their own fields. Done last: until then rows
    are matched across scrolls by the whole text of the row.

    A translation is split off when the capture showed two bubbles in the
    row. A row that was never whole in a capture (the topmost one, cut
    off by the edge of the list) has no such evidence of its own; it is
    split when another row of the same read has it. WeChat translates a
    chat as a whole, so a neighbour's translation bubble says that the
    Russian tail of this row is one too, not the sender's own words.
    """
    unknown: list[ChatMessage] = []
    translated = False
    for message in messages:
        if message.kind != "text" or message.sender == "SYSTEM":
            continue
        message.text, message.quote = split_quote(message.text)
        if message.bubbles is None:
            unknown.append(message)
        elif message.bubbles >= 2 and (parts := split_translation(message.text)):
            message.text, message.wechat_translation = parts
            translated = True
    if translated:
        for message in unknown:
            if parts := split_translation(message.text):
                message.text, message.wechat_translation = parts
    return messages


def _collect_visible_messages(
    msg_list: Any,
    capturer: MessageAreaCapturer,
    group_chat: bool,
    chat_name: str | None,
    allow_activate: bool = True,
) -> list[ChatMessage]:
    """
    Collect the rows currently rendered in the message list, classifying
    message bubbles by sender and marking timestamps / system notices as
    SYSTEM rows.
    """
    image, list_origin, _ = capturer.capture(allow_activate=allow_activate)
    background = estimate_background(image)

    visible: list[ChatMessage] = []
    for child in ax_get(msg_list, kAXChildrenAttribute) or []:
        text = element_text(child)
        if not text:
            continue

        identifier = ax_get(child, kAXIdentifierAttribute)
        if identifier != ID_MESSAGE_BUBBLE:
            visible.append(ChatMessage(sender="SYSTEM", text=str(text), kind="system"))
            continue

        frame = element_frame(child)
        sender: SenderLabel = "UNKNOWN"
        sender_name: str | None = None
        by_avatar = False
        bubbles: int | None = None
        if frame is not None:
            pos, size = (frame[0], frame[1]), (frame[2], frame[3])
            sender, by_avatar = classify_sender_detail(image, list_origin, pos, size, background)
            bubbles = count_bubbles(image, list_origin, pos, size, sender, background)
            if sender == "OTHER":
                if group_chat:
                    sender_name = read_group_sender_name(image, list_origin, pos, size)
                else:
                    sender_name = chat_name
        visible.append(
            ChatMessage(
                sender=sender,
                text=str(text),
                kind=message_kind(str(text), sender),
                sender_name=sender_name,
                by_avatar=by_avatar,
                bubbles=bubbles,
            )
        )
    return visible


def _merge_older(visible: list[ChatMessage], messages: list[ChatMessage]) -> list[ChatMessage]:
    """
    Align ``visible`` with the already-known ``messages`` on the longest
    overlap between the tail of ``visible`` and the head of ``messages``,
    and return the rows of ``visible`` that precede the known ones.

    Rows in the overlap are being seen again after scrolling. When the
    earlier sighting had no avatar in view (the row was cut off by the top
    of the list) and this one has, ``messages`` takes the row from this one.
    The bubble count, known only for a row seen whole, is carried over
    whichever sighting has it.
    """
    visible_texts = [m.text for m in visible]
    known_texts = [m.text for m in messages]
    overlap = next(
        (
            k
            for k in range(min(len(visible_texts), len(known_texts)), 0, -1)
            if visible_texts[-k:] == known_texts[:k]
        ),
        0,
    )
    older = visible[: len(visible) - overlap]
    for index, seen in enumerate(visible[len(older) :]):
        known = messages[index]
        if seen.bubbles is None:
            seen.bubbles = known.bubbles
        if seen.by_avatar and not known.by_avatar:
            messages[index] = seen
        elif known.bubbles is None:
            known.bubbles = seen.bubbles
    return older


def _oldest_sender_is_settled(rows: list[ChatMessage], last_n: int) -> bool:
    """
    Whether the oldest of the last ``last_n`` rows has a sender that can be
    trusted. The topmost row of a view is usually cut off with its avatar
    out of sight; it is settled once the next view shows it whole, or once
    it falls outside the rows asked for.
    """
    if len(rows) > last_n:
        return True
    return bool(rows) and (rows[0].sender == "SYSTEM" or rows[0].by_avatar)


def _preview_matches_last_message(ax_app: Any, chat_name: str | None, last_text: str) -> bool:
    """
    Decide whether the list is already scrolled to the newest message by
    comparing the session row preview with the last visible bubble.
    """
    if not chat_name:
        return False
    try:
        session_list = get_session_list(get_main_window(ax_app))
    except RuntimeError:
        return False
    for child in ax_get(session_list, kAXChildrenAttribute) or []:
        identifier = ax_get(child, kAXIdentifierAttribute) or ""
        if identifier != f"{ID_SESSION_ITEM_PREFIX}{chat_name}":
            continue
        title = ax_get(child, kAXTitleAttribute) or ""
        preview = " ".join(title.split("\n")[1:2]).strip()
        return preview_matches_text(preview, last_text)
    return False


#: Free space (points) below the last row that proves the list is not scrollable.
VIEWPORT_SLACK = 40.0


def history_fits_viewport(msg_list: Any) -> bool:
    """
    True when the whole chat history is rendered inside the message list:
    every row has a real frame and the last one ends well above the bottom
    edge. Such a list cannot be scrolled, so there is nothing older to
    load and nothing newer below.
    """
    list_frame = element_frame(msg_list)
    rows = ax_get(msg_list, kAXChildrenAttribute) or []
    if list_frame is None or not rows:
        return False
    top, bottom = list_frame[1], list_frame[1] + list_frame[3]
    last_bottom = top
    for row in rows:
        frame = element_frame(row)
        if frame is None or frame[3] <= 0 or frame[1] < top - 1:
            return False
        last_bottom = max(last_bottom, frame[1] + frame[3])
    return last_bottom <= bottom - VIEWPORT_SLACK


def _normalize_for_match(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def preview_matches_text(preview: str, bubble_text: str) -> bool:
    """
    Heuristic match between a session-row preview ("[Sticker] Thank You",
    "Sender: text", "[File] name.pdf") and the text of a bubble.
    """
    p = _normalize_for_match(preview)
    b = _normalize_for_match(bubble_text)
    if len(p) < 4 or len(b) < 4:
        return False
    tail = 6
    return p[-tail:] in b or b[-tail:] in p or b[:10] in p


def _read_in_background(
    ax_app: Any,
    msg_list: Any,
    capturer: MessageAreaCapturer,
    group_chat: bool,
    chat_name: str | None,
    last_n: int,
) -> list[ChatMessage] | None:
    """
    The last ``last_n`` rows when they can be read without bringing WeChat
    to the front, or None when the list has to be scrolled.
    """
    fits = history_fits_viewport(msg_list)
    # Cheap test first: collecting rows costs a window capture, and OCR in
    # group chats, which is wasted when the list has to be scrolled anyway.
    if not fits and len(ax_get(msg_list, kAXChildrenAttribute) or []) < last_n:
        return None
    try:
        visible = _collect_visible_messages(
            msg_list, capturer, group_chat, chat_name, allow_activate=False
        )
    except CaptureUnavailable as exc:
        logger.info("Background read not possible: %s", exc)
        return None
    if not visible:
        return None
    if not fits:
        bubbles = [m for m in visible if m.sender != "SYSTEM"]
        if (
            len(bubbles) < last_n
            or not _oldest_sender_is_settled(visible, last_n)
            or not _preview_matches_last_message(ax_app, chat_name, bubbles[-1].text)
        ):
            return None
    return visible[-last_n:]


def fetch_recent_messages(
    last_n: int = 100,
    max_scrolls: int | None = None,
    allow_background: bool = True,
) -> list[ChatMessage]:
    """
    Fetch the true last N rows from the currently open chat, even when the
    history spans multiple screens.

    Strategy:
    - Read the rows that are rendered right now. When the whole history
      fits in the list, or the rows already cover ``last_n`` and the
      session preview confirms the list is at the newest message, return
      without bringing WeChat to the front. This also works while the
      window is covered or on another Space.
    - Otherwise activate WeChat, scroll to the bottom, and repeatedly
      scroll upwards in small steps, merging newly revealed older rows at
      the front by aligning on the overlap with already-known rows.
    - Bubbles are classified as ME/OTHER/UNKNOWN from a capture of the
      window; timestamps / notices are marked SYSTEM. In group chats the
      sender name above incoming bubbles is recovered with OCR.
    - A quoted message and WeChat's built-in translation, which the row
      text carries glued to the message, go to ``quote`` and
      ``wechat_translation``; ``text`` is the message alone.
    """
    ax_app = get_wechat_ax_app(activate=False)
    msg_list = get_messages_list(ax_app)
    chat_name = get_current_chat_name(ax_app)
    group_chat = is_group_chat(ax_app)
    capturer = MessageAreaCapturer(ax_app, msg_list)

    if allow_background:
        rows = _read_in_background(ax_app, msg_list, capturer, group_chat, chat_name, last_n)
        if rows is not None:
            logger.info(
                "Fetched %d rows without activating WeChat (requested last_n=%d)",
                len(rows),
                last_n,
            )
            return _split_parts(rows)

    activate_wechat()
    center = get_list_center(msg_list)
    scroll_to_bottom(msg_list, center)

    messages: list[ChatMessage] = []
    scrolls = 0
    no_new_counter = 0

    while True:
        visible = _collect_visible_messages(msg_list, capturer, group_chat, chat_name)
        if not visible:
            break

        if not messages:
            messages = visible
        else:
            new_older = _merge_older(visible, messages)
            if new_older:
                messages = new_older + messages
                no_new_counter = 0
            else:
                no_new_counter += 1
                if no_new_counter >= 5:
                    break

        if len(messages) >= last_n and _oldest_sender_is_settled(messages, last_n):
            break

        scroll_up_small(center)

        scrolls += 1
        if max_scrolls is not None and scrolls >= max_scrolls:
            break

    messages = messages[-last_n:]
    if scrolls:
        # Leave the chat at its newest message, not somewhere in its history.
        scroll_to_bottom(msg_list, center)

    logger.info(
        "Fetched %d rows from current chat (requested last_n=%d)",
        len(messages),
        last_n,
    )
    return _split_parts(messages)


def visible_signature() -> str:
    """
    A digest of what ``fetch_visible_messages`` would read: the name of the
    open chat and the rows the list renders, with where they are. While
    it stays the same, reading again would give the same rows.

    No capture and nothing but Accessibility attributes, so a program
    that follows the open chat can ask this every few seconds and take a
    picture of the window only when something has moved.
    """
    ax_app = get_wechat_ax_app(activate=False)
    msg_list = get_messages_list(ax_app)
    rows = [
        (element_text(child) or "", element_frame(child))
        for child in ax_get(msg_list, kAXChildrenAttribute) or []
    ]
    seen = repr((get_current_chat_name(ax_app), element_frame(msg_list), rows))
    return hashlib.sha1(seen.encode("utf-8", "surrogatepass")).hexdigest()


def fetch_visible_messages() -> tuple[str | None, list[ChatMessage]]:
    """
    The name of the open chat and the rows rendered in it right now.

    Never brings WeChat to the front and never scrolls, so it can run
    while the user is reading that chat or working elsewhere. The price is
    that the rows are whatever is on screen: not necessarily the newest,
    and the topmost may be cut off, with an uncertain sender.
    """
    ax_app = get_wechat_ax_app(activate=False)
    msg_list = get_messages_list(ax_app)
    chat_name = get_current_chat_name(ax_app)
    capturer = MessageAreaCapturer(ax_app, msg_list)
    try:
        visible = _collect_visible_messages(
            msg_list, capturer, is_group_chat(ax_app), chat_name, allow_activate=False
        )
    except CaptureUnavailable as exc:
        reason = (
            "it is minimised, or the capture did not arrive in time"
            if screen_recording_allowed()
            else "Screen Recording is not allowed for this application"
        )
        raise RuntimeError(f"The WeChat window cannot be captured in the background: {reason}") from exc
    logger.info("Read %d visible rows without activating WeChat", len(visible))
    return chat_name, _split_parts(visible)
