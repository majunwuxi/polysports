from alembic import op
import sqlalchemy as sa

revision = 'e92dba8713ac'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('trade_intents', sa.Column('external_asset_id', sa.String(78)))
    op.add_column('trade_intents', sa.Column('external_condition_id', sa.String(66)))
    for column in ('game_id', 'market_link_id', 'outcome_id'):
        op.alter_column('trade_intents', column, nullable=True)
    op.create_table(
        'external_order_sync',
        sa.Column('wallet_id', sa.Uuid(), primary_key=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True)),
        sa.Column('succeeded_at', sa.DateTime(timezone=True)),
        sa.Column('error', sa.String(80)),
    )


def downgrade():
    for column in ('game_id', 'market_link_id', 'outcome_id'):
        op.alter_column('trade_intents', column, nullable=False)
    op.drop_column('trade_intents', 'external_condition_id')
    op.drop_column('trade_intents', 'external_asset_id')
    op.drop_table('external_order_sync')
