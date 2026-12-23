"""several versions of an article, stopping and continuing work, credits

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Versions of one page are separate articles that share its URL.
    op.drop_index('uq_articles_shared_url', table_name='articles')
    op.create_index('ix_articles_url', 'articles', ['url'])

    op.add_column('articles', sa.Column('words', sa.Integer(), nullable=True))
    op.add_column('articles', sa.Column('content_hash', sa.String(length=64), nullable=True))
    op.add_column('articles', sa.Column('chapters_done', sa.Integer(), server_default='0', nullable=False))
    op.add_column('articles', sa.Column('chapters_total', sa.Integer(), nullable=True))

    op.add_column('jobs', sa.Column('progress', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False))
    op.add_column('jobs', sa.Column('chapters_written', sa.Integer(), server_default='0', nullable=False))
    op.add_column('jobs', sa.Column('cancel_requested', sa.Boolean(), server_default=sa.false(), nullable=False))

    op.add_column('users', sa.Column('name', sa.String(length=40), nullable=True))


def downgrade() -> None:
    """Fails if a page has more than one shared version; delete the extra ones first."""
    op.create_index('uq_articles_shared_url', 'articles', ['url'], unique=True,
                    postgresql_where=sa.text('max_chapters IS NULL'))
    op.drop_index('ix_articles_url', table_name='articles')
    op.execute("UPDATE articles SET status = 'failed' WHERE status = 'stopped'")
    op.execute("UPDATE jobs SET status = 'failed' WHERE status = 'stopped'")
    op.drop_column('users', 'name')
    op.drop_column('jobs', 'cancel_requested')
    op.drop_column('jobs', 'chapters_written')
    op.drop_column('jobs', 'progress')
    op.drop_column('articles', 'chapters_total')
    op.drop_column('articles', 'chapters_done')
    op.drop_column('articles', 'content_hash')
    op.drop_column('articles', 'words')
