"""Modal dialogs for the NanoGPT desktop chat client.

This module owns the first-launch / "API Key…" API-key entry dialog
(:class:`ApiKeyDialog`) and a lightweight, non-blocking notification
widget (:class:`Toast`) used for transient errors and confirmations.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from typing import Any, Optional

import customtkinter as ctk

from api.client import NanoGPTClient, NanoGPTError
from config.manager import get_api_key, set_api_key
from utils.logger import get_logger

logger = get_logger(__name__)

_DIALOG_WIDTH = 460
_DIALOG_HEIGHT = 300

_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "neutral": ("gray40", "gray60"),
    "failure": ("#c92a2a", "#ff8787"),
    "success": ("#2b8a3e", "#69db7c"),
}


class ApiKeyDialog(ctk.CTkToplevel):
    """Modal dialog for entering, testing, and saving the NanoGPT API key.

    Used both for first-launch onboarding (``require_key=True``, in which
    case the dialog cannot be dismissed without saving a key or explicitly
    quitting) and for the regular "API Key…" menu action (``require_key=False``,
    a plain cancellable dialog).

    After ``master.wait_window(dialog)`` returns, callers should inspect
    :attr:`result`: the saved key as a ``str``, or ``None`` if the user
    cancelled.
    """

    def __init__(self, master: Any, *, initial_key: str = "", require_key: bool = False) -> None:
        """Build and display the dialog, centered over ``master``.

        Args:
            master: The parent widget/window this dialog is modal to.
            initial_key: Pre-fills the entry field when non-empty.
            require_key: When True, this is first-launch onboarding: the
                Cancel button reads "Quit" and dismissing the dialog in any
                way leaves :attr:`result` as ``None`` rather than a saved key.
        """
        super().__init__(master)
        self._master_ref = master
        self.require_key = require_key
        self.result: Optional[str] = None
        self._queue: "queue.Queue[tuple[bool, str]]" = queue.Queue()
        self._poll_after_id: Optional[str] = None

        self.title("NanoGPT API Key")
        self.geometry(f"{_DIALOG_WIDTH}x{_DIALOG_HEIGHT}")
        self.resizable(False, False)

        self._center_over_master()

        self.transient(master)
        self.after(120, self._grab_and_focus)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _event: self._on_cancel())

        self._build_widgets()

        if initial_key:
            self.entry.insert(0, initial_key)

    def _center_over_master(self) -> None:
        """Position this dialog over the center of ``master``.

        Guarded with try/except so this still works (falls back to the
        window manager's default placement) if ``master`` is not yet mapped.
        """
        try:
            master_x = self._master_ref.winfo_x()
            master_y = self._master_ref.winfo_y()
            master_w = self._master_ref.winfo_width()
            master_h = self._master_ref.winfo_height()
            x = master_x + (master_w - _DIALOG_WIDTH) // 2
            y = master_y + (master_h - _DIALOG_HEIGHT) // 2
            self.geometry(f"{_DIALOG_WIDTH}x{_DIALOG_HEIGHT}+{x}+{y}")
        except Exception:
            logger.debug("Could not center ApiKeyDialog over master window.")

    def _grab_and_focus(self) -> None:
        """Grab modal input focus after giving the window time to map.

        CTkToplevel is not mapped immediately after construction, and
        calling ``grab_set()`` on an unmapped window raises ``TclError``.
        This is invoked via ``self.after(120, ...)`` from ``__init__``.
        """
        try:
            self.grab_set()
        except Exception:
            logger.debug("grab_set() failed for ApiKeyDialog; continuing non-modally.")
        self.lift()
        self.focus_force()

    def _build_widgets(self) -> None:
        """Construct and lay out all child widgets of the dialog."""
        header = ctk.CTkLabel(
            self,
            text="Enter your NanoGPT API key",
            font=ctk.CTkFont(size=15, weight="bold"),
        )
        header.pack(padx=20, pady=(16, 4), anchor="w")

        info = ctk.CTkLabel(
            self,
            text=(
                "Your key is stored securely in the Windows Credential Manager, "
                "never written to a file on disk. You can get a key from nano-gpt.com."
            ),
            font=ctk.CTkFont(size=11),
            text_color="gray",
            wraplength=410,
            justify="left",
        )
        info.pack(padx=20, pady=(0, 10), anchor="w")

        self.entry = ctk.CTkEntry(self, width=420, show="*", placeholder_text="sk-nano-…")
        self.entry.pack(padx=20, anchor="w")
        self.entry.bind("<Return>", lambda _event: self._on_save())

        self._show_key_var = tk.BooleanVar(value=False)
        show_checkbox = ctk.CTkCheckBox(
            self,
            text="Show key",
            variable=self._show_key_var,
            command=self._toggle_show_key,
        )
        show_checkbox.pack(padx=20, pady=(6, 6), anchor="w")

        self.status = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=_STATUS_COLORS["neutral"],
            wraplength=410,
            justify="left",
        )
        self.status.pack(padx=20, pady=(0, 8), anchor="w")

        button_row = ctk.CTkFrame(self, fg_color="transparent")
        button_row.pack(padx=20, pady=(4, 12), fill="x")

        self.test_btn = ctk.CTkButton(button_row, text="Test Key", command=self._on_test)
        self.test_btn.pack(side="left", padx=(0, 8))

        self.save_btn = ctk.CTkButton(button_row, text="Save", command=self._on_save)
        self.save_btn.pack(side="left", padx=(0, 8))

        cancel_text = "Quit" if self.require_key else "Cancel"
        self.cancel_btn = ctk.CTkButton(button_row, text=cancel_text, command=self._on_cancel)
        self.cancel_btn.pack(side="left")

    def _toggle_show_key(self) -> None:
        """Toggle the entry between masked (``*``) and plain-text display."""
        self.entry.configure(show="" if self._show_key_var.get() else "*")

    def _set_status(self, message: str, kind: str = "neutral") -> None:
        """Update the status label's text and color.

        Args:
            message: Text to display. Must never contain the API key value.
            kind: One of ``"neutral"``, ``"failure"``, ``"success"``.
        """
        self.status.configure(
            text=message, text_color=_STATUS_COLORS.get(kind, _STATUS_COLORS["neutral"])
        )

    def _set_buttons_enabled(self, enabled: bool) -> None:
        """Enable or disable the Test/Save/Cancel buttons together."""
        state = "normal" if enabled else "disabled"
        self.test_btn.configure(state=state)
        self.save_btn.configure(state=state)
        self.cancel_btn.configure(state=state)

    def _on_test(self) -> None:
        """Validate the entered key against the NanoGPT API on a worker thread."""
        key = self.entry.get().strip()
        if not key:
            self._set_status("Enter a key first.", "failure")
            return

        self._set_buttons_enabled(False)
        self._set_status("Checking…", "neutral")

        worker = threading.Thread(target=self._validate_key_worker, args=(key,), daemon=True)
        worker.start()
        self._poll_after_id = self.after(80, self._poll_queue)

    def _validate_key_worker(self, key: str) -> None:
        """Perform the blocking key-validation call off the Tk thread.

        Must not touch any widget directly. The ``(ok, message)`` result is
        placed on :attr:`_queue` for :meth:`_poll_queue` to consume.
        """
        try:
            client = NanoGPTClient(key)
            ok, message = client.validate_key()
        except NanoGPTError as exc:
            ok, message = False, str(exc)
        except Exception as exc:  # noqa: BLE001 - surface unexpected failures to the UI
            logger.exception("Unexpected error while validating the API key.")
            ok, message = False, f"Unexpected error: {exc}"
        self._queue.put((ok, message))

    def _poll_queue(self) -> None:
        """Drain :attr:`_queue` on the Tk thread and reflect the result in the UI.

        Reschedules itself every 80ms until a result arrives, and stops
        rescheduling once the dialog has been destroyed.
        """
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return

        try:
            ok, message = self._queue.get_nowait()
        except queue.Empty:
            self._poll_after_id = self.after(80, self._poll_queue)
            return

        self._set_status(message, "success" if ok else "failure")
        self._set_buttons_enabled(True)
        self._poll_after_id = None

    def _on_save(self) -> None:
        """Persist the entered key via :func:`set_api_key` and close on success."""
        key = self.entry.get().strip()
        if not key:
            self._set_status("Enter a key first.", "failure")
            return

        saved = set_api_key(key)
        if not saved:
            self._set_status(
                "Could not save the key to Windows Credential Manager.", "failure"
            )
            return

        self.result = key
        self._on_close()

    def _on_cancel(self) -> None:
        """Discard any entered key and close the dialog."""
        self.result = None
        self._on_close()

    def _on_close(self) -> None:
        """Cancel any pending queue poll, release the modal grab, and destroy the dialog."""
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None

        try:
            self.grab_release()
        except Exception:
            pass

        self.destroy()


class Toast(ctk.CTkFrame):
    """A lightweight, transient notice overlaid on a master widget.

    Used for errors or confirmations that should not block interaction.
    Auto-dismisses after ``duration_ms`` and can be dismissed early by
    clicking anywhere on it.
    """

    _KIND_COLORS: dict[str, tuple[str, str]] = {
        "info": ("#e7f5ff", "#1c3a52"),
        "error": ("#fff5f5", "#4a1f1f"),
        "success": ("#ebfbee", "#1e3a24"),
    }

    def __init__(
        self, master: Any, message: str, *, kind: str = "info", duration_ms: int = 3200
    ) -> None:
        """Create and display the toast over ``master``.

        Args:
            master: The widget/window to overlay the toast on.
            message: The text to display.
            kind: One of ``"info"``, ``"error"``, ``"success"`` — selects the
                background color.
            duration_ms: Milliseconds before the toast auto-dismisses.
        """
        fg_color = self._KIND_COLORS.get(kind, self._KIND_COLORS["info"])
        super().__init__(master, fg_color=fg_color, corner_radius=8)

        self._label = ctk.CTkLabel(self, text=message, wraplength=420, justify="left")
        self._label.pack(padx=14, pady=10)

        self.bind("<Button-1>", lambda _event: self._dismiss())
        self._label.bind("<Button-1>", lambda _event: self._dismiss())

        self.place(relx=0.5, rely=0.06, anchor="n")
        self._dismiss_after_id = self.after(duration_ms, self._dismiss)

    def _dismiss(self) -> None:
        """Destroy the toast, guarding against it already being gone."""
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass
