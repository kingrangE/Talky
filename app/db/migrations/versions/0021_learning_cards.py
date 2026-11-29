"""Add account-owned expression snapshots."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0021_learning_cards'
down_revision = '0020_learning_stage_two'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table('learning_cards',
                    sa.Column('id', sa.Uuid(), primary_key=True),
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('expression_key', sa.Text(), nullable=False),
                    sa.Column('expression', sa.Text(), nullable=False),
                    sa.Column('notes', JSONB(), nullable=False),
                    sa.Column('source', JSONB(), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.UniqueConstraint('user_id', 'expression_key'))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table('learning_cards')
