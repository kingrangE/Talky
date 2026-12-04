"""Preserve the released curriculum as level one and queue its graduates."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0029_learning_levels'
down_revision = '0028_google_accounts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_attempts', sa.Column('level', sa.Integer, server_default='1', nullable=False))
    op.create_table('learning_levels',
                    sa.Column('user_id', sa.Uuid, sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
                    sa.Column('level', sa.Integer, primary_key=True),
                    sa.Column('status', sa.String(16), server_default='queued', nullable=False),
                    sa.Column('attempts', sa.Integer, server_default='0', nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
                    sa.Column('lease_until', sa.DateTime(timezone=True)),
                    sa.Column('lessons', JSONB), sa.Column('report', JSONB), sa.Column('source', sa.String(16)))
    op.create_index('ix_learning_levels_pending', 'learning_levels', ['status', 'lease_until'],
                    postgresql_where=sa.text("status IN ('queued', 'processing')"))
    op.execute("""
        INSERT INTO learning_levels (user_id, level)
        SELECT user_id, 2 FROM learning_attempts WHERE completed_at IS NOT NULL AND pilot_pass_id IS NULL
        AND lesson IN ('dessert-check','cafe-stage-two','station-trip','hotel-change','community-plan')
        GROUP BY user_id HAVING count(DISTINCT lesson) = 5
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM learning_levels WHERE status = 'ready')")):
        raise RuntimeError('Downgrade would discard personalized lessons and reports')
    op.drop_table('learning_levels')
    op.drop_column('learning_attempts', 'level')
