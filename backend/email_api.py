"""System settings API for order confirmation email notifications."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import auth
from .email_notifications import (
    ORDER_EMAIL_SUBJECT,
    TEST_EMAIL_SUBJECT,
    EmailConfigError,
    EmailRuntimeConfig,
    decrypt_smtp_password,
    encrypt_smtp_password,
    load_email_settings,
    public_email_settings,
    record_order_email_sent,
    render_combo_order_email,
    render_single_order_email,
    render_test_email,
    send_email,
    validate_email_config,
)
from .models import AuditEvent, ComboRFQ, EmailNotificationSettings, TradeIntent

logger = logging.getLogger('polysports.email_api')

router = APIRouter(prefix='/api/v1')


def ok(request: Request, data):
    return {'data': data, 'request_id': request.state.request_id}


class EmailNotificationSettingsBody(BaseModel):
    enabled: bool = False
    recipient_email: str | None = Field(default=None, max_length=320)
    smtp_host: str | None = Field(default=None, max_length=255)
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_security: Literal['ssl', 'starttls', 'none'] = 'ssl'
    smtp_username: str | None = Field(default=None, max_length=320)
    smtp_password: str | None = Field(default=None, max_length=512)
    clear_smtp_password: bool = False
    from_email: str | None = Field(default=None, max_length=320)
    from_name: str | None = Field(default=None, max_length=120)


@router.get('/system/email-notification')
def get_email_notification_settings(request: Request):
    with Session(request.app.state.engine) as db:
        row = db.get(EmailNotificationSettings, 1)
        return ok(request, public_email_settings(row))


@router.put('/system/email-notification')
def save_email_notification_settings(request: Request, body: EmailNotificationSettingsBody):
    try:
        validated = validate_email_config(
            enabled=body.enabled,
            recipient_email=body.recipient_email,
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_security=body.smtp_security,
            smtp_username=body.smtp_username,
            smtp_password=body.smtp_password,
            from_email=body.from_email,
            from_name=body.from_name,
        )
    except EmailConfigError as exc:
        return auth.error(request, 422, 'VALIDATION_ERROR', str(exc))

    auth_secret = request.app.state.settings.auth_secret.get_secret_value()
    with Session(request.app.state.engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('polysports:email-notification-settings', 0))"))
        existing = db.get(EmailNotificationSettings, 1)
        if body.clear_smtp_password:
            encrypted_password = None
        elif validated['smtp_password']:
            encrypted_password = encrypt_smtp_password(auth_secret, validated['smtp_password'])
        else:
            encrypted_password = existing.smtp_password_enc if existing is not None else None

        params = {
            'enabled': validated['enabled'],
            'recipient_email': validated['recipient_email'],
            'smtp_host': validated['smtp_host'],
            'smtp_port': validated['smtp_port'],
            'smtp_security': validated['smtp_security'],
            'smtp_username': validated['smtp_username'],
            'smtp_password_enc': encrypted_password,
            'from_email': validated['from_email'],
            'from_name': validated['from_name'],
        }
        db.execute(
            text('''INSERT INTO email_notification_settings (
                        id, enabled, recipient_email, smtp_host, smtp_port, smtp_security,
                        smtp_username, smtp_password_enc, from_email, from_name, updated_at
                    )
                    VALUES (
                        1, :enabled, :recipient_email, :smtp_host, :smtp_port, :smtp_security,
                        :smtp_username, :smtp_password_enc, :from_email, :from_name, now()
                    )
                    ON CONFLICT (id) DO UPDATE SET
                      enabled = EXCLUDED.enabled,
                      recipient_email = EXCLUDED.recipient_email,
                      smtp_host = EXCLUDED.smtp_host,
                      smtp_port = EXCLUDED.smtp_port,
                      smtp_security = EXCLUDED.smtp_security,
                      smtp_username = EXCLUDED.smtp_username,
                      smtp_password_enc = EXCLUDED.smtp_password_enc,
                      from_email = EXCLUDED.from_email,
                      from_name = EXCLUDED.from_name,
                      updated_at = now()'''),
            params,
        )
        db.add(
            AuditEvent(
                actor_id=request.state.admin_session['admin_id'],
                action='email_notification_updated',
                entity_type='email_notification',
                details={
                    'enabled': validated['enabled'],
                    'recipient_email': validated['recipient_email'],
                    'smtp_host': validated['smtp_host'],
                    'smtp_port': validated['smtp_port'],
                    'smtp_security': validated['smtp_security'],
                    'smtp_username': validated['smtp_username'],
                    'smtp_password_configured': bool(encrypted_password),
                    'from_email': validated['from_email'],
                    'from_name': validated['from_name'],
                },
            )
        )
        db.expire_all()
        saved = db.get(EmailNotificationSettings, 1)
        payload = public_email_settings(saved)
    return ok(request, payload)


@router.post('/system/email-notification/test')
def test_email_notification_settings(
    request: Request,
    body: EmailNotificationSettingsBody | None = Body(default=None),
):
    auth_secret = request.app.state.settings.auth_secret.get_secret_value()
    with Session(request.app.state.engine) as db:
        saved = db.get(EmailNotificationSettings, 1)

    fields_set = body.model_fields_set if body is not None else set()
    recipient_email = (
        body.recipient_email
        if body is not None and 'recipient_email' in fields_set
        else (saved.recipient_email if saved else None)
    )
    smtp_host = (
        body.smtp_host if body is not None and 'smtp_host' in fields_set else (saved.smtp_host if saved else None)
    )
    smtp_port = (
        body.smtp_port if body is not None and 'smtp_port' in fields_set else (saved.smtp_port if saved else 465)
    )
    smtp_security = (
        body.smtp_security
        if body is not None and 'smtp_security' in fields_set
        else (saved.smtp_security if saved else 'ssl')
    )
    smtp_username = (
        body.smtp_username
        if body is not None and 'smtp_username' in fields_set
        else (saved.smtp_username if saved else None)
    )
    from_email = (
        body.from_email if body is not None and 'from_email' in fields_set else (saved.from_email if saved else None)
    )
    from_name = (
        body.from_name if body is not None and 'from_name' in fields_set else (saved.from_name if saved else None)
    )

    password: str | None = None
    if body is not None and body.clear_smtp_password:
        password = None
    elif body is not None and body.smtp_password:
        password = body.smtp_password
    elif saved is not None and saved.smtp_password_enc:
        try:
            password = decrypt_smtp_password(auth_secret, saved.smtp_password_enc)
        except Exception:
            return auth.error(request, 502, 'EMAIL_SEND_FAILED', '测试邮件发送失败：已保存的发信密码无法解密，请重新输入并保存')

    try:
        validated = validate_email_config(
            enabled=True,
            recipient_email=recipient_email,
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_security=smtp_security,
            smtp_username=smtp_username,
            smtp_password=password,
            from_email=from_email,
            from_name=from_name,
            require_complete=True,
        )
    except EmailConfigError as exc:
        return auth.error(request, 422, 'VALIDATION_ERROR', str(exc))

    config = EmailRuntimeConfig(
        enabled=True,
        recipients=validated['recipients'],
        smtp_host=validated['smtp_host'],
        smtp_port=validated['smtp_port'],
        smtp_security=validated['smtp_security'],
        smtp_username=validated['smtp_username'],
        smtp_password=password,
        from_email=validated['effective_from'],
        from_name=validated['from_name'] or 'PolySports',
    )
    text_body, html_body = render_test_email()
    try:
        send_email(config, subject=TEST_EMAIL_SUBJECT, text_body=text_body, html_body=html_body)
    except Exception as exc:
        logger.warning('test_email_send_failed host=%s error=%s', config.smtp_host, type(exc).__name__)
        reason = type(exc).__name__
        return auth.error(request, 502, 'EMAIL_SEND_FAILED', f'测试邮件发送失败：{reason}，请检查发信服务器、端口、加密方式与账号密码')
    return ok(request, {'sent': True, 'recipient_email': ', '.join(config.recipients)})


def _send_manual_order_email(
    request: Request,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    model_cls,
    missing_msg: str,
    serialize_fn,
    render_fn,
):
    with Session(request.app.state.engine) as db:
        row = db.get(model_cls, entity_id)
        if row is None:
            return auth.error(request, 404, 'NOT_FOUND', missing_msg)
        config = load_email_settings(db, request.app.state.settings, require_enabled=False)
        if config is None:
            return auth.error(
                request,
                422,
                'EMAIL_NOT_CONFIGURED',
                '请先在「系统管理 / 下单邮件通知」中配置收件人邮箱和发信服务',
            )
        payload = serialize_fn(db, row)

    text_body, html_body = render_fn(payload)
    try:
        send_email(config, subject=ORDER_EMAIL_SUBJECT, text_body=text_body, html_body=html_body)
    except Exception as exc:
        logger.warning(
            'manual_order_email_failed entity_type=%s entity_id=%s error=%s',
            entity_type,
            entity_id,
            type(exc).__name__,
        )
        return auth.error(
            request,
            502,
            'EMAIL_SEND_FAILED',
            f'订单邮件发送失败：{type(exc).__name__}，请检查发信服务配置',
        )

    actor_id = getattr(request.state, 'admin_session', None)
    admin_id = actor_id['admin_id'] if isinstance(actor_id, dict) else None
    with Session(request.app.state.engine) as db, db.begin():
        record_order_email_sent(
            db,
            entity_type=entity_type,
            entity_id=entity_id,
            recipients=config.recipients,
            actor_id=admin_id,
            trigger='manual',
        )
    return ok(request, {'sent': True, 'recipient_email': ', '.join(config.recipients)})


@router.post('/trade-intents/{intent_id}/send-email')
def send_single_order_email(request: Request, intent_id: uuid.UUID):
    from .trading import as_data

    return _send_manual_order_email(
        request,
        entity_type='trade_intent',
        entity_id=intent_id,
        model_cls=TradeIntent,
        missing_msg='订单不存在',
        serialize_fn=lambda db, row: as_data(row, db),
        render_fn=render_single_order_email,
    )


@router.post('/combo-rfqs/{combo_id}/send-email')
def send_combo_order_email(request: Request, combo_id: uuid.UUID):
    from .combo_api import combo_data_one

    return _send_manual_order_email(
        request,
        entity_type='combo_rfq',
        entity_id=combo_id,
        model_cls=ComboRFQ,
        missing_msg='组合订单不存在',
        serialize_fn=combo_data_one,
        render_fn=render_combo_order_email,
    )
