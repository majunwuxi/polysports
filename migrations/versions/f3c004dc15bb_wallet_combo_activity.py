from alembic import op

revision = 'f3c004dc15bb'
down_revision = 'e92dba8713ac'
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE wallet_combo_activity (
            wallet text NOT NULL, tx text NOT NULL, token text NOT NULL, side text NOT NULL,
            traded_at timestamptz NOT NULL, title text NOT NULL, size numeric NOT NULL,
            amount numeric NOT NULL, legs jsonb NOT NULL,
            PRIMARY KEY (wallet, tx, token, side)
        )
    """)
    op.execute("CREATE INDEX ix_wallet_combo_activity_time ON wallet_combo_activity(traded_at DESC)")
    op.execute("CREATE TABLE wallet_combo_sync (wallet text PRIMARY KEY, succeeded_at timestamptz NOT NULL)")


def downgrade():
    op.drop_table('wallet_combo_sync')
    op.drop_table('wallet_combo_activity')
