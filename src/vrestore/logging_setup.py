"""Console + file logging. The file gets everything, including full FFmpeg output."""

from __future__ import annotations

import logging
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler


def setup_logging(
    console: Console, log_file: Path | None = None, verbose: bool = False, plain: bool = False
) -> logging.Logger:
    """plain: one unwrapped "LEVEL message" line per record (for the GUI), instead of Rich."""
    logger = logging.getLogger("vrestore")
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = False

    console_handler: logging.Handler
    if plain:
        console_handler = logging.StreamHandler(console.file)
        console_handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    else:
        console_handler = RichHandler(
            console=console, show_time=False, show_path=False, markup=False, rich_tracebacks=False
        )
    console_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    # FFmpeg's own output only goes to the console with --verbose.
    console_handler.addFilter(lambda record: verbose or not record.name.startswith("vrestore.ffmpeg"))
    logger.addHandler(console_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, mode="w", encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
        file_handler.setLevel(logging.DEBUG)
        logger.addHandler(file_handler)
    return logger
