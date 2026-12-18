"""日志配置。"""

from __future__ import annotations

import logging
import re

PHONE_PATTERN = re.compile(r"1\d{10}")
ID_CARD_PATTERN = re.compile(r"\b\d{17}[\dXx]\b")
MONEY_PATTERN = re.compile(r"(?<!\d)(\d{4,6})(?!\d)")
TOKEN_QUERY_PATTERN = re.compile(r"(access_token=)[^&\s]+", re.IGNORECASE)
BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.]+", re.IGNORECASE)
API_KEY_PATTERN = re.compile(r"\b(sk-[A-Za-z0-9\-_]{8,})\b")


def redact_sensitive_text(message: str) -> str:
    """对日志与外部 Trace 元数据中的手机号、身份证、金额、JWT 与 API Key 做统一脱敏。"""
    redacted = TOKEN_QUERY_PATTERN.sub(r"\1***REDACTED***", message)
    redacted = BEARER_PATTERN.sub(r"\1***REDACTED***", redacted)
    redacted = API_KEY_PATTERN.sub("sk-***REDACTED***", redacted)
    redacted = PHONE_PATTERN.sub(lambda match: f"{match.group(0)[:3]}****{match.group(0)[-4:]}", redacted)
    redacted = ID_CARD_PATTERN.sub(
        lambda match: f"{match.group(0)[:3]}***********{match.group(0)[-4:]}",
        redacted,
    )
    redacted = MONEY_PATTERN.sub(lambda match: f"{match.group(0)[:2]}***", redacted)
    return redacted


class RedactingFilter(logging.Filter):
    """对日志消息做简单脱敏。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_sensitive_text(str(record.getMessage()))
        record.args = ()
        return True


def configure_logging() -> None:
    """配置全局日志格式。"""
    root_logger = logging.getLogger()
    if root_logger.handlers:
        return

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    root_logger.addFilter(RedactingFilter())
