"""Single application entry point; GUI by default, optional legacy CLI."""
from __future__ import annotations

import sys


def main() -> int:
    if sys.platform == "win32":
        sys.coinit_flags = 2  # STA before Qt/pywinauto imports

    from src.core.app_logging import configure_app_logging, log_exception_at_source

    logger = configure_app_logging()
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "--cli":
            del sys.argv[1]
            from src.core.cli import main as run_cli
            return run_cli()
        from ui.screens.main_window import main as run_ui
        return run_ui()
    except Exception as exc:
        log_exception_at_source(logger, "프로그램 실행 실패", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
