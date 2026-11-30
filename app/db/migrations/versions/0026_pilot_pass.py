"""Issue account-scoped pilot passes and identify their learning attempts."""
from alembic import op
import sqlalchemy as sa

revision = '0026_pilot_pass'
down_revision = '0025_learning_transfer'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table('pilot_passes',
                    sa.Column('id', sa.Uuid(), primary_key=True),
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('revoked_at', sa.DateTime(timezone=True)))
    op.create_index('ix_pilot_passes_user_id', 'pilot_passes', ['user_id'])
    op.add_column('learning_attempts', sa.Column('pilot_pass_id', sa.Uuid(), sa.ForeignKey('pilot_passes.id')))
    op.create_index('ix_learning_attempts_pilot_pass_id', 'learning_attempts', ['pilot_pass_id'])


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column('learning_attempts', 'pilot_pass_id')
    op.drop_table('pilot_passes')
