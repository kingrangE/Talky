"""Track the optional learning turn separately from the completed scene."""

from alembic import op
import sqlalchemy as sa

revision = '0017_learning_followup'
down_revision = '0016_discard_failed_transcripts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_attempts', sa.Column('followup_skipped_at', sa.DateTime(timezone=True)))
    op.add_column('learning_turns', sa.Column('followup', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column('learning_turns', 'followup')
    op.drop_column('learning_attempts', 'followup_skipped_at')
