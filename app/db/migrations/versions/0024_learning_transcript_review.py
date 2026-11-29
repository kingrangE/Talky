"""Let new learning clients request review before evaluation."""

from alembic import op
import sqlalchemy as sa

revision = '0024_learning_transcript_review'
down_revision = '0023_learning_card_review'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_turns', sa.Column('review_transcript', sa.Boolean(),
                                             nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('learning_turns', 'review_transcript')
