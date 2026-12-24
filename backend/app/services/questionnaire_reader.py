"""Reading a questionnaire from any document with the model: the AI import.

The file parser (file_parser.py) reads questionnaires laid out in our own
template. External companies send theirs in any shape: a PDF (sometimes a
scan), a Word document, a spreadsheet of their own. Here the model reads the
document and returns its sections and questions, word for word, with where
each question is. The code then checks every question against the document's
own text and keeps where it was found, for the review page that shows the
document next to the questions (models/dd_type_source.py).

The model works on slices of the document (PAGES_PER_CALL pages of a PDF, about
SLICE_CHARS characters of the other formats), sent in parallel; a section that
runs over two slices is put back together.
"""

import base64
import csv
import logging
import re
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from io import BytesIO, StringIO
from pathlib import PurePath
from typing import Any

import docx
import openpyxl
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from app.core.exceptions import InvalidRequestError
from app.engine.openai_client import OpenAIProcessor
from app.models.dd_type_source import ImportReview
from app.services.file_parser import Section
from app.services.question_codes import assign_codes

logger = logging.getLogger(__name__)

PAGES_PER_CALL = 8  # pages of a PDF read by one request
SLICE_CHARS = 24_000  # characters of the other formats read by one request
MAX_PARALLEL_CALLS = 4
MAX_ATTEMPTS = 2  # per slice: one retry, then the import fails
MAX_OUTPUT_TOKENS = 16_000
MAX_UNMATCHED = 100  # lines listed as possibly missed, at most
CLOSE_MATCH = 0.8  # share of a question's words found in one place

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "txt": "text/plain",
    "md": "text/markdown",
}

_LOCATION_RULE = {
    "pdf": (
        "the number of the page, in this file, where the question starts "
        "(the first page of this file is 1)"
    ),
    "text": "the number in square brackets of the block where the question starts",
}

INSTRUCTIONS = """You turn a due diligence questionnaire into structured data.

Return every question the respondent is asked to answer, in the order of the \
document, grouped in the document's sections.
- Copy each question word for word, as printed. Never rephrase, translate, \
correct, merge or split questions. Keep the sub-parts of a question (a), b)...) \
inside it, unless the document numbers them as separate questions.
- "ref": the question's own number or reference as printed (for example "3.2" \
or "B.4a"), or null when it has none.
- A section is a heading of the document. Keep its title as printed, without \
its number. Questions before any heading go in a section titled "General".
- Leave out cover pages, tables of contents, instructions to the respondent, \
definitions, signature blocks and answer fields.
- "location": {location_rule}.
- "continues_previous": true only for the first section of these pages when \
its heading is not on them, because the section started earlier in the document.
- When there is no question, return an empty list of sections."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sections"],
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "continues_previous", "questions"],
                "properties": {
                    "title": {"type": "string"},
                    "continues_previous": {"type": "boolean"},
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "ref", "location"],
                            "properties": {
                                "text": {"type": "string"},
                                "ref": {"type": ["string", "null"]},
                                "location": {"type": ["integer", "null"]},
                            },
                        },
                    },
                },
            },
        }
    },
}

# (instructions, content parts) -> the model's answer, parsed.
AskModel = Callable[[str, list[dict[str, Any]]], Any]


@dataclass
class Document:
    """The text of a document, by page (PDF) or by block (the other formats)."""

    kind: str  # "pdf" or "text"
    extension: str
    units: list[str]
    page_count: int | None = None

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.extension]


@dataclass
class Check:
    """Where a question was found in the document, and how surely."""

    location: int | None
    match: str  # "exact", "close", "missing" or "unchecked"


@dataclass
class Reading:
    """A questionnaire read from a document, ready for add_structure."""

    document: Document
    sections: list[Section]
    checks: list[Check]  # one per question, in the order of the sections
    unmatched: list[dict[str, Any]] = field(default_factory=list)

    @property
    def review(self) -> ImportReview:
        matches = [check.match for check in self.checks]
        return ImportReview(
            questions=len(matches),
            exact=matches.count("exact"),
            close=matches.count("close"),
            missing=matches.count("missing"),
            unchecked=matches.count("unchecked"),
            possibly_missed=len(self.unmatched),
        )


# --- The document's own text --------------------------------------------------------


def extension_of(filename: str) -> str:
    return PurePath(filename or "").suffix.lower().lstrip(".")


def _docx_blocks(content: bytes) -> list[str]:
    """Paragraphs and table rows, in the order of the document."""
    document = docx.Document(BytesIO(content))
    blocks: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, document).text.strip()
            if text:
                blocks.append(text)
        elif tag == "tbl":
            for row in Table(child, document).rows:
                cells: list[str] = []
                for cell in row.cells:
                    text = cell.text.strip()
                    if text and text not in cells:  # merged cells repeat their text
                        cells.append(text)
                if cells:
                    blocks.append(" | ".join(cells))
    return blocks


def _sheet_blocks(content: bytes) -> list[str]:
    workbook = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
    blocks: list[str] = []
    several = len(workbook.worksheets) > 1
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows(values_only=True):
            cells = [
                str(value).strip() for value in row if value is not None and str(value).strip()
            ]
            if cells:
                line = " | ".join(cells)
                blocks.append(f"{sheet.title}: {line}" if several else line)
    return blocks


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def _csv_blocks(content: bytes) -> list[str]:
    text = _decode(content)
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = csv.reader(StringIO(text), dialect)
    return [
        " | ".join(c.strip() for c in row if c.strip())
        for row in rows
        if any(c.strip() for c in row)
    ]


def read_document(content: bytes, filename: str) -> Document:
    """The text of the document, or an error for the user when it cannot be read."""
    extension = extension_of(filename)
    if extension not in CONTENT_TYPES:
        raise InvalidRequestError(
            "Unsupported file format. Supported formats: "
            + ", ".join(f".{e}" for e in CONTENT_TYPES)
        )
    try:
        if extension == "pdf":
            reader = PdfReader(BytesIO(content))
            if reader.is_encrypted and not reader.decrypt(""):
                raise InvalidRequestError("The PDF is protected by a password")
            pages = [_join_hyphenated(page.extract_text() or "") for page in reader.pages]
            return Document("pdf", extension, pages, page_count=len(pages))
        if extension == "docx":
            return Document("text", extension, _docx_blocks(content))
        if extension == "xlsx":
            return Document("text", extension, _sheet_blocks(content))
        if extension == "csv":
            return Document("text", extension, _csv_blocks(content))
        lines = [line.strip() for line in _decode(content).splitlines()]
        return Document("text", extension, [line for line in lines if line])
    except InvalidRequestError:
        raise
    except (PdfReadError, ValueError, KeyError, OSError) as error:
        logger.warning("Unreadable %s questionnaire: %s", extension, error)
        raise InvalidRequestError(f"The .{extension} file could not be read") from error


def _join_hyphenated(text: str) -> str:
    """'manage-\\nment' -> 'management': words cut at the end of a PDF line."""
    return re.sub(r"(\w)-\n(\w)", r"\1\2", text)


# --- The model ------------------------------------------------------------------------


def _pdf_slice(reader: PdfReader, start: int, end: int) -> bytes:
    writer = PdfWriter()
    for index in range(start, end):
        writer.add_page(reader.pages[index])
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@dataclass
class _Slice:
    content: list[dict[str, Any]]
    offset: int  # added to a location the model returns
    first: int  # the range of valid locations once offset
    last: int


def _slices(document: Document, content: bytes) -> list[_Slice]:
    if document.kind == "pdf":
        reader = PdfReader(BytesIO(content))
        total = len(reader.pages)
        slices = []
        for start in range(0, total, PAGES_PER_CALL):
            end = min(start + PAGES_PER_CALL, total)
            data = base64.b64encode(_pdf_slice(reader, start, end)).decode("ascii")
            slices.append(
                _Slice(
                    content=[
                        {
                            "type": "input_file",
                            "filename": f"pages-{start + 1}-{end}.pdf",
                            "file_data": f"data:application/pdf;base64,{data}",
                        },
                        {
                            "type": "input_text",
                            "text": f"These are pages {start + 1} to {end} of a document of {total} pages.",
                        },
                    ],
                    offset=start,
                    first=start + 1,
                    last=end,
                )
            )
        return slices

    slices = []
    total = len(document.units)
    start = 0
    while start < total:
        end, size = start, 0
        while end < total and (end == start or size + len(document.units[end]) <= SLICE_CHARS):
            size += len(document.units[end]) + 8
            end += 1
        lines = "\n".join(f"[{index}] {document.units[index]}" for index in range(start, end))
        slices.append(
            _Slice(
                content=[
                    {
                        "type": "input_text",
                        "text": f"Blocks {start} to {end - 1} of a document of {total} blocks:\n{lines}",
                    }
                ],
                offset=0,
                first=start,
                last=end - 1,
            )
        )
        start = end
    return slices


def _ask_with_retry(ask: AskModel, kind: str, one: _Slice) -> Any:
    instructions = INSTRUCTIONS.format(location_rule=_LOCATION_RULE[kind])
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return ask(instructions, one.content)
        except Exception:
            if attempt == MAX_ATTEMPTS:
                logger.exception("Reading a questionnaire slice failed")
                raise
            logger.warning("Reading a questionnaire slice failed, trying again", exc_info=True)
    return None  # unreachable: the last attempt raises


def ask_openai(instructions: str, content: list[dict[str, Any]]) -> Any:
    """One request to the model, its answer parsed (Structured Outputs)."""
    return OpenAIProcessor().generate_structured(
        instructions, content, "questionnaire", SCHEMA, MAX_OUTPUT_TOKENS
    )


# --- Putting it together ----------------------------------------------------------------


def _merge(document: Document, slices: list[_Slice], answers: list[Any]) -> list[dict[str, Any]]:
    """The sections of all slices, a section cut by a slice boundary joined again."""
    sections: list[dict[str, Any]] = []
    for one, answer in zip(slices, answers, strict=True):
        for position, section in enumerate((answer or {}).get("sections") or []):
            questions = []
            for question in section.get("questions") or []:
                text = str(question.get("text") or "").strip()
                if not text:
                    continue
                location = question.get("location")
                if isinstance(location, int):
                    location += one.offset
                    if not one.first <= location <= one.last:
                        location = None
                else:
                    location = None
                reference = str(question.get("ref") or "").strip() or None
                questions.append({"text": text, "ref": reference, "location": location})
            title = str(section.get("title") or "").strip() or "General"
            joins = bool(sections) and (
                (position == 0 and bool(section.get("continues_previous")))
                or normalise(title) == normalise(sections[-1]["title"])
            )
            if joins:
                sections[-1]["questions"].extend(questions)
            else:
                sections.append({"title": title, "questions": questions})
    return [section for section in sections if section["questions"]]


def normalise(text: str) -> str:
    """Lower case words only, for comparing a question with the document."""
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).lower()))


def _words(text: str) -> set[str]:
    return {word for word in normalise(text).split() if len(word) >= 3}


class Checker:
    """Finds a question in the document's text: word for word, nearly, or not at all.

    The text of each page or block is normalised once, not once per question.
    """

    def __init__(self, document: Document):
        self.kind = document.kind
        self.units = [normalise(unit) for unit in document.units]
        self.words = [set(unit.split()) for unit in self.units]

    def _location(self, index: int) -> int:
        return index + 1 if self.kind == "pdf" else index  # a page from 1, a block from 0

    def check(self, text: str, hint: int | None) -> Check:
        """Where the question is; `hint`: where the model said it is."""
        index = None if hint is None else (hint - 1 if self.kind == "pdf" else hint)
        if index is not None and not 0 <= index < len(self.units):
            index = None
        order = list(range(len(self.units)))
        if index is not None:
            order.sort(key=lambda i: abs(i - index))  # nearest to the hint first

        wanted = normalise(text)
        if wanted:
            for i in order:
                if wanted in self.units[i]:
                    return Check(self._location(i), "exact")
            words = _words(text)
            if len(words) >= 3:
                best, best_index = 0.0, None
                for i in order:
                    share = len(words & self.words[i]) / len(words)
                    if share > best:
                        best, best_index = share, i
                if best >= CLOSE_MATCH and best_index is not None:
                    return Check(self._location(best_index), "close")
        return Check(hint, "missing")


def _unmatched_lines(document: Document, questions: list[str]) -> list[dict[str, Any]]:
    """Lines that read like a question (they end with '?') and match no question
    found, word for word or nearly."""
    found = [(normalise(question), _words(question)) for question in questions]

    def covered(line: str) -> bool:
        wanted, words = normalise(line), _words(line)
        for text, question_words in found:
            if text and (wanted in text or text in wanted):
                return True
            if len(words) >= 3 and len(words & question_words) / len(words) >= CLOSE_MATCH:
                return True
        return False

    lines = []
    for index, unit in enumerate(document.units):
        for raw in unit.split("\n"):
            line = raw.strip()
            if len(line) < 12 or not line.endswith("?") or not normalise(line) or covered(line):
                continue
            location = index + 1 if document.kind == "pdf" else index
            lines.append({"location": location, "text": line})
            if len(lines) >= MAX_UNMATCHED:
                return lines
    return lines


def _has_text(document: Document) -> bool:
    """False for a scan: too little text to check anything against."""
    characters = sum(len(unit.strip()) for unit in document.units)
    return (
        characters >= 20 * max(1, len(document.units)) if document.kind == "pdf" else characters > 0
    )


def read_questionnaire(content: bytes, filename: str, ask: AskModel | None = None) -> Reading:
    """The questionnaire in any document: its sections and questions with their
    codes (the shape of file_parser.parse_file), and how each question was
    checked against the document's own text."""
    document = read_document(content, filename)
    if document.kind == "text" and not document.units:
        raise InvalidRequestError("The file has no text to read")
    slices = _slices(document, content)
    model = ask or ask_openai
    try:
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CALLS) as pool:
            answers = list(pool.map(lambda one: _ask_with_retry(model, document.kind, one), slices))
    except InvalidRequestError:
        raise
    except Exception as error:
        raise InvalidRequestError(
            "The AI could not read the document. Please try again in a moment."
        ) from error

    found = _merge(document, slices, answers)
    if not found:
        raise InvalidRequestError("No question was found in the document")

    checkable = _has_text(document)
    checker = Checker(document)
    sections: list[Section] = []
    checks: list[Check] = []
    texts: list[str] = []
    for order, section in enumerate(found):
        questions = []
        for rank, question in enumerate(section["questions"]):
            questions.append(
                {
                    "question_text": question["text"],
                    "order_index": rank,
                    "reference": question["ref"],
                }
            )
            texts.append(question["text"])
            if checkable:
                checks.append(checker.check(question["text"], question["location"]))
            else:
                checks.append(Check(question["location"], "unchecked"))
        sections.append(
            {
                "title": section["title"][:255],
                "description": None,
                "order_index": order,
                "questions": questions,
            }
        )
    assign_codes(sections)
    unmatched = _unmatched_lines(document, texts) if checkable else []
    logger.info(
        "Questionnaire read by the AI: %s questions in %s sections from %s slices",
        len(checks),
        len(sections),
        len(slices),
    )
    return Reading(document=document, sections=sections, checks=checks, unmatched=unmatched)
