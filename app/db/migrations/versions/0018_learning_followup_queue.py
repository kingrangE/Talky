"""Keep active follow-up work outside the released worker's queue."""

from alembic import op

revision = '0018_learning_followup_queue'
down_revision = '0017_learning_followup'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        UPDATE learning_turns
        SET status = 'followup_' || status
        WHERE followup AND status IN ('queued', 'processing', 'confirm')
    """)


def downgrade():
    # Reverting the statuses would expose these recordings to the released worker.
    pass
