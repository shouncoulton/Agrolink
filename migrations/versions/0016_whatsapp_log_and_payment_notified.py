"""add whatsapp_log table and payments.farmer_notified_at

Revision ID: 0016_whatsapp_log_and_payment_notified
Revises: 0015_payment_and_wallet_tables
Create Date: 2026-11-16 17:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '0016_wa_log'
down_revision = '0015_payment_and_wallet_tables'
branch_labels = None
depends_on = None


def upgrade():
    # 1. Create whatsapp_message_type enum
    op.execute(
        "DO $$ BEGIN "
        "CREATE TYPE whatsapp_message_type AS ENUM ('payment_success', 'payment_failed', 'admin_test', 'other'); "
        "EXCEPTION WHEN duplicate_object THEN null; "
        "END $$;"
    )
    # 2. Create whatsapp_status enum
    op.execute(
        "DO $$ BEGIN "
        "CREATE TYPE whatsapp_send_status AS ENUM ('accepted', 'failed', 'skipped'); "
        "EXCEPTION WHEN duplicate_object THEN null; "
        "END $$;"
    )

    # 3. Create whatsapp_log table (never stores full phone numbers)
    op.create_table(
        'whatsapp_log',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('to_number_masked', sa.String(length=20), nullable=False, comment='e.g. +94*****1234, never full number'),
        sa.Column('type', sa.Text(), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('provider', sa.String(length=20), nullable=False, server_default='console'),
        sa.Column('status', sa.Text(), nullable=False, server_default='skipped'),
        sa.Column('error_code', sa.String(length=40), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('provider_message_id', sa.String(length=100), nullable=True),
        sa.Column('order_id', sa.Integer(), sa.ForeignKey('orders.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_whatsapp_log_created_at', 'whatsapp_log', ['created_at'])

    # 4. Add farmer_notified_at to payments (idempotency guard)
    op.add_column(
        'payments',
        sa.Column('farmer_notified_at', sa.DateTime(), nullable=True,
                  comment='Set when WhatsApp notification sent to farmer; prevents duplicate sends')
    )


def downgrade():
    op.drop_column('payments', 'farmer_notified_at')
    op.drop_index('ix_whatsapp_log_created_at', table_name='whatsapp_log')
    op.drop_table('whatsapp_log')
    op.execute("DROP TYPE IF EXISTS whatsapp_send_status")
    op.execute("DROP TYPE IF EXISTS whatsapp_message_type")
