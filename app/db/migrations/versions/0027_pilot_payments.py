"""Store test payment orders and their individual entitlements."""
from alembic import op
import sqlalchemy as sa

revision = '0027_pilot_payments'
down_revision = '0026_pilot_pass'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('pilot_payments',
                    sa.Column('id', sa.Uuid(), primary_key=True),
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('amount', sa.Integer(), nullable=False),
                    sa.Column('status', sa.String(16), nullable=False),
                    sa.Column('payment_key', sa.String(200)),
                    sa.Column('grant_id', sa.Uuid(), sa.ForeignKey('pilot_passes.id'), unique=True))
    op.create_index('ix_pilot_payments_user_id', 'pilot_payments', ['user_id'])


def downgrade():
    op.drop_table('pilot_payments')
