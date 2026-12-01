"""Add football_ou45_snapshots table and allow ou45_snapshot scheduled jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = 'c2d8e4a91f30'
down_revision = 'f9a4b7c21d80'
branch_labels = None
depends_on = None

KINDS = "kind IN ('sync','result_poll','trade_reconcile','combo_reconcile','cleanup','combo_watchdog','ou45_snapshot')"
OLD_KINDS = "kind IN ('sync','result_poll','trade_reconcile','combo_reconcile','cleanup','combo_watchdog')"
TARGETS = """(
    (kind = 'result_poll' AND watched_game_id IS NOT NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'sync' AND watched_game_id IS NULL AND sync_run_id IS NOT NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'trade_reconcile' AND trade_intent_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'combo_reconcile' AND combo_rfq_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL)
    OR (kind = 'cleanup' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)
    OR (kind = 'combo_watchdog' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)
    OR (kind = 'ou45_snapshot' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)
)"""
OLD_TARGETS = """(
    (kind = 'result_poll' AND watched_game_id IS NOT NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'sync' AND watched_game_id IS NULL AND sync_run_id IS NOT NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'trade_reconcile' AND trade_intent_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND combo_rfq_id IS NULL)
    OR (kind = 'combo_reconcile' AND combo_rfq_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL)
    OR (kind = 'cleanup' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)
    OR (kind = 'combo_watchdog' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)
)"""


def upgrade():
    op.drop_constraint('ck_jobs_target', 'jobs', type_='check')
    op.drop_constraint('ck_jobs_kind', 'jobs', type_='check')
    op.create_check_constraint('ck_jobs_kind', 'jobs', KINDS)
    op.create_check_constraint('ck_jobs_target', 'jobs', TARGETS)

    op.create_table(
        'football_ou45_snapshots',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('game_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('games.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('snapshot_date', sa.Date(), nullable=False),
        sa.Column('slot_hour', sa.Integer(), nullable=False),
        sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('line', sa.Numeric(6, 2), nullable=False, server_default='4.5'),
        sa.Column('market_question', sa.Text(), nullable=True),
        sa.Column('over_price', sa.Numeric(10, 6), nullable=True),
        sa.Column('under_price', sa.Numeric(10, 6), nullable=True),
        sa.Column('accepting_orders', sa.Boolean(), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('error_code', sa.String(length=80), nullable=True),
        sa.UniqueConstraint('game_id', 'snapshot_date', 'slot_hour', name='uq_football_ou45_game_slot'),
        sa.CheckConstraint('slot_hour IN (19, 20, 21)', name='ck_football_ou45_slot_hour'),
        sa.CheckConstraint("status IN ('recorded','market_missing','source_error')", name='ck_football_ou45_status'),
    )
    op.create_index(
        'ix_football_ou45_date_slot',
        'football_ou45_snapshots',
        ['snapshot_date', 'slot_hour', 'captured_at'],
    )


def downgrade():
    op.drop_index('ix_football_ou45_date_slot', table_name='football_ou45_snapshots')
    op.drop_table('football_ou45_snapshots')

    op.execute("DELETE FROM job_runs WHERE job_id IN (SELECT id FROM jobs WHERE kind = 'ou45_snapshot')")
    op.execute("DELETE FROM jobs WHERE kind = 'ou45_snapshot'")
    op.drop_constraint('ck_jobs_target', 'jobs', type_='check')
    op.drop_constraint('ck_jobs_kind', 'jobs', type_='check')
    op.create_check_constraint('ck_jobs_kind', 'jobs', OLD_KINDS)
    op.create_check_constraint('ck_jobs_target', 'jobs', OLD_TARGETS)
