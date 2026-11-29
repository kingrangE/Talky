"""Isolate jobs that require the catalog evaluation contract."""

from alembic import op

revision = '0019_learning_catalog_queue'
down_revision = '0018_learning_followup_queue'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('LOCK TABLE learning_turns IN SHARE ROW EXCLUSIVE MODE')
    op.execute("""
        UPDATE learning_turns AS turn
        SET status = 'catalog_v1_' || replace(turn.status, 'followup_', '')
        FROM learning_attempts AS attempt
        WHERE turn.attempt_id = attempt.id AND (turn.followup OR attempt.definition ? 'lesson_id')
          AND turn.status IN ('queued', 'processing', 'confirm',
                              'followup_queued', 'followup_processing', 'followup_confirm')
    """)
    op.execute("""
        CREATE FUNCTION enforce_learning_catalog_queue() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status IN ('queued', 'processing', 'confirm',
                              'followup_queued', 'followup_processing', 'followup_confirm')
                AND (NEW.followup OR EXISTS (
                    SELECT 1 FROM learning_attempts
                    WHERE id = NEW.attempt_id AND definition ? 'lesson_id'
                )) THEN
                RAISE EXCEPTION 'catalog learning turns require the catalog queue' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER enforce_learning_catalog_queue
        BEFORE INSERT ON learning_turns FOR EACH ROW EXECUTE FUNCTION enforce_learning_catalog_queue()
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('DROP TRIGGER enforce_learning_catalog_queue ON learning_turns')
    op.execute('DROP FUNCTION enforce_learning_catalog_queue()')
    # Keep active catalog work outside older workers' queues.
