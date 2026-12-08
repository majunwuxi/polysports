"""日志脱敏过滤器单元测试：验证 RPC URL、数据库凭据与密钥不会明文写入日志。"""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

from pydantic import SecretStr

from backend.log_redaction import SecretRedactionFilter, install_log_redaction


def _mock_settings():
    return SimpleNamespace(
        database_url=SecretStr('postgresql+psycopg://poly:MockDbPass9876@127.0.0.1:5432/polysports'),
        auth_secret=SecretStr('mock-auth-secret-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'),
        agent_read_token=SecretStr('mock-agent-token-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'),
        api_football_key=SecretStr('mock-football-key-abcdef123456'),
        balldontlie_key=SecretStr('mock-bdl-key-xyz987654'),
        polygon_rpc_url=SecretStr('https://polygon-mainnet.g.alchemy.com/v2/SUPERSECRETRPCKEY999'),
        wallet_credentials={
            'primary': SimpleNamespace(
                private_key=SecretStr('0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef'),
                clob_api_key=SecretStr('mock-clob-key-111111'),
                clob_api_secret=SecretStr('mock-clob-secret-222222'),
                clob_api_passphrase=SecretStr('mock-clob-pass-333333'),
                builder_api_key=None,
                builder_api_secret=None,
                builder_api_passphrase=None,
                relayer_api_key=SecretStr('mock-relayer-key-444444'),
            )
        },
    )


def test_redacts_secrets_in_formatted_messages_and_exception_tracebacks():
    settings = _mock_settings()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter('%(levelname)s %(message)s'))

    test_logger = logging.getLogger('polysports.test_redaction')
    test_logger.handlers = [handler]
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)

    redactor = SecretRedactionFilter(
        install_log_redaction(settings)._secrets  # noqa: SLF001
    )
    handler.addFilter(redactor)

    test_logger.warning(
        'connect failed rpc=%s key=%s token=%s priv=%s',
        settings.polygon_rpc_url.get_secret_value(),
        settings.api_football_key.get_secret_value(),
        settings.agent_read_token.get_secret_value(),
        settings.wallet_credentials['primary'].private_key.get_secret_value(),
    )

    try:
        raise RuntimeError(
            'HTTPConnectionPool failed for https://polygon-mainnet.g.alchemy.com/v2/SUPERSECRETRPCKEY999 '
            'and db password MockDbPass9876'
        )
    except RuntimeError:
        test_logger.exception('request_failed clob=%s', settings.wallet_credentials['primary'].clob_api_key.get_secret_value())

    output = stream.getvalue()
    assert '[REDACTED]' in output
    for forbidden in (
        'SUPERSECRETRPCKEY999',
        'polygon-mainnet.g.alchemy.com/v2/SUPERSECRETRPCKEY999',
        'MockDbPass9876',
        'mock-football-key-abcdef123456',
        'mock-agent-token-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
        '0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef',
        'mock-clob-key-111111',
    ):
        assert forbidden not in output

    # 普通不含密钥的日志保持原样
    test_logger.info('normal status game_id=%s count=%s', 'g-1', 3)
    assert 'INFO normal status game_id=g-1 count=3' in stream.getvalue()


def test_install_log_redaction_is_idempotent():
    settings = _mock_settings()
    install_log_redaction(settings)
    install_log_redaction(settings)

    root_filters = [f for f in logging.getLogger().filters if isinstance(f, SecretRedactionFilter)]
    app_filters = [f for f in logging.getLogger('polysports').filters if isinstance(f, SecretRedactionFilter)]
    assert len(root_filters) == 1
    assert len(app_filters) == 1
