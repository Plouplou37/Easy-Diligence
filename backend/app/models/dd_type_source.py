"""The document a DD type was read from by the AI import, kept for the review
page that compares it with the questions found in it."""

from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import LargeBinary
from sqlmodel import Field, Relationship

from app.models.base import JSONType, SQLModel, timestamp_field

if TYPE_CHECKING:
    from app.models.dd_types import DDType


class DDTypeSource(SQLModel, table=True):
    __tablename__ = "dd_type_sources"

    id: int | None = Field(default=None, primary_key=True)
    dd_type_id: int = Field(foreign_key="dd_types.id", unique=True, index=True)
    filename: str = Field(max_length=255)
    content_type: str = Field(max_length=100)
    # "pdf": shown as the PDF itself, a question links to a page.
    # "text": shown as its blocks (paragraphs, table rows, sheet rows), a
    # question links to a block.
    kind: str = Field(max_length=10)
    content: bytes = Field(sa_type=LargeBinary)
    page_count: int | None = None
    blocks: Any | None = Field(default=None, sa_type=JSONType)  # "text" documents only
    # One entry per question found, by question id:
    # {"<id>": {"location": page or block or null, "match": "exact" | "close" |
    # "missing" | "unchecked"}}
    links: Any | None = Field(default=None, sa_type=JSONType)
    # Lines of the document that read like a question and match none:
    # [{"location": page or block, "text": "..."}]
    unmatched: Any | None = Field(default=None, sa_type=JSONType)
    created_at: datetime = timestamp_field(nullable=False)

    dd_type: Optional["DDType"] = Relationship(back_populates="source")


class SourceLink(SQLModel):
    question_id: int
    location: int | None
    match: str


class SourceLine(SQLModel):
    location: int | None
    text: str


class DDTypeSourceResponse(SQLModel):
    """What the review page needs, without the file itself."""

    filename: str
    content_type: str
    kind: str
    page_count: int | None
    blocks: list[str]
    links: list[SourceLink]
    unmatched: list[SourceLine]


class ImportReview(SQLModel):
    """How the questions of an AI import were checked against the document."""

    questions: int
    exact: int  # found word for word
    close: int  # found with small differences
    missing: int  # not found: to check
    unchecked: int  # the document has no text to check against (a scan)
    possibly_missed: int  # lines that read like a question and match none
