"""private quick tests, personal library and listening history

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Quick tests: articles cut to their first chapters, private to their owner.
    op.add_column('articles', sa.Column('max_chapters', sa.Integer(), nullable=True))
    op.execute("""
        UPDATE articles a SET max_chapters = j.n
        FROM (
            SELECT DISTINCT ON (article_id) article_id, (options->>'max_chapters')::int AS n
            FROM jobs ORDER BY article_id, created_at DESC
        ) j
        WHERE j.article_id = a.id
    """)
    # Only full articles are shared, so only they are limited to one per URL.
    op.drop_constraint('articles_url_key', 'articles', type_='unique')
    op.create_index('uq_articles_shared_url', 'articles', ['url'], unique=True,
                    postgresql_where=sa.text('max_chapters IS NULL'))

    op.add_column('listening_progress', sa.Column('position_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('listening_progress', sa.Column('listened', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('listening_progress', sa.Column('saved_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        UPDATE listening_progress
        SET position_at = updated_at, listened = (position_seconds >= 30 OR finished)
    """)
    op.execute("UPDATE listening_progress SET saved_at = updated_at WHERE listened")
    # Everyone's library starts with what they added and what they listened to.
    op.execute("""
        INSERT INTO listening_progress (user_id, article_id, position_seconds, finished, saved_at)
        SELECT submitted_by, id, 0, false, created_at FROM articles WHERE submitted_by IS NOT NULL
        ON CONFLICT (user_id, article_id) DO UPDATE SET saved_at = excluded.saved_at
    """)


def downgrade() -> None:
    """Fails if a URL has both a full article and quick tests; delete the quick tests first."""
    op.execute("DELETE FROM listening_progress WHERE position_at IS NULL")
    op.drop_column('listening_progress', 'saved_at')
    op.drop_column('listening_progress', 'listened')
    op.drop_column('listening_progress', 'position_at')
    op.drop_index('uq_articles_shared_url', table_name='articles')
    op.create_unique_constraint('articles_url_key', 'articles', ['url'])
    op.drop_column('articles', 'max_chapters')
