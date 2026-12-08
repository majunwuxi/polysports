"""钱包汇总接口测试（使用模拟数据，不访问真实数据库或链上 RPC）。"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from backend import market_api
from backend.models import ComboFill, ComboRFQ, TradeFill, TradeIntent


def _wallet(label: str, address: str):
    return SimpleNamespace(
        label=label,
        wallet_address=address,
        signer_address=address,
        wallet_type='DEPOSIT_WALLET',
        credential_ref=label,
    )


def _request(wallets):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                engine=object(),
                settings=SimpleNamespace(wallets=wallets, wallet_credentials={}, polygon_rpc_url=None),
            )
        ),
        state=SimpleNamespace(request_id='req-wallet-summary'),
    )


def test_wallets_summary_sums_multiple_wallets_and_unsettled_stake(monkeypatch):
    w1 = _wallet('w1', '0x1111111111111111111111111111111111111111')
    w2 = _wallet('w2', '0x2222222222222222222222222222222222222222')

    # 单场未结算买入：成交 20 份（TradeFill 10 * 0.4 + 10 * 0.5 = 9.0），已平仓 5 份（剩余比例 15/20 -> 6.75）
    s_id = uuid.uuid4()
    single_open = SimpleNamespace(
        id=s_id,
        side='BUY',
        state='filled',
        matched_size=Decimal('20'),
        requested_size=Decimal('20'),
        limit_price=Decimal('0.5'),
    )
    single_fill_1 = SimpleNamespace(intent_id=s_id, size=Decimal('10'), price=Decimal('0.4'), status='confirmed')
    single_fill_2 = SimpleNamespace(intent_id=s_id, size=Decimal('10'), price=Decimal('0.5'), status='confirmed')
    single_close = SimpleNamespace(parent_trade_id=s_id, matched_size=Decimal('5'))

    # 组合未结算买入：confirmed fill 成本 12.0，份额 30；无平仓 -> 12.0
    c_id = uuid.uuid4()
    combo_open = SimpleNamespace(
        id=c_id,
        direction='BUY',
        state='confirmed',
        quantity=Decimal('12'),
        quote_required=Decimal('12'),
        quote_receive=Decimal('30'),
    )
    combo_fill = SimpleNamespace(rfq_id=c_id, cost=Decimal('12.0'), size=Decimal('30'), state='confirmed')

    seen_queries = []

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalars(self, query):
            seen_queries.append(query)
            sql = str(query.compile(dialect=postgresql.dialect()))
            if 'FROM trade_intents' in sql and 'trade_intents.parent_trade_id IN' in sql:
                return [single_close]
            if 'FROM trade_intents' in sql:
                return [single_open]
            if 'FROM combo_rfqs' in sql and 'combo_rfqs.parent_combo_id IN' in sql:
                return []
            if 'FROM combo_rfqs' in sql:
                return [combo_open]
            if 'FROM combo_fills' in sql:
                return [combo_fill]
            return []

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(
        market_api,
        'rows_by_attr',
        lambda db, model, attr, ids: {s_id: [single_fill_1, single_fill_2]} if model is TradeFill else {},
    )
    monkeypatch.setattr(
        market_api,
        '_wallet_collateral_balance',
        lambda settings, wallet: Decimal('100.25') if wallet.label == 'w1' else Decimal('50.5'),
    )

    resp = market_api.wallets_summary(_request([w1, w2]))
    data = resp['data']

    assert data['wallet_count'] == 2
    assert data['balance_complete'] is True
    assert data['balance'] == '150.75'
    # 未结算投入 = 6.75 + 12 = 18.75；总资产 = 150.75 + 18.75 = 169.5
    assert data['unsettled_stake'] == '18.75'
    assert data['total_assets'] == '169.5'

    # 确认查询条件排除了已绑定赛果或已停单的持仓
    single_sql = str(seen_queries[0].compile(dialect=postgresql.dialect()))
    assert 'NOT (EXISTS' in single_sql
    assert 'poly_markets.accepting_orders IS false' in single_sql


def test_wallets_summary_handles_unavailable_balance(monkeypatch):
    w1 = _wallet('w1', '0x1111111111111111111111111111111111111111')

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalars(self, query):
            return []

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(market_api, '_wallet_collateral_balance', lambda settings, wallet: None)

    resp = market_api.wallets_summary(_request([w1]))
    data = resp['data']
    assert data['wallet_count'] == 1
    assert data['balance'] is None
    assert data['balance_complete'] is False
    assert data['unsettled_stake'] == '0'
    assert data['total_assets'] is None
