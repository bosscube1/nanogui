"""Left control sidebar for the NanoGPT desktop chat client.

This module provides two things:

1. A handful of pure, unit-testable helper functions that turn a raw model
   dict (as returned by ``GET /api/v1/models?detailed=true``) into the label
   and status text shown in the UI, plus a filter used to narrow the model
   list by plan-inclusion and free-text search.
2. The :class:`Sidebar` widget itself, which renders the API key button,
   model picker, system-prompt box, sampling sliders, theme toggle, and
   "New Chat" button, and exposes a small public API for ``ui/app.py`` to
   read/write state and push a fresh model list in.

The sidebar performs no network calls, no threading, and no settings
persistence of its own -- all of that is owned by the caller and reached
only through the constructor callbacks.
"""

from typing import Any, Callable

import customtkinter as ctk

from utils.logger import get_logger

logger = get_logger(__name__)

_LABEL_SEP = " — "
_MAX_DISPLAY_LEN = 38
_MULTIPLIER_SUFFIX = " (2x)"
_NO_MODELS_PLACEHOLDER = "(no models)"
_NO_MATCHES_PLACEHOLDER = "(no matches)"

_DEFAULT_SYSTEM_PROMPT = "You are a helpful assistant."
_DEFAULT_TEMPERATURE = 0.7
_DEFAULT_MAX_TOKENS = 1024
_DEFAULT_FREE_ONLY = False
_DEFAULT_LAST_MODEL = ""
_DEFAULT_THEME = "dark"


def is_plan_included(model: dict[str, Any]) -> bool:
    """Return True if the model is included in the user's subscription plan."""
    subscription = model.get("subscription") or {}
    return subscription.get("included") is True


def plan_multiplier(model: dict[str, Any]) -> int:
    """Return the plan's input-token multiplier for the model, defaulting to 1."""
    subscription = model.get("subscription") or {}
    raw = subscription.get("inputTokenMultiplier", 1)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def format_model_label(model: dict[str, Any]) -> str:
    """Format a model dict into the label string shown in the picker dropdown.

    Plan-included models get a literal ``"* "`` prefix; others get two
    spaces so the display names line up in a monospace-ish combobox.
    """
    display = model.get("name") or model.get("id") or ""
    if len(display) > _MAX_DISPLAY_LEN:
        display = display[:_MAX_DISPLAY_LEN] + "…"

    model_id = model.get("id") or ""
    prefix = "* " if is_plan_included(model) else "  "
    label = f"{prefix}{display}{_LABEL_SEP}{model_id}"

    if plan_multiplier(model) > 1:
        label += _MULTIPLIER_SUFFIX

    return label


def model_id_from_label(label: str) -> str:
    """Recover the model id encoded in a label produced by format_model_label.

    Takes everything after the last " — " separator, strips a trailing
    " (2x)" suffix, and strips whitespace. Returns "" for an unparseable
    label (e.g. a placeholder like "(no models)" with no separator).
    """
    if not label or _LABEL_SEP not in label:
        return ""

    _, _, tail = label.rpartition(_LABEL_SEP)
    if tail.endswith(_MULTIPLIER_SUFFIX):
        tail = tail[: -len(_MULTIPLIER_SUFFIX)]

    return tail.strip()


def _coerce_price(value: Any) -> float | None:
    """Best-effort coercion of a pricing field to float, or None if not numeric."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def format_price_line(model: dict[str, Any]) -> str:
    """Format the one-line price/context summary shown under the model picker."""
    pricing = model.get("pricing") or {}
    prompt_price = _coerce_price(pricing.get("prompt"))
    completion_price = _coerce_price(pricing.get("completion"))
    prices_known = prompt_price is not None and completion_price is not None

    included = is_plan_included(model)
    multiplier = plan_multiplier(model)

    if included:
        line = "Included in your plan"
        if multiplier > 1:
            line += " (2x input tokens)"
        if prices_known:
            line += f" · ${prompt_price:.2f}/${completion_price:.2f} per M tok"
    elif prices_known:
        line = f"${prompt_price:.2f} in / ${completion_price:.2f} out per M tokens"
    else:
        line = "Pricing varies — see nano-gpt.com"

    context_length = model.get("context_length")
    if not isinstance(context_length, bool) and isinstance(context_length, (int, float)):
        if context_length > 0:
            line += f" · {int(context_length) // 1000}k context"

    return line


def filter_models(
    models: list[dict[str, Any]], plan_only: bool, query: str
) -> list[dict[str, Any]]:
    """Filter models by plan-inclusion and a case-insensitive text query.

    Applies the plan filter first (when `plan_only` is True), then matches
    `query` (stripped, case-insensitive) as a substring of the model's id,
    name, and category concatenated together. An empty query matches
    everything that survives the plan filter. Input order is preserved.
    """
    candidates = models
    if plan_only:
        candidates = [m for m in candidates if is_plan_included(m)]

    needle = (query or "").strip().lower()
    if not needle:
        return list(candidates)

    matches = []
    for model in candidates:
        haystack = " ".join(
            [
                str(model.get("id") or ""),
                str(model.get("name") or ""),
                str(model.get("category") or ""),
            ]
        ).lower()
        if needle in haystack:
            matches.append(model)

    return matches


class Sidebar(ctk.CTkFrame):
    """Left control panel: API key, model picker, prompt/sampling controls, theme.

    The sidebar renders its own widgets and keeps a local cache of the full
    model list plus the currently filtered view. It never reaches outside
    itself except through the constructor callbacks (opening the API key
    dialog, refreshing models, starting a new chat, reporting a model change,
    or reporting a theme toggle).
    """

    def __init__(
        self,
        master: Any,
        *,
        on_change_key: Callable[[], None],
        on_refresh_models: Callable[[], None],
        on_new_chat: Callable[[], None],
        on_model_change: Callable[[str], None],
        on_theme_toggle: Callable[[str], None],
        settings: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        """Build the sidebar widgets and seed their initial values from `settings`."""
        super().__init__(master, **kwargs)

        self._on_change_key = on_change_key
        self._on_refresh_models = on_refresh_models
        self._on_new_chat = on_new_chat
        self._on_model_change = on_model_change
        self._on_theme_toggle = on_theme_toggle

        settings = settings or {}
        self._models: list[dict[str, Any]] = []
        self._filtered: list[dict[str, Any]] = []
        self._filter_after_id: str | None = None
        self._last_model: str = str(settings.get("last_model") or _DEFAULT_LAST_MODEL)

        pad = {"padx": 12}

        self.title_label = ctk.CTkLabel(
            self, text="NanoGPT", font=ctk.CTkFont(size=18, weight="bold")
        )
        self.title_label.pack(pady=(12, 6), anchor="w", **pad)

        self.api_key_button = ctk.CTkButton(
            self, text="API Key…", command=self._on_change_key
        )
        self.api_key_button.pack(pady=(0, 10), fill="x", **pad)

        self.model_section_label = ctk.CTkLabel(self, text="Model", anchor="w")
        self.model_section_label.pack(pady=(0, 2), fill="x", **pad)

        self.search_entry = ctk.CTkEntry(self, placeholder_text="Search 648 models…")
        self.search_entry.pack(pady=(0, 4), fill="x", **pad)
        self.search_entry.bind("<KeyRelease>", self._on_search_key_release)

        self.plan_only_checkbox = ctk.CTkCheckBox(
            self, text="Plan-included only", command=self._apply_filter
        )
        if bool(settings.get("free_only", _DEFAULT_FREE_ONLY)):
            self.plan_only_checkbox.select()
        self.plan_only_checkbox.pack(pady=(0, 4), anchor="w", **pad)

        self.model_box = ctk.CTkComboBox(
            self,
            values=[_NO_MODELS_PLACEHOLDER],
            state="readonly",
            command=self._on_model_selected,
        )
        self.model_box.set(_NO_MODELS_PLACEHOLDER)
        self.model_box.pack(pady=(0, 4), fill="x", **pad)

        self.price_label = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=("gray40", "gray60"),
            wraplength=300,
            justify="left",
            anchor="w",
        )
        self.price_label.pack(pady=(0, 8), fill="x", **pad)

        self.refresh_button = ctk.CTkButton(
            self, text="Refresh Models", command=self._on_refresh_models
        )
        self.refresh_button.pack(pady=(0, 12), fill="x", **pad)

        self.system_prompt_label = ctk.CTkLabel(self, text="System Prompt", anchor="w")
        self.system_prompt_label.pack(pady=(0, 2), fill="x", **pad)

        self.system_box = ctk.CTkTextbox(self, height=72)
        self.system_box.pack(pady=(0, 10), fill="x", **pad)
        self.system_box.insert(
            "1.0", str(settings.get("system_prompt") or _DEFAULT_SYSTEM_PROMPT)
        )

        initial_temperature = self._coerce_temperature(settings.get("temperature"))
        self.temperature_label = ctk.CTkLabel(
            self, text=f"Temperature: {initial_temperature:.2f}", anchor="w"
        )
        self.temperature_label.pack(pady=(0, 2), fill="x", **pad)
        self.temperature_slider = ctk.CTkSlider(
            self,
            from_=0.0,
            to=2.0,
            number_of_steps=20,
            command=self._on_temperature_change,
        )
        self.temperature_slider.set(initial_temperature)
        self.temperature_slider.pack(pady=(0, 10), fill="x", **pad)

        initial_max_tokens = self._coerce_max_tokens(settings.get("max_tokens"))
        self.max_tokens_label = ctk.CTkLabel(
            self, text=f"Max tokens: {initial_max_tokens}", anchor="w"
        )
        self.max_tokens_label.pack(pady=(0, 2), fill="x", **pad)
        self.max_tokens_slider = ctk.CTkSlider(
            self,
            from_=256,
            to=4096,
            number_of_steps=15,
            command=self._on_max_tokens_change,
        )
        self.max_tokens_slider.set(initial_max_tokens)
        self.max_tokens_slider.pack(pady=(0, 10), fill="x", **pad)

        self.theme_segmented_button = ctk.CTkSegmentedButton(
            self, values=["Dark", "Light"], command=self._on_theme_segment_change
        )
        initial_theme = str(settings.get("theme") or _DEFAULT_THEME)
        self.theme_segmented_button.set(initial_theme.capitalize())
        self.theme_segmented_button.pack(pady=(0, 12), fill="x", **pad)

        self.new_chat_button = ctk.CTkButton(
            self, text="New Chat", command=self._on_new_chat
        )
        self.new_chat_button.pack(pady=(0, 12), fill="x", **pad)

        logger.info("Sidebar initialized")

    # -- internal coercion helpers -----------------------------------------

    @staticmethod
    def _coerce_temperature(value: Any) -> float:
        """Coerce a settings value to a valid temperature float, defaulting to 0.7."""
        try:
            temperature = float(value) if value is not None else _DEFAULT_TEMPERATURE
        except (TypeError, ValueError):
            return _DEFAULT_TEMPERATURE
        return min(max(temperature, 0.0), 2.0)

    @staticmethod
    def _coerce_max_tokens(value: Any) -> int:
        """Coerce a settings value to a valid max-tokens int, defaulting to 1024."""
        try:
            max_tokens = int(value) if value is not None else _DEFAULT_MAX_TOKENS
        except (TypeError, ValueError):
            return _DEFAULT_MAX_TOKENS
        return min(max(max_tokens, 256), 4096)

    # -- widget event handlers ----------------------------------------------

    def _on_search_key_release(self, _event: Any = None) -> None:
        """Debounce search-box keystrokes before re-applying the model filter."""
        if self._filter_after_id is not None:
            try:
                self.after_cancel(self._filter_after_id)
            except ValueError:
                pass
        self._filter_after_id = self.after(220, self._apply_filter)

    def _on_model_selected(self, _value: str = "") -> None:
        """Handle a user model selection: notify the caller with the resolved id."""
        self._update_price_label()
        model_id = self.get_selected_model()
        if model_id:
            self._last_model = model_id
            self._on_model_change(model_id)

    def _on_temperature_change(self, value: float) -> None:
        """Update the temperature label live as the slider moves."""
        self.temperature_label.configure(text=f"Temperature: {float(value):.2f}")

    def _on_max_tokens_change(self, value: float) -> None:
        """Update the max-tokens label live as the slider moves, coercing to int."""
        int_value = int(round(float(value)))
        self.max_tokens_label.configure(text=f"Max tokens: {int_value}")

    def _on_theme_segment_change(self, value: str) -> None:
        """Forward a user theme-toggle click as a lowercase string."""
        self._on_theme_toggle(str(value).lower())

    # -- filtering ------------------------------------------------------------

    def _set_box_value(self, value: str) -> None:
        """Write a value into the model combobox even when it is disabled.

        `CTkComboBox.set()` is silently a no-op while `state="disabled"`, and
        the sidebar is disabled for the duration of a streaming response.
        Filtering can still run in that window -- the user typing in the
        search box, or an automatic switch to plan-included models after the
        API rejects a model -- so the widget is briefly re-enabled around the
        write and put straight back.
        """
        state = str(self.model_box.cget("state"))
        if state == "disabled":
            self.model_box.configure(state="readonly")
            self.model_box.set(value)
            self.model_box.configure(state="disabled")
        else:
            self.model_box.set(value)

    def _apply_filter(self) -> None:
        """Rebuild the combobox values from the current search/plan filter.

        Preserves the current selection when it survives the new filter,
        otherwise selects the first entry. Never raises when the filtered
        list is empty -- shows a "(no matches)" placeholder instead.
        """
        self._filter_after_id = None

        query = self.search_entry.get()
        plan_only = bool(self.plan_only_checkbox.get())
        target_id = self.get_selected_model() or self._last_model

        self._filtered = filter_models(self._models, plan_only, query)

        if not self._filtered:
            self.model_box.configure(values=[_NO_MATCHES_PLACEHOLDER])
            self._set_box_value(_NO_MATCHES_PLACEHOLDER)
            self.price_label.configure(text="")
            return

        labels = [format_model_label(model) for model in self._filtered]
        self.model_box.configure(values=labels)

        selected_label = None
        if target_id:
            for label in labels:
                if model_id_from_label(label) == target_id:
                    selected_label = label
                    break

        self._set_box_value(selected_label if selected_label is not None else labels[0])
        self._update_price_label()

    def _update_price_label(self) -> None:
        """Refresh the price/context status label for the current selection."""
        model = self._current_model()
        self.price_label.configure(text=format_price_line(model) if model else "")

    def _current_selected_id(self) -> str | None:
        """Parse the model id out of whatever label is currently in the combobox."""
        current_label = self.model_box.get()
        model_id = model_id_from_label(current_label)
        return model_id or None

    def _current_model(self) -> dict[str, Any] | None:
        """Return the model dict for whatever is currently selected, or None."""
        model_id = self._current_selected_id()
        if not model_id:
            return None
        for model in self._filtered:
            if model.get("id") == model_id:
                return model
        for model in self._models:
            if model.get("id") == model_id:
                return model
        return None

    # -- public API -----------------------------------------------------------

    def set_models(self, models: list[dict[str, Any]]) -> None:
        """Store the full model list and rebuild the filtered dropdown.

        Restores `settings["last_model"]` as the selection if that id is
        still present after filtering. An empty list disables the combobox
        and shows a "(no models)" placeholder.
        """
        self._models = list(models or [])

        if not self._models:
            self._filtered = []
            self.model_box.configure(values=[_NO_MODELS_PLACEHOLDER], state="disabled")
            self.model_box.set(_NO_MODELS_PLACEHOLDER)
            self.price_label.configure(text="")
            return

        self.model_box.configure(state="readonly")
        self._apply_filter()

        if self._last_model:
            self.select_model(self._last_model)

        logger.info("Sidebar loaded %d models", len(self._models))

    def get_selected_model(self) -> str | None:
        """Return the currently selected model's id, or None if nothing valid is selected."""
        model_id = self._current_selected_id()
        if not model_id:
            return None
        if any(model.get("id") == model_id for model in self._models):
            return model_id
        return None

    def select_model(self, model_id: str) -> None:
        """Select `model_id` in the dropdown if it is present in the current filtered view."""
        if not model_id:
            return
        for model in self._filtered:
            if model.get("id") == model_id:
                self._set_box_value(format_model_label(model))
                self._last_model = model_id
                self._update_price_label()
                return

    def get_system_prompt(self) -> str:
        """Return the current contents of the system-prompt textbox."""
        return self.system_box.get("1.0", "end").strip()

    def get_temperature(self) -> float:
        """Return the current temperature slider value."""
        return round(float(self.temperature_slider.get()), 2)

    def get_max_tokens(self) -> int:
        """Return the current max-tokens slider value, coerced to int."""
        return int(round(float(self.max_tokens_slider.get())))

    def get_plan_only(self) -> bool:
        """Return whether the 'Plan-included only' checkbox is checked."""
        return bool(self.plan_only_checkbox.get())

    def set_plan_only(self, value: bool) -> None:
        """Set the 'Plan-included only' checkbox and re-apply filtering.

        Used when the API tells us the key is subscription-only, so the
        non-plan models in the dropdown can never succeed. Re-filtering may
        change the selected model (the current one is kept when it survives
        the filter, otherwise the first match is selected), so callers should
        refresh anything derived from the selection afterwards.
        """
        if value:
            self.plan_only_checkbox.select()
        else:
            self.plan_only_checkbox.deselect()
        self._apply_filter()

    def get_state(self) -> dict[str, Any]:
        """Return the sidebar's persistable state for saving to settings."""
        return {
            "system_prompt": self.get_system_prompt(),
            "temperature": self.get_temperature(),
            "max_tokens": self.get_max_tokens(),
            "free_only": self.get_plan_only(),
            "last_model": self.get_selected_model() or self._last_model or "",
        }

    def set_busy(self, busy: bool) -> None:
        """Disable/enable the model box, refresh button, and New Chat button.

        Intended to be called while a response is streaming, to prevent the
        user from switching models or starting new work mid-stream.
        """
        self.model_box.configure(state="disabled" if busy else "readonly")
        self.refresh_button.configure(state="disabled" if busy else "normal")
        self.new_chat_button.configure(state="disabled" if busy else "normal")

    def set_theme_value(self, theme: str) -> None:
        """Set the segmented button's value without firing the on_theme_toggle callback."""
        self.theme_segmented_button.set(str(theme or _DEFAULT_THEME).capitalize())
