"""Structured, file-backed application logging for map_validator.

All records share: LEVEL | local timestamp | source file:line | message.
Warnings are recorded, not ignored. No live data is sent to a server.
"""
from __future__ import annotations

import logging
import os
import sys
import traceback
import warnings
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = ROOT / "logs"
TRACE = 5
logging.addLevelName(TRACE, "TRACE")
LOG_LEVELS = {"TRACE": TRACE, "DEBUG": logging.DEBUG, "INFO": logging.INFO,
              "WARNING": logging.WARNING, "ERROR": logging.ERROR,
              "CRITICAL": logging.CRITICAL}


def _open_session_log() -> tuple[Path, logging.FileHandler]:
    """Create an exclusive local log for this process, preserving old logs."""
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    stem = f"map_validator_{stamp}"
    index = 1
    while True:
        suffix = "" if index == 1 else f"_{index:02d}"
        path = LOG_DIR / f"{stem}{suffix}.log"
        try:
            handler = logging.FileHandler(path, mode="x", encoding="utf-8")
        except FileExistsError:
            index += 1
            continue
        return path, handler


class AppLogFormatter(logging.Formatter):
    """Keep both GUI and disk records compact, structured, and one-line."""

    def format(self, record: logging.LogRecord) -> str:
        local_time = datetime.fromtimestamp(record.created).astimezone()
        timestamp = local_time.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        source = Path(record.pathname)
        try:
            source_name = source.relative_to(ROOT).as_posix()
        except ValueError:
            # Preserve useful third-party package paths when available.
            parts = source.parts
            if "site-packages" in parts:
                source_name = "/".join(parts[parts.index("site-packages") + 1:])
            else:
                source_name = source.name
        message = record.getMessage().replace("\r", " ").replace("\n", " ↵ ")
        if record.exc_info:
            details = self.formatException(record.exc_info)
            message += " | traceback: " + details.replace("\r", "").replace("\n", " ↵ ")
        return f"{record.levelname} | {timestamp} | {source_name}:{record.lineno} | {message}"


def log_exception_at_source(logger: logging.Logger, context: str, exc: BaseException) -> None:
    """Use the traceback's actual failing file and line, not the UI catch block."""
    if not logger.isEnabledFor(logging.ERROR):
        return
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        frame = frames[-1]
        pathname, lineno, func = frame.filename, frame.lineno, frame.name
    else:
        pathname, lineno, func = __file__, 0, "unknown"
    record = logger.makeRecord(
        logger.name,
        logging.ERROR,
        pathname,
        lineno,
        f"{context}: {exc}",
        (),
        (type(exc), exc, exc.__traceback__),
        func=func,
    )
    logger.handle(record)


def configure_app_logging() -> logging.Logger:
    """Configure one local session log and standard warnings once per process."""
    logger = logging.getLogger("map_validator")
    if getattr(logger, "_map_validator_configured", False):
        return logger

    # Source development keeps full trace evidence. Frozen distributions are
    # quiet by default; non-frozen release launchers must explicitly use INFO.
    default_level = "INFO" if getattr(sys, "frozen", False) else "TRACE"
    requested = os.environ.get("MAP_VALIDATOR_LOG_LEVEL", default_level).strip().upper()
    level = requested if requested in LOG_LEVELS else "INFO"
    threshold = LOG_LEVELS[level]
    logger.setLevel(threshold)
    logger.propagate = False
    formatter = AppLogFormatter()
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    log_file, file_handler = _open_session_log()
    file_handler.setLevel(threshold)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stderr)
    # Very large per-candidate TRACE records belong in the session file only.
    console_handler.setLevel(max(threshold, logging.DEBUG))
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    original_showwarning = warnings.showwarning

    def show_warning(message, category, filename, lineno, file=None, line=None):
        if file is not None:
            # Respect callers that explicitly redirect their warning output.
            return original_showwarning(message, category, filename, lineno, file, line)
        if not logger.isEnabledFor(logging.WARNING):
            return
        record = logger.makeRecord(
            "map_validator.warnings",
            logging.WARNING,
            filename,
            lineno,
            f"{category.__name__}: {message}",
            (),
            None,
        )
        logger.handle(record)

    warnings.showwarning = show_warning
    logger._map_validator_configured = True
    if requested not in LOG_LEVELS:
        logger.warning("지원하지 않는 로그 레벨 %r · INFO 적용", requested)
    logger.info("앱 로그 초기화 완료 (파일: %s, 레벨: %s)", log_file.name, level)
    return logger
