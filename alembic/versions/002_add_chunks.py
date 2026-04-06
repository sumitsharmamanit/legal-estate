"""Add chunks table with pgvector embeddings

Revision ID: 002_add_chunks
Revises: 001_initial
Create Date: 2026-04-06 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "002_add_chunks"
down_revision: str | None = "001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "chunks",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("page_num", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
        ),
    )

    # Add vector column separately — Alembic doesn't have a native Vector type;
    # the extension must exist first (created above) before this DDL is valid.
    op.execute("ALTER TABLE chunks ADD COLUMN embedding vector(384) NOT NULL")

    op.execute(
        "CREATE INDEX chunks_embedding_idx ON chunks USING ivfflat (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.drop_table("chunks")
