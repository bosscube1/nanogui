"""Chat transcript widgets.

This module owns the scrollable chat transcript (`ChatView`) and the
individual message bubble widget (`MessageBubble`) used to render both
streaming and finalized user/assistant messages, including fenced code
blocks with a copy-to-clipboard affordance. Wiring this view up to an
actual API client is the responsibility of another module; this file
only builds the widgets and exposes their public API.
"""

import re
from typing import Any

import customtkinter as ctk

from utils.logger import get_logger

logger = get_logger(__name__)

USER_FG: tuple[str, str] = ("#dbeafe", "#1e3a5f")
ASSISTANT_FG: tuple[str, str] = ("#f1f3f5", "#2b2b2b")
USER_HEADER_COLOR: tuple[str, str] = ("#1d4ed8", "#7cb7ff")
ASSISTANT_HEADER_COLOR: tuple[str, str] = ("#495057", "#adb5bd")
CODE_FG: tuple[str, str] = ("#e9ecef", "#1a1a1a")
BUBBLE_RADIUS: int = 10
BUBBLE_PAD: int = 10

_CODE_FENCE_RE = re.compile(r"```([\w+#.-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)


def split_segments(text: str) -> list[tuple[str, str, str]]:
    """Split raw message text into an ordered list of text/code segments.

    Parses triple-backtick fenced code blocks out of `text`. Returns a
    list of `(kind, language, content)` tuples where `kind` is either
    `"text"` or `"code"`. Text chunks (between, before, or after fences)
    that are empty after `.strip()` are omitted. If `text` contains no
    fences at all (including an unterminated trailing fence, since an
    odd/unclosed ``` never completes a match), the whole string is
    returned as a single text segment when non-empty, or `[]` when empty.
    """
    matches = list(_CODE_FENCE_RE.finditer(text))
    if not matches:
        return [("text", "", text)] if text else []

    segments: list[tuple[str, str, str]] = []
    pos = 0
    for match in matches:
        before = text[pos : match.start()]
        if before.strip():
            segments.append(("text", "", before))

        lang = match.group(1) or ""
        code = match.group(2)
        if code.endswith("\n"):
            code = code[:-1]
        segments.append(("code", lang, code))

        pos = match.end()

    tail = text[pos:]
    if tail.strip():
        segments.append(("text", "", tail))

    return segments


class MessageBubble(ctk.CTkFrame):
    """A single chat message bubble (one user turn or one assistant turn).

    Renders a small header (sender name) above a body area. While a
    message is streaming in, the body holds exactly one label that is
    cheaply updated via `append_text()` on every chunk. Once `finalize()`
    is called, the accumulated raw text is parsed into text/code segments
    and re-rendered as a mix of wrapped prose labels and read-only,
    copyable code blocks.
    """

    def __init__(
        self,
        master: Any,
        role: str,
        text: str = "",
        header: str | None = None,
    ) -> None:
        """Create a bubble for `role` (`"user"` or `"assistant"`).

        `text`, if given, seeds the initial streaming content. `header`
        overrides the default sender label (`"You"` for user, `"Assistant"`
        otherwise).
        """
        is_user = role == "user"
        fg_color = USER_FG if is_user else ASSISTANT_FG
        super().__init__(master, fg_color=fg_color, corner_radius=BUBBLE_RADIUS)

        self.role: str = role
        self._text: str = text
        self._finalized: bool = False
        self._wraplength: int = 400
        self._prose_labels: list[ctk.CTkLabel] = []

        header_text = header if header is not None else ("You" if is_user else "Assistant")
        header_color = USER_HEADER_COLOR if is_user else ASSISTANT_HEADER_COLOR
        anchor = "e" if is_user else "w"

        self._header_label: ctk.CTkLabel = ctk.CTkLabel(
            self,
            text=header_text,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=header_color,
            anchor=anchor,
        )
        self._header_label.pack(fill="x", padx=BUBBLE_PAD, pady=(BUBBLE_PAD, 0))

        self._body: ctk.CTkFrame = ctk.CTkFrame(self, fg_color="transparent")
        self._body.pack(fill="both", expand=True, padx=BUBBLE_PAD, pady=(0, BUBBLE_PAD))

        self._stream_label: ctk.CTkLabel | None = ctk.CTkLabel(
            self._body,
            text=self._text,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=13),
            wraplength=self._wraplength,
        )
        self._stream_label.pack(fill="x", anchor="w")
        self._prose_labels.append(self._stream_label)

    def append_text(self, chunk: str) -> None:
        """Append `chunk` to the accumulated text and refresh the streaming label.

        Cheap by design (a single label `configure()` call), so it is
        safe to call hundreds of times per second while tokens stream in.
        """
        self._text += chunk
        if self._stream_label is not None:
            self._stream_label.configure(text=self._text)

    def set_text(self, text: str) -> None:
        """Replace the accumulated text outright and refresh the streaming label."""
        self._text = text
        if self._stream_label is not None:
            self._stream_label.configure(text=self._text)

    def get_text(self) -> str:
        """Return the full raw accumulated text for this bubble."""
        return self._text

    def finalize(self) -> None:
        """Render the accumulated text as parsed text/code segments.

        Destroys the streaming label and replaces the body's contents
        with a vertical stack of widgets built from `split_segments()`:
        wrapped prose labels for text segments, and read-only monospace
        code blocks (with a language header and a Copy button) for code
        segments. Idempotent: a second call is a no-op.
        """
        if self._finalized:
            return
        self._finalized = True

        if self._stream_label is not None:
            self._stream_label.destroy()
            self._stream_label = None
        self._prose_labels = []

        for kind, lang, content in split_segments(self._text):
            if kind == "code":
                self._add_code_block(lang, content)
            else:
                label = ctk.CTkLabel(
                    self._body,
                    text=content,
                    justify="left",
                    anchor="w",
                    font=ctk.CTkFont(size=13),
                    wraplength=self._wraplength,
                )
                label.pack(fill="x", anchor="w", pady=(2, 2))
                self._prose_labels.append(label)

    def _add_code_block(self, lang: str, code: str) -> None:
        """Build one code-block segment: a header row plus a read-only textbox."""
        header_row = ctk.CTkFrame(self._body, fg_color="transparent")
        header_row.pack(fill="x", pady=(4, 0))

        lang_label = ctk.CTkLabel(
            header_row,
            text=lang or "code",
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        lang_label.pack(side="left")

        copy_button = ctk.CTkButton(
            header_row,
            text="Copy",
            width=52,
            height=22,
            command=lambda: self._copy(code),
        )
        copy_button.pack(side="right")

        lines = code.split("\n")
        height = min(max(len(lines), 1) * 19 + 16, 320)

        textbox = ctk.CTkTextbox(
            self._body,
            font=ctk.CTkFont(family="Consolas", size=12),
            fg_color=CODE_FG,
            wrap="none",
            activate_scrollbars=True,
            height=height,
        )
        textbox.pack(fill="x", pady=(2, 4))
        textbox.insert("1.0", code)
        textbox.configure(state="disabled")

    def _copy(self, code: str) -> None:
        """Copy `code` to the system clipboard."""
        try:
            self.clipboard_clear()
            self.clipboard_append(code)
        except Exception:
            logger.exception("Failed to copy code block to clipboard")

    def set_wraplength(self, px: int) -> None:
        """Apply a new wraplength (minimum 200px) to every prose label.

        Affects both the streaming label and any finalized text labels
        currently in the body, and is remembered so labels created later
        (e.g. by `finalize()`) start out with the same value.
        """
        self._wraplength = max(px, 200)
        for label in self._prose_labels:
            label.configure(wraplength=self._wraplength)


class ChatView(ctk.CTkScrollableFrame):
    """Scrollable container holding the ordered list of chat message bubbles."""

    def __init__(self, master: Any, **kwargs: Any) -> None:
        """Create the scrollable transcript view."""
        super().__init__(master, **kwargs)
        self._bubbles: list[MessageBubble] = []
        self._last_width: int = 0
        self._wraplength: int = 400
        self.bind("<Configure>", self._on_configure)

    def _on_configure(self, event: Any) -> None:
        """Recompute and propagate wraplength when the view is resized.

        Debounced: only reacts once the width has changed by more than
        20px since the value that was last applied to the bubbles.
        """
        width = event.width
        if abs(width - self._last_width) <= 20:
            return
        self._last_width = width
        self._wraplength = width - 90
        for bubble in self._bubbles:
            bubble.set_wraplength(self._wraplength)

    def add_message(
        self,
        role: str,
        text: str = "",
        header: str | None = None,
    ) -> MessageBubble:
        """Create, pack, and register a new message bubble.

        User bubbles are right-aligned and assistant bubbles are
        left-aligned, neither spanning the full width of the view. The
        new bubble receives the current wraplength, the view scrolls to
        the bottom, and the bubble is returned to the caller.
        """
        bubble = MessageBubble(self, role=role, text=text, header=header)
        anchor = "e" if role == "user" else "w"
        bubble.pack(fill="none", anchor=anchor, padx=BUBBLE_PAD, pady=(4, 4))
        self._bubbles.append(bubble)
        bubble.set_wraplength(self._wraplength)
        self.scroll_to_bottom()
        return bubble

    def clear(self) -> None:
        """Destroy every bubble widget currently in the transcript and empty the list."""
        for bubble in self._bubbles:
            bubble.destroy()
        self._bubbles = []

    def scroll_to_bottom(self) -> None:
        """Scroll the transcript to show the most recent message.

        Best-effort: `_parent_canvas` is a private CTkScrollableFrame
        attribute that may not exist on some versions, so any failure is
        swallowed.
        """
        try:
            self.update_idletasks()
            self._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass

    def bubble_count(self) -> int:
        """Return the number of bubbles currently in the transcript."""
        return len(self._bubbles)
