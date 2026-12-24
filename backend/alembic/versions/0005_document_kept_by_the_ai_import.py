"""document kept by the AI import

The AI import reads a questionnaire from any document (PDF, Word, Excel, CSV,
text). dd_type_sources keeps that document for the review page, which shows it
next to the questions found in it: the file, its text by block for the formats
other than PDF, where each question was found (links) and the lines that read
like a question but match none (unmatched). One row at most per DD type.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24 16:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dd_type_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dd_type_id", sa.Integer(), nullable=False),
        sa.Column("filename", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column("content_type", sqlmodel.sql.sqltypes.AutoString(length=100), nullable=False),
        sa.Column("kind", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column(
            "blocks",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "links",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "unmatched",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dd_type_id"],
            ["dd_types.id"],
            name=op.f("fk_dd_type_sources_dd_type_id_dd_types"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dd_type_sources")),
    )
    op.create_index(
        op.f("ix_dd_type_sources_dd_type_id"), "dd_type_sources", ["dd_type_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_dd_type_sources_dd_type_id"), table_name="dd_type_sources")
    op.drop_table("dd_type_sources")
