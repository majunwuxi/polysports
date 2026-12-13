"""Allow espn_football as a result binding provider."""

from alembic import op

revision = 'b8d4e1f92c30'
down_revision = 'a7c9e2f41b80'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('ck_result_binding_provider', 'result_binding_requests', type_='check')
    op.create_check_constraint(
        'ck_result_binding_provider',
        'result_binding_requests',
        "provider IN ('api_football','espn_football','balldontlie')",
    )


def downgrade():
    op.drop_constraint('ck_result_binding_provider', 'result_binding_requests', type_='check')
    op.create_check_constraint(
        'ck_result_binding_provider',
        'result_binding_requests',
        "provider IN ('api_football','balldontlie')",
    )
