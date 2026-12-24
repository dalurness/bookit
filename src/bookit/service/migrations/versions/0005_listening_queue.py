"""each user's listening queue

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('listening_progress', sa.Column('queue_position', sa.Integer(), nullable=True))
    op.add_column('listening_progress', sa.Column('queued_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('listening_progress', 'queued_at')
    op.drop_column('listening_progress', 'queue_position')
