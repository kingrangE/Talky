"""Keep text-free save receipts for the account lifetime, including after card deletion."""

from alembic import op
import sqlalchemy as sa

revision = '0022_learning_card_saves'
down_revision = '0021_learning_cards'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table('learning_card_saves',
                    sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
                    sa.Column('request_id', sa.Uuid(), primary_key=True),
                    sa.Column('source_digest', sa.String(64), nullable=False),
                    # A deleted card's ID remains reserved by the receipt.
                    sa.Column('card_id', sa.Uuid(), nullable=False))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table('learning_card_saves')
