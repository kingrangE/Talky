"""Remove previously retained transcripts from terminal learning failures."""

from alembic import op

revision = '0016_discard_failed_transcripts'
down_revision = '0015_learning_starts'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        UPDATE learning_turns
        SET transcript = NULL, language = NULL
        WHERE status IN ('failed', 'discarded')
          AND (transcript IS NOT NULL OR language IS NOT NULL)
    """)


def downgrade():
    # Erased transcripts cannot be restored when reverting code.
    pass
