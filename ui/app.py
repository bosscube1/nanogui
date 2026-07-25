"""Main application window for the NanoGPT Desktop chat client.

This module is the integration layer: it owns the top-level Tk window,
the grid layout, the background worker threads that talk to the NanoGPT
API, and the queue-based pump that safely marshals results from those
threads back onto the UI thread. It composes the already-existing
``config``, ``api``, and ``ui`` modules without reimplementing any of
their behaviour.
"""

from __future__ import annotations

import queue
import re
import threading
from typing import Any

import customtkinter as ctk

from api.client import (
    AccessError,
    AuthError,
    NanoGPTClient,
    NanoGPTError,
    NetworkError,
    PlanError,
    RateLimitError,
    StreamError,
)
from config.manager import get_api_key, load_settings, save_settings
from ui.chat_view import ChatView, MessageBubble
from ui.dialogs import ApiKeyDialog, Toast
from ui.sidebar import Sidebar, format_model_label
from utils.logger import get_logger

logger = get_logger(__name__)

# Matches a Tk geometry string of the form "WIDTHxHEIGHT+X+Y" (offsets may
# be negative, e.g. "1100x800-10-10").
_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$")


class MainApp(ctk.CTk):
    """Top-level application window for NanoGPT Desktop.

    Owns the window chrome, the chat layout, the background worker
    threads that stream chat completions from the NanoGPT API, and the
    queue-based pump that moves results from those threads back onto the
    Tk main thread. No widget is ever touched from a worker thread.
    """

    def __init__(self) -> None:
        """Load settings, apply theme, build the layout, and schedule bootstrap."""
        super().__init__()

        self.settings: dict[str, Any] = load_settings()

        ctk.set_appearance_mode(self.settings.get("theme", "dark"))
        ctk.set_default_color_theme("blue")

        self.title("NanoGPT Desktop")
        self.minsize(900, 700)
        self._restore_geometry()

        self.client: NanoGPTClient | None = None
        self.messages: list[dict[str, str]] = []
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.current_bubble: MessageBubble | None = None
        self.models: list[dict[str, Any]] = []
        self.is_streaming: bool = False
        # Tracks whether the last status message came from an error, so the
        # "done" handler knows not to clobber it with "Ready".
        self._pending_error_status: bool = False
        # Guards against stacking modal key dialogs from a nested event loop.
        self._key_dialog_open: bool = False

        self._build_layout()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._process_queue)
        self.after(200, self._bootstrap)

    # ------------------------------------------------------------------
    # Startup helpers
    # ------------------------------------------------------------------

    def _restore_geometry(self) -> None:
        """Restore the saved window geometry, guarding against bad or off-screen values."""
        geometry = self.settings.get("window_geometry")
        if not geometry:
            self.geometry("1100x800")
            return
        try:
            match = _GEOMETRY_RE.match(str(geometry))
            if match:
                width, height, x_str, y_str = match.groups()
                x, y = int(x_str), int(y_str)
                screen_w = self.winfo_screenwidth()
                screen_h = self.winfo_screenheight()
                if x < 0 or y < 0 or x >= screen_w or y >= screen_h:
                    self.geometry(f"{width}x{height}")
                else:
                    self.geometry(str(geometry))
            else:
                self.geometry(str(geometry))
        except Exception:
            logger.exception("Failed to restore window geometry; using default.")
            self.geometry("1100x800")

    def _build_layout(self) -> None:
        """Construct the grid layout: sidebar, chat view, input row, status bar."""
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=0)

        self.sidebar = Sidebar(
            self,
            width=340,
            on_change_key=self._on_change_key,
            on_refresh_models=self._refresh_models,
            on_new_chat=self._on_new_chat,
            on_model_change=self._on_model_change,
            on_theme_toggle=self._on_theme_toggle,
            settings=self.settings,
        )
        self.sidebar.grid(row=0, column=0, rowspan=3, sticky="nsw")
        self.sidebar.grid_propagate(False)

        self.chat_view = ChatView(self)
        self.chat_view.grid(row=0, column=1, sticky="nsew", padx=8, pady=(8, 4))

        input_frame = ctk.CTkFrame(self)
        input_frame.grid(row=1, column=1, sticky="ew", padx=8, pady=4)
        input_frame.grid_columnconfigure(0, weight=1)

        self.input_box = ctk.CTkTextbox(input_frame, height=60, wrap="word")
        self.input_box.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.input_box.bind("<Control-Return>", self._on_send)
        self.input_box.bind("<KeyRelease>", self._on_input_key_release)

        self.send_btn = ctk.CTkButton(
            input_frame, text="Send", width=90, command=self._on_send
        )
        self.send_btn.grid(row=0, column=1, padx=(0, 4))

        self.stop_btn = ctk.CTkButton(
            input_frame,
            text="Stop",
            width=90,
            fg_color=("#c92a2a", "#a51111"),
            hover_color=("#a51111", "#7d0d0d"),
            command=self._on_stop,
        )
        # Not gridded here on purpose: only shown while streaming.

        status_frame = ctk.CTkFrame(self, fg_color="transparent")
        status_frame.grid(row=2, column=1, sticky="ew", padx=8, pady=(0, 4))
        status_frame.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            status_frame, text="Ready", anchor="w", font=ctk.CTkFont(size=11)
        )
        self.status_label.grid(row=0, column=0, sticky="w")

        self.model_hint = ctk.CTkLabel(
            status_frame,
            text="",
            anchor="e",
            font=ctk.CTkFont(size=11),
            text_color="gray",
        )
        self.model_hint.grid(row=0, column=1, sticky="e")

    def _on_input_key_release(self, event: Any = None) -> None:
        """Auto-expand the input box height based on line count (clamped 1..5)."""
        line_count = self.input_box.get("1.0", "end-1c").count("\n") + 1
        clamped = max(1, min(5, line_count))
        new_height = clamped * 22 + 16
        current_height = self.input_box.cget("height")
        if current_height != new_height:
            self.input_box.configure(height=new_height)

    # ------------------------------------------------------------------
    # Bootstrap and model loading
    # ------------------------------------------------------------------

    def _bootstrap(self) -> None:
        """Ensure we have an API key, build the client, and load the model list."""
        key = get_api_key()
        if key is None:
            key = self._open_key_dialog(require=True)
            if key is None:
                self.destroy()
                return
        self.client = NanoGPTClient(key)
        self._refresh_models()

    def _open_key_dialog(self, require: bool = False) -> str | None:
        """Open the API key dialog; on success, replace the client and return the key."""
        if self._key_dialog_open:
            # wait_window() runs a nested event loop, so the queue pump keeps
            # firing while the dialog is up. Without this guard a second auth
            # error (e.g. models and a stream failing together) would stack a
            # second modal on top of the first.
            return None
        self._key_dialog_open = True
        try:
            dlg = ApiKeyDialog(self, require_key=require)
            self.wait_window(dlg)
        finally:
            self._key_dialog_open = False
        if dlg.result is not None:
            try:
                if self.client is not None:
                    self.client.close()
            except Exception:
                logger.exception("Failed to close previous API client.")
            self.client = NanoGPTClient(dlg.result)
            return dlg.result
        return None

    def _refresh_models(self) -> None:
        """Fetch the model list from the API on a background thread."""
        self._set_status("Loading models…")

        client = self.client

        def worker() -> None:
            if client is None:
                return
            try:
                models = client.get_models(detailed=True)
                self.queue.put({"type": "models", "models": models})
            except AuthError:
                self.queue.put(
                    {"type": "error", "message": "Invalid API key.", "kind": "auth"}
                )
            except NanoGPTError as exc:
                self.queue.put(
                    {"type": "error", "message": str(exc), "kind": "models"}
                )
            except Exception as exc:
                logger.exception("Unexpected error while loading models.")
                self.queue.put(
                    {
                        "type": "error",
                        "message": f"Unexpected error: {exc}",
                        "kind": "models",
                    }
                )

        threading.Thread(target=worker, daemon=True).start()

    def _handle_models(self, models: list[dict[str, Any]]) -> None:
        """Store the fetched model list and populate the sidebar."""
        self.models = models
        self.sidebar.set_models(models)
        if not models:
            self._set_status("No models found. Check API key.")
        else:
            self._set_status("Ready")
            self._update_model_hint(self.sidebar.get_selected_model())

    def _update_model_hint(self, model_id: str | None) -> None:
        """Update the status-bar label showing the currently active model."""
        if not model_id:
            self.model_hint.configure(text="")
            return
        label = model_id
        for model in self.models:
            if model.get("id") == model_id:
                try:
                    label = format_model_label(model)
                except Exception:
                    label = model_id
                break
        self.model_hint.configure(text=label)

    # ------------------------------------------------------------------
    # Sending and streaming
    # ------------------------------------------------------------------

    def _on_send(self, event: Any = None) -> str | None:
        """Validate input, append messages, and kick off streaming. Always returns 'break'."""
        if self.is_streaming:
            return "break"

        text = self.input_box.get("1.0", "end-1c").strip()
        if not text:
            return "break"

        model = self.sidebar.get_selected_model()
        if model is None:
            self._set_status("Pick a model first.")
            Toast(self, "Pick a model first.", kind="error")
            return "break"

        if self.client is None:
            self._open_key_dialog()
            return "break"

        self.messages.append({"role": "user", "content": text})
        user_bubble = self.chat_view.add_message("user", text)
        user_bubble.finalize()

        self.input_box.delete("1.0", "end")
        self._on_input_key_release()

        self.current_bubble = self.chat_view.add_message("assistant", "", header=model)

        system_prompt = self.sidebar.get_system_prompt().strip()
        payload: list[dict[str, str]] = []
        if system_prompt:
            payload.append({"role": "system", "content": system_prompt})
        payload.extend(self.messages[-20:])

        temperature = self.sidebar.get_temperature()
        max_tokens = self.sidebar.get_max_tokens()

        self.cancel_event = threading.Event()
        self.is_streaming = True
        self._set_streaming_ui(True)

        self.worker = threading.Thread(
            target=self._stream_worker,
            args=(payload, model, temperature, max_tokens, self.cancel_event),
            daemon=True,
        )
        self.worker.start()

        return "break"

    def _stream_worker(
        self,
        payload: list[dict[str, str]],
        model: str,
        temperature: float,
        max_tokens: int,
        cancel_event: threading.Event,
    ) -> None:
        """Stream a chat completion on a background thread, posting results to the queue."""
        client = self.client
        try:
            if client is None:
                raise NanoGPTError("No API client configured.")
            for chunk in client.chat_stream(
                payload,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                cancel_event=cancel_event,
            ):
                self.queue.put({"type": "token", "content": chunk})
        except AuthError:
            self.queue.put(
                {"type": "error", "message": "Invalid API key.", "kind": "auth"}
            )
        except PlanError:
            self.queue.put(
                {
                    "type": "error",
                    "message": (
                        "This model is not included in your subscription. "
                        "Tick 'Plan-included only' to see the ones that are."
                    ),
                    "kind": "plan",
                }
            )
        except AccessError as exc:
            self.queue.put({"type": "error", "message": str(exc), "kind": "access"})
        except RateLimitError as exc:
            message = "Rate limited. Please wait."
            if exc.retry_after is not None:
                message += f" ({int(exc.retry_after)}s)"
            self.queue.put({"type": "error", "message": message, "kind": "rate_limit"})
        except NetworkError:
            self.queue.put(
                {
                    "type": "error",
                    "message": "Network error. Check your connection.",
                    "kind": "network",
                }
            )
        except StreamError:
            self.queue.put(
                {
                    "type": "error",
                    "message": "The response ended unexpectedly.",
                    "kind": "stream",
                }
            )
        except NanoGPTError as exc:
            self.queue.put({"type": "error", "message": str(exc), "kind": "api"})
        except Exception as exc:
            logger.exception("Unexpected error during streaming.")
            self.queue.put(
                {
                    "type": "error",
                    "message": f"Unexpected error: {exc}",
                    "kind": "unexpected",
                }
            )
        finally:
            self.queue.put({"type": "done"})

    # ------------------------------------------------------------------
    # Queue pump
    # ------------------------------------------------------------------

    def _process_queue(self) -> None:
        """Drain the result queue once per tick and update the UI accordingly."""
        tokens: list[str] = []
        any_tokens = False
        try:
            while True:
                try:
                    item = self.queue.get_nowait()
                except queue.Empty:
                    break

                item_type = item.get("type")

                if item_type == "token":
                    tokens.append(item.get("content", ""))
                    any_tokens = True
                    continue

                if tokens:
                    if self.current_bubble is not None:
                        self.current_bubble.append_text("".join(tokens))
                    tokens = []

                if item_type == "models":
                    self._handle_models(item.get("models", []))
                elif item_type == "error":
                    self._handle_error(item)
                elif item_type == "status":
                    self._set_status(item.get("message", ""))
                elif item_type == "done":
                    self._handle_done()
        except queue.Empty:
            pass
        finally:
            if tokens and self.current_bubble is not None:
                self.current_bubble.append_text("".join(tokens))
            if any_tokens:
                self.chat_view.scroll_to_bottom()
            try:
                if self.winfo_exists():
                    self.after(50, self._process_queue)
            except Exception:
                pass

    def _handle_error(self, item: dict[str, Any]) -> None:
        """Surface a background error via the status bar and a toast."""
        message = item.get("message", "An error occurred.")
        kind = item.get("kind")

        if kind == "plan":
            # The key is subscription-only, so every non-plan model in the
            # dropdown is unusable. Narrow the list to what actually works
            # instead of leaving the user to guess which of 648 will fail.
            self._restrict_to_plan_models()
            message = (
                "That model is not in your subscription. Switched to "
                "plan-included models only."
            )

        self._set_status(message)
        self._pending_error_status = True
        Toast(self, message, kind="error")
        if kind == "auth":
            self._open_key_dialog()

    def _restrict_to_plan_models(self) -> None:
        """Tick 'Plan-included only', persist it, and resync the model hint."""
        try:
            self.sidebar.set_plan_only(True)
            self.settings["free_only"] = True
            # _apply_filter() may have moved the selection to a different
            # model, and it does not fire the on_model_change callback.
            self._on_model_change(self.sidebar.get_selected_model() or "")
        except Exception:
            logger.exception("Failed to restrict the model list to plan-included models.")

    def _handle_done(self) -> None:
        """Finalize the streaming bubble and reset streaming state."""
        self.is_streaming = False
        if self.current_bubble is not None:
            self.current_bubble.finalize()
            text = self.current_bubble.get_text()
            if text:
                self.messages.append({"role": "assistant", "content": text})
            self.current_bubble = None
        self._set_streaming_ui(False)
        if self._pending_error_status:
            self._pending_error_status = False
        else:
            self._set_status("Ready")

    def _set_streaming_ui(self, streaming: bool) -> None:
        """Toggle the Send/Stop buttons and sidebar busy-state for streaming."""
        if streaming:
            self.stop_btn.grid(row=0, column=2)
            self.send_btn.configure(state="disabled")
            self._set_status("Generating…")
        else:
            self.stop_btn.grid_remove()
            self.send_btn.configure(state="normal")
        self.sidebar.set_busy(streaming)

    def _on_stop(self) -> None:
        """Signal cancellation and immediately restore the idle UI."""
        self.cancel_event.set()
        self._set_status("Stopped.")
        # Suppress the "Ready" that the worker's trailing "done" message would
        # otherwise write over "Stopped." ~50 ms from now.
        self._pending_error_status = True
        self._set_streaming_ui(False)
        self.is_streaming = False

    # ------------------------------------------------------------------
    # Other handlers
    # ------------------------------------------------------------------

    def _on_new_chat(self) -> None:
        """Clear the conversation, refusing while a response is streaming."""
        if self.is_streaming:
            Toast(self, "Stop the current response first.", kind="error")
            return
        self.messages.clear()
        self.chat_view.clear()
        self._set_status("Ready")

    def _on_model_change(self, model_id: str) -> None:
        """Reflect a sidebar model change in the status bar and settings."""
        self._update_model_hint(model_id)
        self.settings["last_model"] = model_id

    def _on_theme_toggle(self, theme: str) -> None:
        """Apply and persist an appearance-mode change."""
        ctk.set_appearance_mode(theme)
        self.settings["theme"] = theme

    def _on_change_key(self) -> None:
        """Open the API key dialog and refresh models if a new key was saved."""
        key = self._open_key_dialog()
        if key is not None:
            self._refresh_models()

    def _set_status(self, text: str) -> None:
        """Update the status-bar label, guarding against a destroyed window."""
        try:
            if self.winfo_exists():
                self.status_label.configure(text=text)
        except Exception:
            pass

    def _on_close(self) -> None:
        """Persist settings and tear down the client before closing the window."""
        try:
            self.cancel_event.set()
        except Exception:
            logger.exception("Failed to set cancel event on close.")

        try:
            self.settings.update(self.sidebar.get_state())
        except Exception:
            logger.exception("Failed to read sidebar state on close.")

        try:
            self.settings["window_geometry"] = self.geometry()
        except Exception:
            logger.exception("Failed to read window geometry on close.")

        try:
            self.settings["theme"] = ctk.get_appearance_mode().lower()
        except Exception:
            logger.exception("Failed to read theme on close.")

        try:
            save_settings(self.settings)
        except Exception:
            logger.exception("Failed to save settings on close.")

        try:
            if self.client is not None:
                self.client.close()
        except Exception:
            logger.exception("Failed to close API client on close.")

        try:
            self.destroy()
        except Exception:
            logger.exception("Failed to destroy window on close.")
