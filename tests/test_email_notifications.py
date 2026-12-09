"""下单邮件通知功能单元测试（不依赖真实 SMTP 服务器或外部数据库）。"""

from __future__ import annotations

import smtplib
import uuid
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from backend import combo_api, email_api, trading_api
from backend.email_notifications import (
    ORDER_EMAIL_SUBJECT,
    TEST_EMAIL_SUBJECT,
    EmailConfigError,
    EmailRuntimeConfig,
    decrypt_smtp_password,
    encrypt_smtp_password,
    parse_recipients,
    public_email_settings,
    render_combo_order_email,
    render_single_order_email,
    send_email,
    validate_email_config,
)
from backend.models import AuditEvent, EmailNotificationSettings


def _make_request(settings=None, engine=None):
    if settings is None:
        settings = SimpleNamespace(
            auth_secret=SecretStr('test-auth-secret-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'),
            combo_execution_enabled=True,
        )
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(engine=engine or object(), settings=settings)),
        state=SimpleNamespace(request_id='req-email-test', admin_session={'admin_id': uuid.uuid4()}),
    )


def test_smtp_password_encryption_roundtrip_and_tamper_detection():
    secret = 'super-secret-key-for-polysports-testing-123456'
    token = encrypt_smtp_password(secret, 'my-smtp-app-pass!@#')
    assert token.startswith('v1:')
    assert 'my-smtp-app-pass' not in token
    assert decrypt_smtp_password(secret, token) == 'my-smtp-app-pass!@#'

    with pytest.raises(ValueError):
        decrypt_smtp_password('wrong-secret-key-for-polysports-testing-999', token)

    tampered = token[:-2] + ('AA' if not token.endswith('AA') else 'BB')
    with pytest.raises(ValueError):
        decrypt_smtp_password(secret, tampered)


def test_email_config_validation():
    assert parse_recipients('a@example.com; b@example.com,') == ['a@example.com', 'b@example.com']
    with pytest.raises(EmailConfigError):
        parse_recipients('invalid-email')
    with pytest.raises(EmailConfigError):
        parse_recipients('a@example.com\r\nBcc:evil@example.com')
    with pytest.raises(EmailConfigError):
        validate_email_config(
            enabled=True,
            recipient_email='',
            smtp_host='smtp.example.com',
            smtp_port=465,
            smtp_security='ssl',
            smtp_username='user@example.com',
            smtp_password='pw',
            from_email=None,
            from_name='PolySports',
        )
    with pytest.raises(EmailConfigError):
        validate_email_config(
            enabled=True,
            recipient_email='dest@example.com',
            smtp_host='smtp.example.com',
            smtp_port=465,
            smtp_security='ssl',
            smtp_username='plain-user-without-at',
            smtp_password='pw',
            from_email=None,
            from_name='PolySports',
        )


def test_render_single_and_combo_trade_card_emails():
    single_order = {
        'id': 'order-123',
        'side': 'BUY',
        'state': 'filled',
        'game_id': 'game-1',
        'home': '阿森纳',
        'away': '切尔西',
        'market_question': 'Arsenal vs Chelsea: Arsenal win? <script>',
        'outcome_label': 'Yes',
        'limit_price': '0.55',
        'size': '20',
        'matched_size': '20',
        'created_at': '2026-12-08T12:00:00+00:00',
        'starts_at': '2026-12-08T14:00:00+00:00',
        'first_poll_at': None,
        'external_order_id': '0xabc123',
    }
    text_body, html_body = render_single_order_email(single_order)
    assert ORDER_EMAIL_SUBJECT in text_body
    assert '买入 · 全部成交' in text_body
    assert '阿森纳 对 切尔西' in text_body
    assert 'Arsenal win?' in text_body
    assert 'Arsenal vs Chelsea:' not in text_body
    assert '2026-12-08 20:00:00 UTC+8' in text_body
    assert '预计金额 11 pUSD' in text_body
    assert '<script>' not in html_body
    assert '&lt;script&gt;' in html_body

    combo_order = {
        'id': 'combo-456',
        'direction': 'BUY',
        'quantity': '15',
        'state': 'confirmed',
        'external_rfq_id': 'rfq-789',
        'created_at': '2026-12-08T12:30:00+00:00',
        'fill_confirmed_at': '2026-12-08T12:31:00+00:00',
        'leg_count': 2,
        'buy_summary': {'cost': '14.5', 'size': '40', 'price': '0.3625', 'estimated': False},
        'legs': [
            {
                'home': '湖人',
                'away': '凯尔特人',
                'market_question': 'Lakers vs Celtics: Lakers win',
                'outcome_label': 'Yes',
                'reference_price': '0.6',
                'starts_at': '2026-12-09T01:00:00+00:00',
            },
            {
                'home': '皇马',
                'away': '巴萨',
                'market_question': 'Over 2.5 Goals',
                'outcome_label': 'Over',
                'reference_price': '0.6',
                'starts_at': '2026-12-09T03:00:00+00:00',
            },
        ],
    }
    c_text, c_html = render_combo_order_email(combo_order)
    assert '组合买入 · 已确认' in c_text
    assert '投入 14.5 pUSD · 份额 40 份 · 每份价格 0.3625' in c_text
    assert '1. 湖人 对 凯尔特人 · Lakers win · Yes' in c_text
    assert '2. 皇马 对 巴萨 · Over 2.5 Goals · Over' in c_text
    assert '组合买入 · 已确认' in c_html


def test_send_email_ssl_and_starttls(monkeypatch):
    events: list[tuple] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            events.append(('init', host, port, timeout, context is not None))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self, context=None):
            events.append(('starttls', context is not None))

        def login(self, user, password):
            events.append(('login', user, password))

        def send_message(self, msg):
            events.append(('send', msg['Subject'], msg['To'], msg['From']))

    monkeypatch.setattr(smtplib, 'SMTP_SSL', FakeSMTP)
    monkeypatch.setattr(smtplib, 'SMTP', FakeSMTP)

    cfg_ssl = EmailRuntimeConfig(
        enabled=True,
        recipients=['a@example.com', 'b@example.com'],
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='sender@qq.com',
        smtp_password='secret-password',
        from_email='sender@qq.com',
        from_name='PolySports',
    )
    send_email(cfg_ssl, subject=ORDER_EMAIL_SUBJECT, text_body='hello', html_body='<p>hello</p>')
    assert events[0] == ('init', 'smtp.qq.com', 465, 15, True)
    assert ('login', 'sender@qq.com', 'secret-password') in events
    assert ('send', ORDER_EMAIL_SUBJECT, 'a@example.com, b@example.com', 'PolySports <sender@qq.com>') in events

    events.clear()
    cfg_tls = EmailRuntimeConfig(
        enabled=True,
        recipients=['a@example.com'],
        smtp_host='smtp.office365.com',
        smtp_port=587,
        smtp_security='starttls',
        smtp_username='sender@outlook.com',
        smtp_password='tls-password',
        from_email='sender@outlook.com',
        from_name='PolySports',
    )
    send_email(cfg_tls, subject=TEST_EMAIL_SUBJECT, text_body='test', html_body='<p>test</p>')
    assert ('starttls', True) in events
    assert ('login', 'sender@outlook.com', 'tls-password') in events


def test_email_api_get_put_preserves_password_and_test_endpoint(monkeypatch):
    store: dict[int, EmailNotificationSettings] = {}
    audit_events: list[AuditEvent] = []

    class FakeSession:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return self

        def get(self, model, key):
            if model is EmailNotificationSettings:
                return store.get(key)
            return None

        def execute(self, stmt, params=None):
            if params is not None and 'smtp_password_enc' in params:
                row = EmailNotificationSettings(id=1, **params)
                store[1] = row
            return None

        def add(self, obj):
            if isinstance(obj, AuditEvent):
                audit_events.append(obj)

        def expire_all(self):
            pass

    monkeypatch.setattr(email_api, 'Session', FakeSession)
    req = _make_request()

    # Initial GET returns safe defaults
    initial = email_api.get_email_notification_settings(req)['data']
    assert initial['enabled'] is False
    assert initial['smtp_password_configured'] is False
    assert initial['subject'] == ORDER_EMAIL_SUBJECT

    # Invalid save returns 422
    bad_body = email_api.EmailNotificationSettingsBody(
        enabled=True,
        recipient_email='not-an-email',
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='bot@qq.com',
        smtp_password='secret',
    )
    bad_resp = email_api.save_email_notification_settings(req, bad_body)
    assert isinstance(bad_resp, JSONResponse)
    assert bad_resp.status_code == 422

    # Valid save encrypts password and keeps it out of response & audit details
    good_body = email_api.EmailNotificationSettingsBody(
        enabled=True,
        recipient_email='user@example.com',
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='bot@qq.com',
        smtp_password='app-auth-password',
        from_name='PolySports Bot',
    )
    saved = email_api.save_email_notification_settings(req, good_body)['data']
    assert saved['enabled'] is True
    assert saved['smtp_password_configured'] is True
    assert 'smtp_password' not in saved
    assert 'app-auth-password' not in str(saved)
    assert 'app-auth-password' not in str(audit_events[-1].details)
    first_enc = store[1].smtp_password_enc
    assert first_enc is not None

    # Updating without re-typing password preserves existing encrypted password
    update_body = email_api.EmailNotificationSettingsBody(
        enabled=True,
        recipient_email='user2@example.com',
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='bot@qq.com',
        smtp_password=None,
    )
    email_api.save_email_notification_settings(req, update_body)
    assert store[1].smtp_password_enc == first_enc

    # Test email endpoint uses saved encrypted password when body omits password
    sent_calls: list[tuple] = []

    def fake_send(config, *, subject, text_body, html_body):
        sent_calls.append((config, subject, text_body, html_body))

    monkeypatch.setattr(email_api, 'send_email', fake_send)
    test_resp = email_api.test_email_notification_settings(req, None)
    assert test_resp['data'] == {'sent': True, 'recipient_email': 'user2@example.com'}
    assert sent_calls[0][0].smtp_password == 'app-auth-password'
    assert sent_calls[0][1] == TEST_EMAIL_SUBJECT

    # Clear password removes stored encrypted password
    clear_body = email_api.EmailNotificationSettingsBody(
        enabled=False,
        recipient_email='user2@example.com',
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='bot@qq.com',
        clear_smtp_password=True,
    )
    cleared = email_api.save_email_notification_settings(req, clear_body)['data']
    assert cleared['smtp_password_configured'] is False
    assert store[1].smtp_password_enc is None

    # Public serialization helper works with None
    assert public_email_settings(None)['subject'] == ORDER_EMAIL_SUBJECT


def test_order_endpoints_trigger_async_email_only_on_created_success(monkeypatch):
    from backend import email_notifications, market_api

    dispatched: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        email_notifications,
        'notify_single_order_async',
        lambda engine, settings, data: dispatched.append(('single', data)) or True,
    )
    monkeypatch.setattr(
        email_notifications,
        'notify_combo_order_async',
        lambda engine, settings, data: dispatched.append(('combo', data)) or True,
    )
    monkeypatch.setattr(market_api, 'invalidate_wallet_summary_cache', lambda: None)

    intent_id = uuid.uuid4()
    combo_id = uuid.uuid4()
    quote_id = uuid.uuid4()
    current_intent_state = {'state': 'pending'}
    current_combo_state = {'state': 'confirmed'}

    class FakeScalarResult:
        def __init__(self, state):
            self.state = state
            self.error_code = None
            self.started_at = SimpleNamespace(isoformat=lambda: '2026-12-08T12:00:00+00:00')
            self.finished_at = None

    class FakeSession:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, model, ident):
            if model is trading_api.TradeIntent:
                return SimpleNamespace(id=ident, state=current_intent_state['state'])
            if model is combo_api.ComboRFQ:
                return SimpleNamespace(id=ident, state=current_combo_state['state'])
            return None

        def scalar(self, stmt):
            return FakeScalarResult(current_intent_state['state'])

    monkeypatch.setattr(trading_api, 'Session', FakeSession)
    monkeypatch.setattr(trading_api, 'as_data', lambda intent, db: {'id': str(intent.id), 'state': intent.state})
    monkeypatch.setattr(combo_api, 'Session', FakeSession)
    monkeypatch.setattr(combo_api, 'combo_data_one', lambda db, row: {'id': str(row.id), 'state': row.state})

    req = _make_request()
    single_body = trading_api.SubmitBody(
        wallet_id=uuid.uuid4(),
        market_link_id=uuid.uuid4(),
        outcome_id=uuid.uuid4(),
        side='BUY',
        limit_price='0.5',
        size='10',
    )
    key = str(uuid.uuid4())

    # Single order created & pending -> dispatches email
    monkeypatch.setattr(trading_api, 'execute', lambda *args: (intent_id, True))
    resp1 = trading_api.submit(req, single_body, idempotency_key=key)
    assert resp1.status_code == 201
    assert len(dispatched) == 1 and dispatched[0][0] == 'single'

    # Idempotent replay (created=False) -> does NOT resend
    monkeypatch.setattr(trading_api, 'execute', lambda *args: (intent_id, False))
    resp2 = trading_api.submit(req, single_body, idempotency_key=key)
    assert resp2.status_code == 200
    assert len(dispatched) == 1

    # Rejected single order -> does NOT send
    current_intent_state['state'] = 'rejected'
    monkeypatch.setattr(trading_api, 'execute', lambda *args: (intent_id, True))
    trading_api.submit(req, single_body, idempotency_key=key)
    assert len(dispatched) == 1

    # Combo auto_accept -> dispatches combo email
    combo_body = combo_api.ComboBody(
        wallet_id=uuid.uuid4(),
        direction='BUY',
        quantity='10',
        legs=[
            combo_api.ComboLegBody(market_link_id=uuid.uuid4(), outcome_id=uuid.uuid4()),
            combo_api.ComboLegBody(market_link_id=uuid.uuid4(), outcome_id=uuid.uuid4()),
        ],
        auto_accept=True,
    )
    monkeypatch.setattr(combo_api, 'request_quote', lambda *args: (combo_id, True))
    monkeypatch.setattr(combo_api, 'auto_accept_current_quote', lambda *args: None)
    resp_combo = combo_api.create_combo(req, combo_body, idempotency_key=key)
    assert resp_combo.status_code == 201
    assert len(dispatched) == 2 and dispatched[1][0] == 'combo'

    # Two-step accept_combo transitioning from quoted -> executing dispatches email
    seq = iter(['quoted', 'executing'])
    monkeypatch.setattr(
        FakeSession,
        'get',
        lambda self, model, ident: SimpleNamespace(id=ident, state=next(seq))
        if model is combo_api.ComboRFQ
        else None,
    )
    monkeypatch.setattr(combo_api, 'accept_quote', lambda *args: None)
    resp_accept = combo_api.accept_combo(req, combo_id, combo_api.AcceptBody(quote_id=quote_id))
    assert resp_accept.status_code == 202
    assert len(dispatched) == 3 and dispatched[2][0] == 'combo'


def test_manual_order_send_email_endpoints_and_audit_tracking(monkeypatch):
    from backend import email_notifications, trading
    from backend.models import ComboRFQ, TradeIntent

    req = _make_request()
    secret = req.app.state.settings.auth_secret.get_secret_value()
    intent_id = uuid.uuid4()
    combo_id = uuid.uuid4()

    settings_row = EmailNotificationSettings(
        id=1,
        enabled=False,
        recipient_email='dest@example.com',
        smtp_host='smtp.qq.com',
        smtp_port=465,
        smtp_security='ssl',
        smtp_username='bot@qq.com',
        smtp_password_enc=encrypt_smtp_password(secret, 'pw123'),
        from_email='bot@qq.com',
        from_name='PolySports',
    )
    store: dict[tuple, object] = {
        (TradeIntent, intent_id): SimpleNamespace(id=intent_id),
        (ComboRFQ, combo_id): SimpleNamespace(id=combo_id),
        (EmailNotificationSettings, 1): settings_row,
    }
    recorded_audits: list[AuditEvent] = []

    class FakeSession:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return self

        def get(self, model, ident):
            return store.get((model, ident))

        def add(self, obj):
            if isinstance(obj, AuditEvent):
                recorded_audits.append(obj)

    monkeypatch.setattr(email_api, 'Session', FakeSession)
    monkeypatch.setattr(
        trading,
        'as_data',
        lambda row, db: {
            'id': str(row.id),
            'side': 'BUY',
            'state': 'filled',
            'game_id': 'g1',
            'home': '灰熊',
            'away': '马刺',
            'market_question': 'Spurs vs. Grizzlies',
            'outcome_label': 'Spurs',
            'limit_price': '0.785',
            'size': '10',
            'created_at': '2026-12-09T02:20:30+00:00',
            'starts_at': '2026-12-09T02:30:00+00:00',
        },
    )
    monkeypatch.setattr(
        combo_api,
        'combo_data_one',
        lambda db, row: {
            'id': str(row.id),
            'direction': 'BUY',
            'quantity': '1.270891',
            'state': 'confirmed',
            'external_rfq_id': 'rfq-788535',
            'created_at': '2026-12-09T02:20:30+00:00',
            'fill_confirmed_at': '2026-12-09T02:20:30+00:00',
            'leg_count': 3,
            'buy_summary': {'size': '2.345699', 'price': '0.541796', 'cost': '1.270891', 'estimated': False},
            'legs': [
                {
                    'home': '孟菲斯灰熊',
                    'away': '圣安东尼奥马刺',
                    'market_question': 'Spurs vs. Grizzlies',
                    'outcome_label': 'Spurs',
                    'reference_price': '0.785',
                    'starts_at': '2026-12-09T02:30:00+00:00',
                }
            ],
        },
    )

    # require_enabled=False works even when enabled=False
    with FakeSession(None) as db:
        assert email_notifications.load_email_settings(db, req.app.state.settings, require_enabled=True) is None
        cfg = email_notifications.load_email_settings(db, req.app.state.settings, require_enabled=False)
        assert cfg is not None and cfg.recipients == ['dest@example.com']

    # Missing order -> 404
    missing_resp = email_api.send_single_order_email(req, uuid.uuid4())
    assert isinstance(missing_resp, JSONResponse) and missing_resp.status_code == 404

    # Unconfigured email -> 422
    store.pop((EmailNotificationSettings, 1))
    unconfigured_resp = email_api.send_single_order_email(req, intent_id)
    assert isinstance(unconfigured_resp, JSONResponse) and unconfigured_resp.status_code == 422
    store[(EmailNotificationSettings, 1)] = settings_row

    # Successful send for single and combo orders
    sent: list[tuple] = []
    monkeypatch.setattr(
        email_api,
        'send_email',
        lambda config, *, subject, text_body, html_body: sent.append((config, subject, text_body, html_body)),
    )

    single_resp = email_api.send_single_order_email(req, intent_id)
    assert single_resp['data'] == {'sent': True, 'recipient_email': 'dest@example.com'}
    assert sent[0][1] == ORDER_EMAIL_SUBJECT
    assert '灰熊 对 马刺' in sent[0][2]
    assert recorded_audits[-1].action == 'order_email_sent'
    assert recorded_audits[-1].entity_type == 'trade_intent'
    assert recorded_audits[-1].entity_id == intent_id

    combo_resp = email_api.send_combo_order_email(req, combo_id)
    assert combo_resp['data'] == {'sent': True, 'recipient_email': 'dest@example.com'}
    assert sent[1][1] == ORDER_EMAIL_SUBJECT
    assert '孟菲斯灰熊 对 圣安东尼奥马刺' in sent[1][2]
    assert recorded_audits[-1].action == 'order_email_sent'
    assert recorded_audits[-1].entity_type == 'combo_rfq'
    assert recorded_audits[-1].entity_id == combo_id
