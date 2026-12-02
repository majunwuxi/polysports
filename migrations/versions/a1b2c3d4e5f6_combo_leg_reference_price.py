"""Add optional per-leg reference_price snapshot to combo_legs."""

import sqlalchemy as sa
from alembic import op

revision = 'a1b2c3d4e5f6'
down_revision = 'c2d8e4a91f30'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('combo_legs', sa.Column('reference_price', sa.Numeric(), nullable=True))


def downgrade():
    op.drop_column('combo_legs', 'reference_price')
