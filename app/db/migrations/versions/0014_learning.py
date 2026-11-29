"""Add account-owned cafe attempts, queued turns and clerk speech cache."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0014_learning'
down_revision = '0013_conversation_read_indexes'
branch_labels = None
depends_on = None


def job_columns():
    return (
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('lease_until', sa.DateTime(timezone=True)),
    )


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table('learning_attempts',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('lesson', sa.String(32), nullable=False),
        sa.Column('definition', JSONB(), nullable=False),
        sa.Column('hint_count', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('user_id', 'request_id'),
    )
    op.create_index('ix_learning_attempts_user_lesson', 'learning_attempts', ['user_id', 'lesson', 'created_at'])
    op.create_table('learning_turns',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('attempt_id', sa.Uuid(), sa.ForeignKey('learning_attempts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('digest', sa.String(64), nullable=False),
        sa.Column('hint_count', sa.Integer(), nullable=False),
        sa.Column('audio_path', sa.Text()),
        sa.Column('transcript', sa.Text()),
        sa.Column('language', sa.String(16)),
        sa.Column('confirmed_at', sa.DateTime(timezone=True)),
        sa.Column('result', JSONB()),
        *job_columns(),
        sa.UniqueConstraint('user_id', 'request_id'),
    )
    op.create_index('ix_learning_turns_attempt_created', 'learning_turns', ['attempt_id', 'created_at'])
    op.create_index('ix_learning_turns_status_expiry', 'learning_turns', ['status', 'expires_at'])
    op.create_table('learning_clerk_audio',
        sa.Column('id', sa.String(64), primary_key=True),
        sa.Column('line', sa.Text(), nullable=False),
        sa.Column('definition_version', sa.Integer(), nullable=False),
        sa.Column('wav', sa.LargeBinary()),
        *job_columns(),
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table('learning_clerk_audio')
    op.drop_table('learning_turns')
    op.drop_table('learning_attempts')
