"""לוגר עם הגנת-סוד: מסנן מפתחות פרטיים/טוקנים מכל הודעת לוג."""
from __future__ import annotations

import logging
import re

# תבניות שנחשוד בהן כסוד — מפתח פרטי הקסדצימלי ארוך, או ערכי env רגישים
_HEX_SECRET = re.compile(r"0x[a-fA-F0-9]{32,}")
_SENSITIVE_KEYS = ("PRIVATE_KEY", "SECRET", "PASSPHRASE", "API_KEY", "API_SECRET")


class SecretRedactingFilter(logging.Filter):
    """מחליף מפתחות פרטיים ומחרוזות סוד ב-<redacted> לפני שהם מגיעים ללוג."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        redacted = _HEX_SECRET.sub("0x<redacted>", msg)
        for key in _SENSITIVE_KEYS:
            redacted = re.sub(
                rf"({key}\s*[=:]\s*)\S+", r"\1<redacted>", redacted, flags=re.IGNORECASE
            )
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def get_logger(name: str = "polymarket-bot", level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:  # כבר מאותחל
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    handler.addFilter(SecretRedactingFilter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger
