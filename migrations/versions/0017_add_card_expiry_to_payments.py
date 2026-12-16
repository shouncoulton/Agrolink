"""add card_expiry to payments

Revision ID: 0017_card_expiry
Revises: 0016_wa_log
Create Date: 2026-11-17 11:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '0017_card_expiry'
down_revision = '0016_wa_log'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('payments', sa.Column('card_expiry', sa.String(length=5), nullable=True))


def downgrade():
    op.drop_column('payments', 'card_expiry')
