"""Record distinct start keys that resume an existing learning attempt."""

from alembic import op
import sqlalchemy as sa

revision = '0015_learning_starts'
down_revision = '0014_learning'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        'learning_starts',
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('request_id', sa.Uuid(), primary_key=True),
        sa.Column('attempt_id', sa.Uuid(), sa.ForeignKey('learning_attempts.id', ondelete='CASCADE'), nullable=False),
    )
    op.create_index('ix_learning_starts_attempt_id', 'learning_starts', ['attempt_id'])


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table('learning_starts')
