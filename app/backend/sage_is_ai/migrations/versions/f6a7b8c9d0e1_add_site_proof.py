"""Add a site's domain proof and terms acceptance

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-07 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("site", sa.Column("proof_token", sa.Text(), nullable=True))
    op.add_column("site", sa.Column("proven_at", sa.BigInteger(), nullable=True))
    op.add_column("site", sa.Column("terms_at", sa.BigInteger(), nullable=True))


def downgrade():
    op.drop_column("site", "terms_at")
    op.drop_column("site", "proven_at")
    op.drop_column("site", "proof_token")
