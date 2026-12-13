"""服务端日志敏感信息脱敏过滤器：防止 RPC URL、数据库密码与 API 凭据写入日志。"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

_MIN_SECRET_LEN = 6
_REDACTED = '[REDACTED]'
_SHARED_FORMATTER = logging.Formatter()


def _add_url_secrets(raw_url: str, collected: set[str]) -> None:
    if len(raw_url) >= _MIN_SECRET_LEN:
        collected.add(raw_url)
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return
    if parsed.password and len(parsed.password) >= _MIN_SECRET_LEN:
        collected.add(parsed.password)
    # 针对 Alchemy/Infura 等带路径密钥的 RPC（如 /v2/<API_KEY> 或 ?key=<API_KEY>）提取末段令牌
    path = parsed.path.strip('/')
    if path and '/' in path:
        tail = path.rsplit('/', 1)[-1]
        if len(tail) >= 12:
            collected.add(tail)
    if parsed.query and len(parsed.query) >= _MIN_SECRET_LEN:
        collected.add(parsed.query)


def _secret_value(value) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value() if hasattr(value, 'get_secret_value') else str(value)
    return raw if isinstance(raw, str) and len(raw) >= _MIN_SECRET_LEN else None


def collect_secrets(settings) -> tuple[str, ...]:
    collected: set[str] = set()
    for field in ('auth_secret', 'agent_read_token', 'api_football_key', 'api_football_keys', 'balldontlie_key'):
        raw = _secret_value(getattr(settings, field, None))
        if raw:
            collected.add(raw)

    if hasattr(settings, 'get_api_football_keys'):
        for key in settings.get_api_football_keys():
            if len(key) >= _MIN_SECRET_LEN:
                collected.add(key)

    for url_field in ('database_url', 'polygon_rpc_url'):
        raw_url = _secret_value(getattr(settings, url_field, None))
        if raw_url:
            _add_url_secrets(raw_url, collected)

    wallet_creds = getattr(settings, 'wallet_credentials', None) or {}
    for creds in wallet_creds.values():
        for field in (
            'private_key',
            'clob_api_key',
            'clob_api_secret',
            'clob_api_passphrase',
            'builder_api_key',
            'builder_api_secret',
            'builder_api_passphrase',
            'relayer_api_key',
        ):
            raw = _secret_value(getattr(creds, field, None))
            if raw:
                collected.add(raw)

    return tuple(sorted(collected, key=len, reverse=True))


def redact_text(text: str, secrets: tuple[str, ...]) -> str:
    if not text or not secrets:
        return text
    result = text
    for secret in secrets:
        if secret in result:
            result = result.replace(secret, _REDACTED)
    return result


class SecretRedactionFilter(logging.Filter):
    """在日志记录写入任何 handler 前脱敏其中的敏感配置值与异常堆栈。"""

    def __init__(self, secrets: tuple[str, ...]):
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        if record.args:
            try:
                formatted = record.getMessage()
            except Exception:
                formatted = str(record.msg)
            record.msg = redact_text(formatted, self._secrets)
            record.args = None
        elif isinstance(record.msg, str):
            record.msg = redact_text(record.msg, self._secrets)

        if record.exc_info and not record.exc_text:
            record.exc_text = redact_text(_SHARED_FORMATTER.formatException(record.exc_info), self._secrets)
            record.exc_info = None
        elif isinstance(record.exc_text, str):
            record.exc_text = redact_text(record.exc_text, self._secrets)

        if isinstance(record.stack_info, str):
            record.stack_info = redact_text(record.stack_info, self._secrets)
        return True


def _replace_filter(target: logging.Logger | logging.Handler, redactor: SecretRedactionFilter) -> None:
    for existing in list(target.filters):
        if isinstance(existing, SecretRedactionFilter):
            target.removeFilter(existing)
    target.addFilter(redactor)


def install_log_redaction(settings) -> SecretRedactionFilter:
    redactor = SecretRedactionFilter(collect_secrets(settings))
    seen_handlers: set[int] = set()
    for logger_name in ('', 'polysports', 'polysports.worker', 'uvicorn', 'uvicorn.error'):
        target = logging.getLogger(logger_name)
        _replace_filter(target, redactor)
        for handler in target.handlers:
            if id(handler) not in seen_handlers:
                seen_handlers.add(id(handler))
                _replace_filter(handler, redactor)
    return redactor
