"""Add singleton email_notification_settings table."""

import sqlalchemy as sa
from alembic import op

revision = 'a7c9e2f41b80'
down_revision = 'f3c004dc15bb'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'email_notification_settings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('recipient_email', sa.String(length=320), nullable=True),
        sa.Column('smtp_host', sa.String(length=255), nullable=True),
        sa.Column('smtp_port', sa.Integer(), nullable=False, server_default='465'),
        sa.Column('smtp_security', sa.String(length=16), nullable=False, server_default='ssl'),
        sa.Column('smtp_username', sa.String(length=320), nullable=True),
        sa.Column('smtp_password_enc', sa.Text(), nullable=True),
        sa.Column('from_email', sa.String(length=320), nullable=True),
        sa.Column('from_name', sa.String(length=120), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('id = 1', name='ck_email_notification_singleton'),
        sa.CheckConstraint("smtp_security IN ('ssl','starttls','none')", name='ck_email_notification_security'),
    )


def downgrade():
    op.drop_table('email_notification_settings')
