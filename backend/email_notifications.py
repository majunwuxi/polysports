"""Order confirmation email notification configuration, trade-card rendering, and SMTP delivery."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import re
import secrets
import smtplib
import ssl
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from email.utils import formataddr
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .models import AuditEvent, EmailNotificationSettings

logger = logging.getLogger('polysports.email')

ORDER_EMAIL_SUBJECT = '就在刚刚，我在polymarket投注了我关注的比赛赛事！'
TEST_EMAIL_SUBJECT = '[测试] ' + ORDER_EMAIL_SUBJECT

_TZ_UTC8 = ZoneInfo('Asia/Shanghai')
_EMAIL_RE = re.compile(r'^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$')
_VS_PREFIX_RE = re.compile(r'^[^:]*\bvs\.?\b[^:]*:\s*', re.IGNORECASE)
_SECURITY_MODES = ('ssl', 'starttls', 'none')
_SMTP_TIMEOUT_SECONDS = 15

_SINGLE_STATE_LABELS = {
    'submitting': '提交中',
    'pending': '已接受，待核对',
    'partially_filled': '部分成交',
    'filled': '全部成交',
    'rejected': '已拒绝',
    'cancelled': '已撤单',
    'unknown': '结果未知',
}

_COMBO_STATE_LABELS = {
    'requesting': '询价中',
    'quoted': '已报价，未确认成交',
    'accepting': '确认中',
    'executing': '执行中，未确认成交',
    'confirmed': '已确认',
    'expired': '报价已过期',
    'rejected': '已拒绝',
    'failed': '未成交',
    'unknown': '结果未知',
}


class EmailConfigError(ValueError):
    """Raised when email notification configuration is invalid."""


@dataclass(slots=True)
class EmailRuntimeConfig:
    enabled: bool
    recipients: list[str]
    smtp_host: str
    smtp_port: int
    smtp_security: str
    smtp_username: str | None
    smtp_password: str | None
    from_email: str
    from_name: str | None


def _derive_keys(auth_secret: str) -> tuple[bytes, bytes]:
    root = auth_secret.encode('utf-8')
    enc_key = hmac.new(root, b'polysports:email:enc:v1', hashlib.sha256).digest()
    mac_key = hmac.new(root, b'polysports:email:mac:v1', hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    chunks: list[bytes] = []
    counter = 0
    total = 0
    while total < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, 'big')).digest()
        chunks.append(block)
        total += len(block)
        counter += 1
    return b''.join(chunks)[:length]


def encrypt_smtp_password(auth_secret: str, plaintext: str) -> str:
    if not auth_secret:
        raise ValueError('auth_secret must not be empty')
    enc_key, mac_key = _derive_keys(auth_secret)
    nonce = secrets.token_bytes(16)
    raw = plaintext.encode('utf-8')
    stream = _keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream, strict=True))
    tag = hmac.new(mac_key, b'v1:' + nonce + ciphertext, hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode('ascii').rstrip('=')
    return 'v1:' + encoded


def decrypt_smtp_password(auth_secret: str, token: str) -> str:
    if not token or not token.startswith('v1:'):
        raise ValueError('unsupported encrypted secret format')
    enc_key, mac_key = _derive_keys(auth_secret)
    payload_b64 = token[3:]
    padded = payload_b64 + '=' * (-len(payload_b64) % 4)
    raw = base64.urlsafe_b64decode(padded.encode('ascii'))
    if len(raw) < 16 + 32:
        raise ValueError('corrupted encrypted secret')
    nonce = raw[:16]
    tag = raw[-32:]
    ciphertext = raw[16:-32]
    expected_tag = hmac.new(mac_key, b'v1:' + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError('secret authentication failed')
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    return plaintext.decode('utf-8')


def _has_crlf(value: str) -> bool:
    return '\r' in value or '\n' in value


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def parse_recipients(raw: str | None) -> list[str]:
    cleaned = _clean_optional(raw)
    if cleaned is None:
        return []
    if _has_crlf(cleaned):
        raise EmailConfigError('收件人邮箱包含非法换行符')
    parts = [part.strip() for part in re.split(r'[,;]', cleaned)]
    recipients = [part for part in parts if part]
    if not recipients:
        raise EmailConfigError('请填写有效的收件人邮箱地址')
    for addr in recipients:
        if not _EMAIL_RE.fullmatch(addr) or len(addr) > 254:
            raise EmailConfigError(f'收件人邮箱格式无效：{addr}')
    return recipients


def validate_email_config(
    *,
    enabled: bool,
    recipient_email: str | None,
    smtp_host: str | None,
    smtp_port: int,
    smtp_security: str,
    smtp_username: str | None,
    smtp_password: str | None,
    from_email: str | None,
    from_name: str | None,
    require_complete: bool | None = None,
) -> dict:
    recipients = parse_recipients(recipient_email)
    host = _clean_optional(smtp_host)
    username = _clean_optional(smtp_username)
    sender = _clean_optional(from_email)
    sender_name = _clean_optional(from_name)

    if smtp_security not in _SECURITY_MODES:
        raise EmailConfigError('SMTP 加密方式无效')
    if not isinstance(smtp_port, int) or isinstance(smtp_port, bool) or not 1 <= smtp_port <= 65535:
        raise EmailConfigError('SMTP 端口必须在 1 到 65535 之间')
    if host is not None and (any(ch.isspace() or ord(ch) < 32 for ch in host) or len(host) > 255):
        raise EmailConfigError('SMTP 服务器地址格式无效')
    if username is not None and _has_crlf(username):
        raise EmailConfigError('SMTP 用户名包含非法字符')
    if sender is not None and (_has_crlf(sender) or not _EMAIL_RE.fullmatch(sender) or len(sender) > 254):
        raise EmailConfigError('发件人邮箱格式无效')
    if sender_name is not None and (_has_crlf(sender_name) or len(sender_name) > 120):
        raise EmailConfigError('发件人名称无效')

    effective_from = sender or (username if username and _EMAIL_RE.fullmatch(username) else None)
    must_complete = enabled if require_complete is None else require_complete
    if must_complete:
        if not recipients:
            raise EmailConfigError('启用邮件通知时必须填写至少一个收件人邮箱')
        if not host:
            raise EmailConfigError('启用邮件通知时必须填写 SMTP 服务器地址')
        if not effective_from:
            raise EmailConfigError('请填写发件人邮箱，或使用邮箱地址作为 SMTP 用户名')

    return {
        'enabled': bool(enabled),
        'recipients': recipients,
        'recipient_email': ', '.join(recipients) if recipients else None,
        'smtp_host': host,
        'smtp_port': smtp_port,
        'smtp_security': smtp_security,
        'smtp_username': username,
        'smtp_password': smtp_password if smtp_password else None,
        'from_email': sender,
        'effective_from': effective_from,
        'from_name': sender_name,
    }


def public_email_settings(row: EmailNotificationSettings | None) -> dict:
    if row is None:
        return {
            'enabled': False,
            'recipient_email': '',
            'smtp_host': '',
            'smtp_port': 465,
            'smtp_security': 'ssl',
            'smtp_username': '',
            'smtp_password_configured': False,
            'from_email': '',
            'from_name': 'PolySports',
            'subject': ORDER_EMAIL_SUBJECT,
        }
    return {
        'enabled': bool(row.enabled),
        'recipient_email': row.recipient_email or '',
        'smtp_host': row.smtp_host or '',
        'smtp_port': int(row.smtp_port or 465),
        'smtp_security': row.smtp_security or 'ssl',
        'smtp_username': row.smtp_username or '',
        'smtp_password_configured': bool(row.smtp_password_enc),
        'from_email': row.from_email or '',
        'from_name': row.from_name or 'PolySports',
        'subject': ORDER_EMAIL_SUBJECT,
    }


def load_email_settings(db, settings, *, require_enabled: bool = True) -> EmailRuntimeConfig | None:
    row = db.get(EmailNotificationSettings, 1)
    if row is None or (require_enabled and not row.enabled):
        return None
    password: str | None = None
    if row.smtp_password_enc:
        try:
            password = decrypt_smtp_password(settings.auth_secret.get_secret_value(), row.smtp_password_enc)
        except Exception:
            logger.warning('email_settings_password_decrypt_failed')
            return None
    try:
        validated = validate_email_config(
            enabled=row.enabled,
            recipient_email=row.recipient_email,
            smtp_host=row.smtp_host,
            smtp_port=int(row.smtp_port),
            smtp_security=row.smtp_security,
            smtp_username=row.smtp_username,
            smtp_password=password,
            from_email=row.from_email,
            from_name=row.from_name,
            require_complete=True,
        )
    except EmailConfigError:
        return None
    return EmailRuntimeConfig(
        enabled=bool(row.enabled),
        recipients=validated['recipients'],
        smtp_host=validated['smtp_host'],
        smtp_port=validated['smtp_port'],
        smtp_security=validated['smtp_security'],
        smtp_username=validated['smtp_username'],
        smtp_password=password,
        from_email=validated['effective_from'],
        from_name=validated['from_name'] or 'PolySports',
    )


def record_order_email_sent(
    db,
    *,
    entity_type: str,
    entity_id: uuid.UUID | str,
    recipients: list[str],
    actor_id=None,
    trigger: str = 'auto',
) -> None:
    eid = entity_id if isinstance(entity_id, uuid.UUID) else uuid.UUID(str(entity_id))
    db.add(
        AuditEvent(
            actor_id=actor_id,
            action='order_email_sent',
            entity_type=entity_type,
            entity_id=eid,
            details={
                'recipient_email': ', '.join(recipients),
                'trigger': trigger,
            },
        )
    )


def sent_email_entity_ids(db, entity_type: str, entity_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not entity_ids:
        return set()
    rows = db.scalars(
        select(AuditEvent.entity_id)
        .where(
            AuditEvent.action == 'order_email_sent',
            AuditEvent.entity_type == entity_type,
            AuditEvent.entity_id.in_(entity_ids),
        )
        .distinct()
    )
    return {row for row in rows if row is not None}


def _short_question(question: object) -> str:
    text = str(question or '').strip()
    if not text:
        return '未知市场'
    return _VS_PREFIX_RE.sub('', text)


def _format_utc8(value: object, empty: str = '暂无记录') -> str:
    if not value:
        return empty
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TZ_UTC8)
    else:
        dt = dt.astimezone(_TZ_UTC8)
    return dt.strftime('%Y-%m-%d %H:%M:%S UTC+8')


def _decimal_str(value: object) -> Decimal | None:
    if value is None or value == '':
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _trim_decimal(value: Decimal) -> str:
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _html_card(*, badge: str, title: str, rows: list[tuple[str, str]], legs: list[str] | None = None, footer: str) -> str:
    row_html = ''.join(
        '<tr>'
        f'<td style="padding:6px 12px 6px 0;color:#526b60;font-size:13px;white-space:nowrap;vertical-align:top;">{html.escape(label)}</td>'
        f'<td style="padding:6px 0;color:#18332b;font-size:13px;font-weight:600;">{html.escape(val)}</td>'
        '</tr>'
        for label, val in rows
    )
    legs_html = ''
    if legs:
        items = ''.join(
            f'<li style="margin:6px 0;padding:8px 10px;background:#f4f8f5;border:1px solid #dce8e0;border-radius:8px;color:#1b382f;font-size:13px;">{html.escape(leg)}</li>'
            for leg in legs
        )
        legs_html = (
            '<div style="margin-top:14px;">'
            '<div style="font-size:12px;font-weight:700;color:#486459;margin-bottom:6px;">组合明细</div>'
            f'<ul style="list-style:none;margin:0;padding:0;">{items}</ul>'
            '</div>'
        )
    return (
        '<!doctype html><html><body style="margin:0;padding:20px;background:#eef4f0;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #d5e3da;border-radius:14px;overflow:hidden;">'
        '<div style="padding:18px 22px;background:linear-gradient(120deg,#183c36,#2a5950);color:#f5faf7;">'
        f'<div style="font-size:11px;letter-spacing:.08em;opacity:.85;text-transform:uppercase;">{html.escape(badge)}</div>'
        f'<h2 style="margin:6px 0 0;font-size:18px;font-weight:700;">{html.escape(title)}</h2>'
        '</div>'
        '<div style="padding:18px 22px;">'
        f'<table style="width:100%;border-collapse:collapse;">{row_html}</table>'
        f'{legs_html}'
        f'<div style="margin-top:16px;padding-top:12px;border-top:1px solid #e6efe9;font-size:12px;color:#6b8075;">{html.escape(footer)}</div>'
        '</div></div></body></html>'
    )


def render_single_order_email(order: dict) -> tuple[str, str]:
    side_label = '买入' if order.get('side') == 'BUY' else '卖出'
    state_label = _SINGLE_STATE_LABELS.get(str(order.get('state') or ''), str(order.get('state') or '状态未知'))
    title = f'{side_label} · {state_label}'

    if order.get('game_id'):
        matchup = f"{order.get('home') or '未知主队'} 对 {order.get('away') or '未知客队'}"
    else:
        matchup = '未关联赛事'
    question = _short_question(order.get('market_question'))
    outcome_label = str(order.get('outcome_label') or '未知选项')
    market_line = f'{matchup} · {question} · {outcome_label}'

    limit_price = order.get('limit_price')
    size = order.get('size')
    matched_size = order.get('matched_size')
    display_size = matched_size if matched_size is not None else size
    summary_parts = [f'限价 {limit_price}', f'{display_size} 份']
    p_dec = _decimal_str(limit_price)
    s_dec = _decimal_str(size)
    if p_dec is not None and s_dec is not None:
        summary_parts.append(f'预计金额 {_trim_decimal((p_dec * s_dec).quantize(Decimal("0.0001")))} pUSD')
    if matched_size is not None and str(matched_size) != str(size):
        summary_parts.append(f'已成交 {matched_size} 份（委托 {size} 份）')
    summary_line = ' · '.join(summary_parts)

    order_ref = str(order.get('external_order_id') or order.get('id') or '-')
    rows = [
        ('赛事与选项', market_line),
        ('报价与份额', summary_line),
        ('下单时间', _format_utc8(order.get('created_at'))),
        ('比赛开始', _format_utc8(order.get('starts_at'))),
        ('赛果轮询', _format_utc8(order.get('first_poll_at'), '未排期')),
        ('订单编号', order_ref),
    ]
    text_lines = [
        ORDER_EMAIL_SUBJECT,
        '',
        f'【单场交易卡片】{title}',
        *(f'{label}：{val}' for label, val in rows),
        '',
        '来自 PolySports 工作台下单通知',
    ]
    html_body = _html_card(
        badge='POLYSPORTS · 单场交易卡片',
        title=title,
        rows=rows,
        footer='来自 PolySports 工作台下单通知（以交易记录与 Polymarket 最终对账为准）',
    )
    return '\n'.join(text_lines), html_body


def render_combo_order_email(combo: dict) -> tuple[str, str]:
    direction = combo.get('direction')
    direction_label = '买入' if direction == 'BUY' else '卖出'
    state_label = _COMBO_STATE_LABELS.get(str(combo.get('state') or ''), str(combo.get('state') or '状态未知'))
    title = f'组合{direction_label} · {state_label}'

    buy_summary = combo.get('buy_summary') if isinstance(combo.get('buy_summary'), dict) else None
    if direction == 'BUY' and buy_summary and any(buy_summary.get(k) for k in ('cost', 'size', 'price')):
        prefix = '约 ' if buy_summary.get('estimated') else ''
        parts = []
        if buy_summary.get('cost'):
            parts.append(f"投入 {prefix}{buy_summary['cost']} pUSD")
        if buy_summary.get('size'):
            parts.append(f"份额 {buy_summary['size']} 份")
        if buy_summary.get('price'):
            parts.append(f"每份价格 {buy_summary['price']}")
        amount_line = ' · '.join(parts)
    else:
        amount_line = f"委托数量/预算 {combo.get('quantity') or '-'}"

    leg_lines: list[str] = []
    for idx, leg in enumerate(combo.get('legs') or [], 1):
        matchup = f"{leg.get('home') or '未知主队'} 对 {leg.get('away') or '未知客队'}"
        question = _short_question(leg.get('market_question'))
        outcome_label = str(leg.get('outcome_label') or '未知选项')
        parts = [f'{idx}. {matchup} · {question} · {outcome_label}']
        if leg.get('reference_price'):
            parts.append(f"参考价 {leg['reference_price']}")
        if leg.get('starts_at'):
            parts.append(f"开赛 {_format_utc8(leg['starts_at'])}")
        leg_lines.append(' · '.join(parts))

    rfq_ref = str(combo.get('external_rfq_id') or combo.get('id') or '-')
    rows = [
        ('资金与份额', amount_line),
        ('组合腿数', f"{combo.get('leg_count') or len(leg_lines)} 腿"),
        ('下单时间', _format_utc8(combo.get('created_at'))),
        ('成交确认时间', _format_utc8(combo.get('fill_confirmed_at'), '确认中/待对账')),
        ('组合编号', rfq_ref),
    ]
    text_lines = [
        ORDER_EMAIL_SUBJECT,
        '',
        f'【组合交易卡片】{title}',
        *(f'{label}：{val}' for label, val in rows),
    ]
    if leg_lines:
        text_lines.append('组合明细：')
        text_lines.extend(leg_lines)
    text_lines.extend(['', '来自 PolySports 工作台下单通知'])

    html_body = _html_card(
        badge='POLYSPORTS · 组合交易卡片',
        title=title,
        rows=rows,
        legs=leg_lines,
        footer='来自 PolySports 工作台下单通知（以交易记录与 Polymarket 最终对账为准）',
    )
    return '\n'.join(text_lines), html_body


def render_test_email() -> tuple[str, str]:
    sample_order = {
        'id': '00000000-0000-0000-0000-000000000000',
        'side': 'BUY',
        'state': 'pending',
        'game_id': 'sample',
        'home': '测试主队',
        'away': '测试客队',
        'market_question': '测试主队 vs 测试客队: 测试主队获胜',
        'outcome_label': 'Yes',
        'limit_price': '0.52',
        'size': '10',
        'created_at': datetime.now(_TZ_UTC8).isoformat(),
        'starts_at': datetime.now(_TZ_UTC8).isoformat(),
        'first_poll_at': None,
        'external_order_id': 'TEST-EMAIL-CARD',
    }
    text_body, html_body = render_single_order_email(sample_order)
    note = '这是一封来自 PolySports「工作台 / 系统管理」的测试邮件，用于验证发信服务与收件地址是否可用。'
    text_body = note + '\n\n' + text_body
    html_body = html_body.replace(
        '<div style="padding:18px 22px;">',
        f'<div style="padding:18px 22px;"><p style="margin:0 0 12px;padding:8px 10px;background:#eef7f2;border-radius:8px;color:#1d5c46;font-size:12.5px;">{html.escape(note)}</p>',
        1,
    )
    return text_body, html_body


def send_email(config: EmailRuntimeConfig, *, subject: str, text_body: str, html_body: str) -> None:
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = formataddr((config.from_name or 'PolySports', config.from_email))
    msg['To'] = ', '.join(config.recipients)
    msg.set_content(text_body, subtype='plain', charset='utf-8')
    msg.add_alternative(html_body, subtype='html', charset='utf-8')

    if config.smtp_security == 'ssl':
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS, context=context) as smtp:
            if config.smtp_username and config.smtp_password:
                smtp.login(config.smtp_username, config.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS) as smtp:
            if config.smtp_security == 'starttls':
                smtp.starttls(context=ssl.create_default_context())
            if config.smtp_username and config.smtp_password:
                smtp.login(config.smtp_username, config.smtp_password)
            smtp.send_message(msg)


def _dispatch_email_thread(
    engine,
    config: EmailRuntimeConfig,
    *,
    kind: str,
    entity_type: str,
    target_id: object,
    text_body: str,
    html_body: str,
) -> None:
    def _worker() -> None:
        try:
            send_email(config, subject=ORDER_EMAIL_SUBJECT, text_body=text_body, html_body=html_body)
            logger.info('order_email_notification_sent kind=%s id=%s', kind, target_id)
        except Exception as exc:
            logger.warning('order_email_notification_failed kind=%s id=%s error=%s', kind, target_id, type(exc).__name__)
            return
        if target_id:
            try:
                from sqlalchemy.orm import Session

                with Session(engine) as db, db.begin():
                    record_order_email_sent(
                        db,
                        entity_type=entity_type,
                        entity_id=str(target_id),
                        recipients=config.recipients,
                        trigger='auto',
                    )
            except Exception as exc:
                logger.warning(
                    'order_email_audit_record_failed kind=%s id=%s error=%s', kind, target_id, type(exc).__name__
                )

    thread = threading.Thread(target=_worker, name=f'polysports-email-{kind}', daemon=True)
    thread.start()


def _load_runtime_config_safely(engine, settings) -> EmailRuntimeConfig | None:
    from sqlalchemy.orm import Session

    try:
        with Session(engine) as db:
            return load_email_settings(db, settings)
    except Exception as exc:
        logger.warning('order_email_settings_load_failed error=%s', type(exc).__name__)
        return None


def notify_single_order_async(engine, settings, order_data: dict) -> bool:
    config = _load_runtime_config_safely(engine, settings)
    if config is None:
        return False
    text_body, html_body = render_single_order_email(order_data)
    _dispatch_email_thread(
        engine,
        config,
        kind='single',
        entity_type='trade_intent',
        target_id=order_data.get('id'),
        text_body=text_body,
        html_body=html_body,
    )
    return True


def notify_combo_order_async(engine, settings, combo_data: dict) -> bool:
    config = _load_runtime_config_safely(engine, settings)
    if config is None:
        return False
    text_body, html_body = render_combo_order_email(combo_data)
    _dispatch_email_thread(
        engine,
        config,
        kind='combo',
        entity_type='combo_rfq',
        target_id=combo_data.get('id'),
        text_body=text_body,
        html_body=html_body,
    )
    return True
