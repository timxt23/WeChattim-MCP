import logging
import os
from pathlib import Path

DEFAULT_LOG_DIR = "~/Library/Logs/wechat-mcp"


def setup_logging() -> logging.Logger:
    """
    Configure logging to the terminal and to a log file.

    The file goes to ~/Library/Logs/wechat-mcp (override with
    WECHAT_MCP_LOG_DIR) and is readable by the current user only. Logs
    never contain message text or drafts; they do contain chat names.
    Set WECHAT_MCP_DEBUG=1 for debug-level detail.
    """
    logger = logging.getLogger("wechat_mcp")
    if logger.handlers:
        return logger

    debug = os.getenv("WECHAT_MCP_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    # The MCP SDK installs a rich handler on the root logger; without this
    # every line would be printed twice on the console.
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

    # Console handler (stderr, so stdio MCP traffic on stdout stays clean)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # File handler: best effort, the tools work without it.
    try:
        log_dir = Path(os.getenv("WECHAT_MCP_LOG_DIR", DEFAULT_LOG_DIR)).expanduser().resolve()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "wechat_mcp.log"
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        os.chmod(log_file, 0o600)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        logger.debug("Logging initialized, log file at %s", log_file)
    except OSError as exc:
        logger.warning("File logging disabled: %s", exc)
    return logger


logger = setup_logging()
