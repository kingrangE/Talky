"""Store account recommendations, frozen question progress, and question-bound receipts."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0020_learning_stage_two'
down_revision = '0019_learning_catalog_queue'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('learning_attempts', sa.Column('stage_two_progress', JSONB()))
    op.add_column('learning_turns', sa.Column('question_id', sa.String(16)))
    op.create_index('uq_learning_stage_two_open', 'learning_attempts', ['user_id'], unique=True,
                    postgresql_where=sa.text("lesson = 'cafe-stage-two' AND completed_at IS NULL"))
    op.create_table('learning_recommendations',
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
                    sa.Column('recommendation', JSONB(), nullable=False),
                    sa.Column('selected', sa.String(16)))
    op.execute("""
        CREATE FUNCTION enforce_stage_two_queue() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM learning_attempts WHERE id = NEW.attempt_id AND lesson = 'cafe-stage-two')
                AND (NEW.status <> 'stage2_v1_queued' OR NEW.question_id IS NULL OR NEW.followup) THEN
                RAISE EXCEPTION 'stage two turns require a question and the stage two queue' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER enforce_stage_two_queue BEFORE INSERT ON learning_turns
        FOR EACH ROW EXECUTE FUNCTION enforce_stage_two_queue()
    """)


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('DROP TRIGGER enforce_stage_two_queue ON learning_turns')
    op.execute('DROP FUNCTION enforce_stage_two_queue()')
    op.drop_table('learning_recommendations')
    op.drop_index('uq_learning_stage_two_open', table_name='learning_attempts')
    op.drop_column('learning_turns', 'question_id')
    op.drop_column('learning_attempts', 'stage_two_progress')
