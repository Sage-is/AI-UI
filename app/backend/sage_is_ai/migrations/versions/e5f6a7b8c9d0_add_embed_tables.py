"""Add site, embed_ticket and embed_receipt tables

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-07 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table(
        "site",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("secret_digest", sa.Text(), nullable=False),
        sa.Column("origins", sa.JSON(), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=True),
        sa.Column("agents", sa.JSON(), nullable=False),
        sa.Column("transcripts", sa.JSON(), nullable=False),
        sa.Column("daily_cap", sa.BigInteger(), nullable=False),
        sa.Column("sink_url", sa.Text(), nullable=True),
        sa.Column("sink_secret", sa.Text(), nullable=True),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=True, server_default="1"),
        sa.Column("created_at", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.BigInteger(), nullable=True),
    )
    op.create_table(
        "embed_ticket",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("secret_digest", sa.Text(), nullable=False),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=True),
        sa.Column("conversation", sa.Text(), nullable=True),
        sa.Column("subject", sa.JSON(), nullable=True),
        sa.Column("tools", sa.JSON(), nullable=True),
        sa.Column("ui", sa.JSON(), nullable=True),
        sa.Column("transcript", sa.Text(), nullable=False),
        sa.Column("privacy", sa.JSON(), nullable=True),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=True, server_default="0"),
        sa.Column("created_at", sa.BigInteger(), nullable=True),
    )
    op.create_index("embed_ticket_expires", "embed_ticket", ["expires_at"])
    op.create_table(
        "embed_receipt",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("site_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("conversation", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=True, server_default="0"),
        sa.Column("completion_tokens", sa.BigInteger(), nullable=True, server_default="0"),
        sa.Column("credits", sa.BigInteger(), nullable=True, server_default="0"),
        sa.Column("held", sa.BigInteger(), nullable=True, server_default="0"),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=True),
    )
    op.create_index("embed_receipt_site_day", "embed_receipt", ["site_id", "created_at"])


def downgrade():
    op.drop_index("embed_receipt_site_day", table_name="embed_receipt")
    op.drop_table("embed_receipt")
    op.drop_index("embed_ticket_expires", table_name="embed_ticket")
    op.drop_table("embed_ticket")
    op.drop_table("site")
