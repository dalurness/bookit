"""one API key per AI provider

Moves users' Anthropic keys into provider_keys. The ciphertext is copied as is:
it stays bound to the same user and purpose, so it still decrypts.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('provider_keys',
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=32), nullable=False),
    sa.Column('key_enc', sa.LargeBinary(), nullable=False),
    sa.Column('hint', sa.String(length=8), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'provider')
    )
    op.execute("""
        INSERT INTO provider_keys (user_id, provider, key_enc, hint, updated_at)
        SELECT id, 'anthropic', anthropic_key_enc, coalesce(anthropic_key_hint, ''), coalesce(anthropic_key_updated_at, now())
        FROM users WHERE anthropic_key_enc IS NOT NULL
    """)
    # AI jobs from before this change all ran on Anthropic.
    op.execute("""
        UPDATE jobs SET options = options || '{"provider": "anthropic"}'
        WHERE NOT coalesce((options->>'offline')::boolean, false)
    """)
    op.drop_column('users', 'anthropic_key_updated_at')
    op.drop_column('users', 'anthropic_key_hint')
    op.drop_column('users', 'anthropic_key_enc')


def downgrade() -> None:
    """Keys for other providers are lost."""
    op.add_column('users', sa.Column('anthropic_key_enc', sa.LargeBinary(), nullable=True))
    op.add_column('users', sa.Column('anthropic_key_hint', sa.String(length=8), nullable=True))
    op.add_column('users', sa.Column('anthropic_key_updated_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        UPDATE users SET anthropic_key_enc = k.key_enc, anthropic_key_hint = k.hint, anthropic_key_updated_at = k.updated_at
        FROM provider_keys k WHERE k.user_id = users.id AND k.provider = 'anthropic'
    """)
    op.drop_table('provider_keys')
