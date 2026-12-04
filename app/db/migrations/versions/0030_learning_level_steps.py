"""Fence the previous generator and resume durable, reviewed generation steps."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0030_learning_level_steps'
down_revision = '0029_learning_levels'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_levels', sa.Column('checkpoint', JSONB))
    op.add_column('learning_levels', sa.Column('claims', sa.Integer, nullable=False, server_default='0'))
    op.add_column('learning_levels', sa.Column('started_at', sa.DateTime(timezone=True)))
    op.alter_column('learning_levels', 'status', server_default='step_queued')
    op.execute("""UPDATE learning_levels SET status = 'step_queued', attempts = 0, lease_until = NULL
                  WHERE status IN ('processing','queued')""")
    op.execute("UPDATE learning_levels SET status = 'step_failed' WHERE status = 'failed'")
    op.drop_index('ix_learning_levels_pending', table_name='learning_levels')
    op.create_index('ix_learning_levels_pending', 'learning_levels', ['status', 'lease_until'],
                    postgresql_where=sa.text("status IN ('step_queued', 'step_processing')"))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('LOCK TABLE learning_levels IN ACCESS EXCLUSIVE MODE')
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM learning_levels WHERE checkpoint IS NOT NULL)")):
        raise RuntimeError('Downgrade would discard saved generation progress')
    op.drop_index('ix_learning_levels_pending', table_name='learning_levels')
    op.create_index('ix_learning_levels_pending', 'learning_levels', ['status', 'lease_until'],
                    postgresql_where=sa.text("status IN ('queued', 'processing')"))
    op.alter_column('learning_levels', 'status', server_default='queued')
    op.execute("""UPDATE learning_levels SET status = 'queued', attempts = 0, lease_until = NULL
                  WHERE status IN ('step_queued','step_processing')""")
    op.execute("UPDATE learning_levels SET status = 'failed' WHERE status = 'step_failed'")
    op.drop_column('learning_levels', 'started_at')
    op.drop_column('learning_levels', 'claims')
    op.drop_column('learning_levels', 'checkpoint')
