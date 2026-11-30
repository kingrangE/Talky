"""Remember the free conversation opened from a completed lesson."""

from alembic import op
import sqlalchemy as sa

revision = '0025_learning_transfer'
down_revision = '0024_learning_transcript_review'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_attempts', sa.Column('transfer_conversation_id', sa.Uuid()))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column('learning_attempts', 'transfer_conversation_id')
