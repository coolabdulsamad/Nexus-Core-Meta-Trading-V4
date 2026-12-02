import logging
import os
import sys
from pythonjsonlogger import jsonlogger


def setup_logger(name: str, log_file: str = "logs/app.log"):
    # 2026-12-02 multi-account: NEXUS_LOG_DIR rebases every log file into a
    # per-instance directory (e.g. logs/acc1/live.log) so parallel accounts
    # never interleave writes into one file.
    log_dir = os.getenv("NEXUS_LOG_DIR", "")
    if log_dir:
        log_file = os.path.join(log_dir, os.path.basename(log_file))
    os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:                    # idempotent: re-imports don't double-log
        return logger
    logger.setLevel(logging.INFO)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.INFO)

    formatter = jsonlogger.JsonFormatter(
        fmt='%(asctime)s %(name)s %(levelname)s %(message)s'
    )
    console.setFormatter(formatter)
    file_handler.setFormatter(formatter)

    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger
