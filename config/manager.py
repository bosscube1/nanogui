"""Secure API-key storage and JSON settings I/O for NanoGPTWin.

This module owns two responsibilities for the NanoGPT desktop chat client:

    1. Secure storage and retrieval of the user's NanoGPT API key via the
       `keyring` package, which on Windows delegates to the Windows
       Credential Manager.
    2. Reading and writing the application's JSON settings file, stored
       under the platformdirs-provided application data directory.

Every public function in this module is designed to degrade gracefully:
failures are logged via the module logger and communicated back to the
caller through return values (`None`/`False`) rather than raised
exceptions, so UI code never needs to wrap calls in try/except blocks.

The API key value itself is never written to the log; only success or
failure of an operation is logged.
"""

import copy
import json
import os
from pathlib import Path
from typing import Any

import keyring
import keyring.errors

from utils.logger import get_app_dir, get_logger

logger = get_logger(__name__)

APP_NAME: str = "NanoGPTWin"
KEYRING_SERVICE: str = "NanoGPTWin"
KEYRING_USERNAME: str = "user"
SETTINGS_FILENAME: str = "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "last_model": "",
    "window_geometry": "1100x800+100+100",
    "system_prompt": "You are a helpful assistant.",
    "temperature": 0.7,
    "max_tokens": 1024,
    "free_only": False,
}


def get_api_key() -> str | None:
    """Retrieve the stored NanoGPT API key from the Windows Credential Manager.

    Returns:
        The stored API key, or None if no key is stored, the stored value
        is empty or whitespace-only, or retrieval failed for any reason.
    """
    try:
        value = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except keyring.errors.KeyringError:
        logger.error("Failed to retrieve API key from keyring.", exc_info=True)
        return None
    except Exception:
        logger.error("Unexpected error while retrieving API key.", exc_info=True)
        return None

    if value is None or not value.strip():
        return None
    return value


def set_api_key(api_key: str) -> bool:
    """Store the NanoGPT API key in the Windows Credential Manager.

    Args:
        api_key: The API key value to store.

    Returns:
        True if the key was stored successfully, False otherwise.
    """
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, api_key)
    except keyring.errors.KeyringError:
        logger.error("Failed to store API key in keyring.", exc_info=True)
        return False
    except Exception:
        logger.error("Unexpected error while storing API key.", exc_info=True)
        return False

    logger.info("API key stored successfully.")
    return True


def delete_api_key() -> bool:
    """Delete the stored NanoGPT API key from the Windows Credential Manager.

    Returns:
        True if the credential was deleted successfully, False if it was
        already missing or deletion failed for any reason.
    """
    try:
        keyring.delete_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except keyring.errors.PasswordDeleteError:
        logger.warning("No API key was found to delete.", exc_info=True)
        return False
    except keyring.errors.KeyringError:
        logger.error("Failed to delete API key from keyring.", exc_info=True)
        return False
    except Exception:
        logger.error("Unexpected error while deleting API key.", exc_info=True)
        return False

    logger.info("API key deleted successfully.")
    return True


def get_settings_path() -> Path:
    """Return the full path to the application's settings JSON file.

    Returns:
        The path formed by joining the application data directory with
        SETTINGS_FILENAME.
    """
    return get_app_dir() / SETTINGS_FILENAME


def load_settings() -> dict[str, Any]:
    """Load application settings, filling in defaults for any missing keys.

    Starts from a deep copy of DEFAULT_SETTINGS, then, if the settings file
    exists on disk, reads and parses it as UTF-8 JSON and merges its
    contents on top of the defaults. This guarantees newly introduced
    default keys are always present, while unknown or extra keys already
    persisted on disk are preserved.

    Returns:
        The merged settings dictionary. If the file is missing, unreadable,
        contains invalid JSON, or its top-level JSON value is not an
        object, a plain copy of DEFAULT_SETTINGS is returned instead.
    """
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    path = get_settings_path()

    if not path.exists():
        return settings

    try:
        with path.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
    except (OSError, json.JSONDecodeError):
        logger.warning(
            "Failed to read settings file at %s; falling back to defaults.",
            path,
            exc_info=True,
        )
        return copy.deepcopy(DEFAULT_SETTINGS)

    if not isinstance(loaded, dict):
        logger.warning(
            "Settings file at %s did not contain a JSON object; falling back to defaults.",
            path,
        )
        return copy.deepcopy(DEFAULT_SETTINGS)

    settings.update(loaded)
    return settings


def save_settings(settings: dict[str, Any]) -> bool:
    """Persist the given settings dictionary to disk as indented UTF-8 JSON.

    Writes to a `<path>.tmp` sibling file first, then atomically replaces
    the real settings file with `os.replace()`, so a crash or interruption
    mid-write cannot leave a corrupted settings file behind.

    Args:
        settings: The settings dictionary to persist.

    Returns:
        True if the settings were saved successfully, False otherwise.
    """
    path = get_settings_path()
    tmp_path = path.with_name(path.name + ".tmp")

    try:
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp_path, path)
    except (OSError, TypeError):
        logger.error("Failed to save settings to %s.", path, exc_info=True)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False

    logger.info("Settings saved successfully to %s.", path)
    return True
