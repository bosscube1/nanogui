"""NanoGPTWin Entry Point.

This module serves as the primary entry point for the NanoGPTWin application.
It enables high-DPI awareness on Windows to prevent blurry text/UI elements,
and then initializes and runs the main application GUI.
"""

import ctypes
import sys
import tkinter.messagebox as messagebox


def enable_dpi_awareness() -> None:
    """Enable Windows DPI awareness to ensure sharp UI rendering.

    Attempts to set Process DPI Awareness to System DPI Aware (value 1)
    via shcore.dll. Falls back to System DPI Aware via user32.dll if shcore is
    not available. If both fail (e.g., on non-Windows platforms or older OS
    versions), this function silently completes without raising errors.
    """
    try:
        # shcore.SetProcessDpiAwareness (Windows 8.1+); 1 = PROCESS_SYSTEM_DPI_AWARE
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        try:
            # Fallback to user32.SetProcessDPIAware (Windows Vista+)
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            # Silently ignore if unsupported (macOS, Linux, or older Windows)
            pass


def main() -> int:
    """Initialize DPI settings, load application modules, and run the main loop.

    Returns:
        int: Exit code (0 for normal exit, 1 for fatal error).
    """
    enable_dpi_awareness()

    # Import application components after DPI setup to avoid premature Tk init.
    from ui.app import MainApp
    from utils.logger import get_logger

    logger = get_logger(__name__)
    logger.info("Starting NanoGPTWin")

    try:
        app = MainApp()
        app.mainloop()
        logger.info("NanoGPTWin exited normally")
        return 0
    except Exception as exc:  # noqa: BLE001 - top-level guard for a windowed exe
        logger.exception("Fatal error during startup")
        try:
            messagebox.showerror(
                "NanoGPTWin - Fatal Error",
                f"The application failed to start:\n\n{exc}",
            )
        except Exception:  # noqa: BLE001 - Tk itself may be unusable
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
