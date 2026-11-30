"""Identify Google accounts by subject and consume short-lived login challenges."""
from alembic import op
import sqlalchemy as sa

revision = '0028_google_accounts'
down_revision = '0027_pilot_payments'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column('users', sa.Column('google_sub', sa.String(255)))
    op.add_column('users', sa.Column('google_email', sa.String(254)))
    op.create_unique_constraint('uq_users_google_sub', 'users', ['google_sub'])
    op.create_table('google_login_challenges',
                    sa.Column('nonce', sa.String(64), primary_key=True),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_google_login_challenges_expires_at', 'google_login_challenges', ['expires_at'])


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('LOCK TABLE users IN ACCESS EXCLUSIVE MODE')
    if op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT FROM users WHERE google_sub IS NOT NULL)')):
        raise RuntimeError('Removing Google identities would prevent existing users from signing in')
    op.drop_table('google_login_challenges')
    op.drop_constraint('uq_users_google_sub', 'users', type_='unique')
    op.drop_column('users', 'google_email')
    op.drop_column('users', 'google_sub')
