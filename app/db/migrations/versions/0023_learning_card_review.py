"""Isolate card review jobs and enqueue their recordings on cascaded deletion."""

from alembic import op
import sqlalchemy as sa

revision = '0023_learning_card_review'
down_revision = '0022_learning_card_saves'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_attempts', sa.Column('review_card_id', sa.Uuid(),
                  sa.ForeignKey('learning_cards.id', name='fk_learning_attempts_review_card', ondelete='CASCADE')))
    op.create_index('ix_learning_attempts_review_card_id', 'learning_attempts', ['review_card_id'],
                    postgresql_where=sa.text('review_card_id IS NOT NULL'))
    op.create_index('uq_learning_card_review_open', 'learning_attempts', ['review_card_id'], unique=True,
                    postgresql_where=sa.text('completed_at IS NULL AND review_card_id IS NOT NULL'))
    op.create_table('learning_review_stats',
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
                    *(sa.Column(name, sa.Integer(), server_default='0', nullable=False)
                      for name in ('library_visits', 'starts', 'independent_successes')))
    op.execute("""
        CREATE FUNCTION enforce_learning_review_queue() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE is_review boolean;
        BEGIN
            SELECT review_card_id IS NOT NULL INTO is_review FROM learning_attempts WHERE id = NEW.attempt_id;
            IF is_review THEN
                IF NEW.followup OR NEW.question_id IS NOT NULL OR
                    (TG_OP = 'INSERT' AND NEW.status <> 'review_v1_queued') OR
                    NEW.status NOT IN ('review_v1_queued', 'review_v1_processing', 'review_v1_confirm',
                                       'review_v1_evaluated', 'review_v1_failed', 'review_v1_discarded') THEN
                    RAISE EXCEPTION 'card review turns require the review queue' USING ERRCODE = '23514';
                END IF;
            ELSIF left(NEW.status, 10) = 'review_v1_' THEN
                RAISE EXCEPTION 'the review queue requires a card attempt' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER enforce_learning_review_queue
        BEFORE INSERT OR UPDATE OF status, attempt_id, question_id, followup ON learning_turns
        FOR EACH ROW EXECUTE FUNCTION enforce_learning_review_queue();
    """)
    op.execute("""
        CREATE FUNCTION release_deleted_review_audio() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO pending_audio_deletions (path)
                SELECT audio_path FROM learning_turns
                WHERE attempt_id = OLD.id AND audio_path IS NOT NULL
                FOR UPDATE
                ON CONFLICT (path) DO NOTHING;
            RETURN OLD;
        END;
        $$;
        CREATE TRIGGER release_deleted_review_audio BEFORE DELETE ON learning_attempts
        FOR EACH ROW WHEN (OLD.review_card_id IS NOT NULL) EXECUTE FUNCTION release_deleted_review_audio();
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DELETE FROM learning_attempts WHERE review_card_id IS NOT NULL")
    op.execute('DROP TRIGGER release_deleted_review_audio ON learning_attempts')
    op.execute('DROP FUNCTION release_deleted_review_audio()')
    op.execute('DROP TRIGGER enforce_learning_review_queue ON learning_turns')
    op.execute('DROP FUNCTION enforce_learning_review_queue()')
    op.drop_table('learning_review_stats')
    op.drop_index('uq_learning_card_review_open', table_name='learning_attempts')
    op.drop_index('ix_learning_attempts_review_card_id', table_name='learning_attempts')
    op.drop_column('learning_attempts', 'review_card_id')
