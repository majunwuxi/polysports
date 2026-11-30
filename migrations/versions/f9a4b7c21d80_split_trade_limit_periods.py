"""Split wallet buy budget limits into UTC+8 00:00~11:59 and 12:00~23:59 periods."""

import sqlalchemy as sa
from alembic import op

revision = 'f9a4b7c21d80'
down_revision = 'd53ab7c89120'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('trade_limit_settings', sa.Column('max_morning_usd', sa.Numeric(), nullable=True))
    op.add_column('trade_limit_settings', sa.Column('max_afternoon_usd', sa.Numeric(), nullable=True))
    op.execute(
        """
        UPDATE trade_limit_settings
        SET max_morning_usd = max_daily_usd,
            max_afternoon_usd = max_daily_usd
        WHERE max_daily_usd IS NOT NULL
        """
    )

    op.add_column(
        'trade_budget_reservations',
        sa.Column('period', sa.String(length=2), server_default='pm', nullable=False),
    )
    op.execute(
        """
        UPDATE trade_budget_reservations r
        SET period = CASE
            WHEN EXTRACT(HOUR FROM COALESCE(t.created_at, c.created_at) AT TIME ZONE 'Asia/Shanghai') < 12
            THEN 'am'
            ELSE 'pm'
        END
        FROM (SELECT id, created_at FROM trade_intents) t
        FULL OUTER JOIN (SELECT id, created_at FROM combo_rfqs) c ON FALSE
        WHERE r.order_id = t.id OR r.order_id = c.id
        """
    )
    op.create_check_constraint(
        'ck_trade_budget_period',
        'trade_budget_reservations',
        "period IN ('am','pm')",
    )
    op.drop_index('ix_trade_budget_wallet_day', table_name='trade_budget_reservations')
    op.create_index(
        'ix_trade_budget_wallet_day_period',
        'trade_budget_reservations',
        ['wallet_id', 'day', 'period'],
    )


def downgrade():
    op.drop_index('ix_trade_budget_wallet_day_period', table_name='trade_budget_reservations')
    op.create_index('ix_trade_budget_wallet_day', 'trade_budget_reservations', ['wallet_id', 'day'])
    op.drop_constraint('ck_trade_budget_period', 'trade_budget_reservations', type_='check')
    op.drop_column('trade_budget_reservations', 'period')
    op.drop_column('trade_limit_settings', 'max_afternoon_usd')
    op.drop_column('trade_limit_settings', 'max_morning_usd')
