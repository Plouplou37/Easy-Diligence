"""The AI import: reading a questionnaire from any document, checking the
questions found against the document's text, and the review page's data.

The model is never called: a fake answers in its place, from the slice it is
given, the way the real one would (Structured Outputs).
"""

import re
from io import BytesIO

import docx
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.core.exceptions import InvalidRequestError
from app.engine.errors import ResponseError
from app.engine.openai_client import OpenAIProcessor
from app.models.dd_type_source import DDTypeSource
from app.models.dd_types import DDType
from app.models.questions import DDQuestion
from app.services import questionnaire_reader
from app.services.questionnaire_reader import read_document, read_questionnaire

TEXT = """Operational due diligence questionnaire
Please answer every question.
1. Fund identity
1.1 When was the fund launched?
1.2 Who is the depositary of the fund?
2. Team
2.1 How many people work in the investment team?
2.2 Who approves new investments?
"""


def _blocks_in(content):
    """The block numbers and texts a text slice carries: '[3] text'."""
    text = next(part["text"] for part in content if part["type"] == "input_text")
    return {int(n): line for n, line in re.findall(r"^\[(\d+)\] (.*)$", text, re.M)}


def fake_model(answer_for):
    """A stand-in for the model: answer_for(content) -> the parsed answer."""
    calls = []

    def ask(instructions, content):
        calls.append((instructions, content))
        return answer_for(content)

    ask.calls = calls
    return ask


def _q(text, ref=None, location=None):
    return {"text": text, "ref": ref, "location": location}


def _section(title, questions, continues=False):
    return {"title": title, "continues_previous": continues, "questions": questions}


# --- Text documents -----------------------------------------------------------------


def test_a_text_questionnaire_is_read_checked_and_coded():
    def answer(content):
        return {
            "sections": [
                _section(
                    "Fund identity",
                    [
                        _q("When was the fund launched?", "1.1", 3),
                        # rephrased by the model: not word for word, nearly
                        _q("Who is the depositary of this fund?", "1.2", 4),
                    ],
                ),
                _section(
                    "Team",
                    [
                        _q("How many people work in the investment team?", "2.1", 6),
                        # invented by the model: nowhere in the document
                        _q("What is the fund's leverage policy?", None, 6),
                    ],
                ),
            ]
        }

    ask = fake_model(answer)
    reading = read_questionnaire(TEXT.encode(), "odd.txt", ask=ask)

    assert reading.document.kind == "text"
    assert [s["title"] for s in reading.sections] == ["Fund identity", "Team"]
    codes = [[q["question_code"] for q in s["questions"]] for s in reading.sections]
    assert codes == [["1.1", "1.2"], ["2.1", "B.01"]]
    assert [(c.location, c.match) for c in reading.checks] == [
        (3, "exact"),
        (4, "close"),
        (6, "exact"),
        (6, "missing"),
    ]
    # the question the model left out is listed for the reviewer
    assert [line["text"] for line in reading.unmatched] == ["2.2 Who approves new investments?"]
    review = reading.review
    assert (review.questions, review.exact, review.close, review.missing) == (4, 2, 1, 1)
    assert review.possibly_missed == 1
    assert "square brackets" in ask.calls[0][0]  # text slices are located by block


def test_a_section_cut_by_a_slice_boundary_is_joined(monkeypatch):
    monkeypatch.setattr(questionnaire_reader, "SLICE_CHARS", 60)

    def answer(content):
        blocks = _blocks_in(content)
        sections = []
        for number, line in blocks.items():
            if line.startswith(("1.", "2.")) and line.endswith("?"):
                if not sections:
                    sections.append(_section("", [], continues=True))
                sections[-1]["questions"].append(_q(line.split(" ", 1)[1], None, number))
            elif re.match(r"^\d\. ", line):
                sections.append(_section(line[3:], []))
        return {"sections": sections}

    ask = fake_model(answer)
    reading = read_questionnaire(TEXT.encode(), "odd.txt", ask=ask)

    assert len(ask.calls) > 2  # several slices
    assert [s["title"] for s in reading.sections] == ["Fund identity", "Team"]
    assert [len(s["questions"]) for s in reading.sections] == [2, 2]
    assert all(check.match == "exact" for check in reading.checks)


def test_a_word_document_is_read_in_order_tables_included():
    document = docx.Document()
    document.add_heading("Fund identity", level=1)
    document.add_paragraph("When was the fund launched?")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Question"
    table.cell(0, 1).text = "Answer"
    table.cell(1, 0).text = "Who is the depositary?"
    document.add_paragraph("Thank you.")
    buffer = BytesIO()
    document.save(buffer)

    read = read_document(buffer.getvalue(), "odd.docx")
    assert read.kind == "text"
    assert read.units == [
        "Fund identity",
        "When was the fund launched?",
        "Question | Answer",
        "Who is the depositary?",
        "Thank you.",
    ]


# --- PDF ----------------------------------------------------------------------------


def _pdf(pages):
    """A PDF with one line of text per entry of each page ([] for a blank page)."""
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    for lines in pages:
        y = 800
        for line in lines:
            pdf.drawString(72, y, line)
            y -= 20
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_a_pdf_is_read_by_slices_of_pages(monkeypatch):
    monkeypatch.setattr(questionnaire_reader, "PAGES_PER_CALL", 1)
    content = _pdf(
        [
            ["Fund identity", "When was the fund launched for investors?"],
            ["Who is the depositary of the fund?"],
            ["Team", "How many people work in the team?"],
        ]
    )

    def answer(parts):
        pages = re.search(r"pages (\d+) to", parts[1]["text"]).group(1)
        return {
            "1": {
                "sections": [
                    _section(
                        "Fund identity", [_q("When was the fund launched for investors?", None, 1)]
                    )
                ]
            },
            "2": {
                "sections": [
                    _section(
                        "", [_q("Who is the depositary of the fund?", None, 1)], continues=True
                    )
                ]
            },
            "3": {
                "sections": [_section("Team", [_q("How many people work in the team?", None, 1)])]
            },
        }[pages]

    ask = fake_model(answer)
    reading = read_questionnaire(content, "odd.pdf", ask=ask)

    assert len(ask.calls) == 3
    assert ask.calls[0][1][0]["file_data"].startswith("data:application/pdf;base64,")
    assert reading.document.page_count == 3
    assert [len(s["questions"]) for s in reading.sections] == [2, 1]
    # the page the model gives within its slice becomes the page of the document
    assert [(c.location, c.match) for c in reading.checks] == [
        (1, "exact"),
        (2, "exact"),
        (3, "exact"),
    ]


def test_a_scanned_pdf_cannot_be_checked():
    content = _pdf([[], []])  # pages without a text layer

    reading = read_questionnaire(
        content,
        "scan.pdf",
        ask=fake_model(
            lambda parts: {"sections": [_section("General", [_q("Fund name?", None, 2)])]}
        ),
    )
    assert [(c.location, c.match) for c in reading.checks] == [(2, "unchecked")]
    assert reading.unmatched == []


# --- Failures -----------------------------------------------------------------------


def test_refusals():
    with pytest.raises(InvalidRequestError, match="Unsupported file format"):
        read_document(b"x", "odd.exe")
    with pytest.raises(InvalidRequestError, match="could not be read"):
        read_document(b"not a pdf", "odd.pdf")
    with pytest.raises(InvalidRequestError, match="No question"):
        read_questionnaire(TEXT.encode(), "odd.txt", ask=fake_model(lambda c: {"sections": []}))


def test_the_model_is_asked_twice_then_the_import_fails():
    def broken(instructions, content):
        broken.calls += 1
        raise RuntimeError("timeout")

    broken.calls = 0
    with pytest.raises(InvalidRequestError, match="could not read the document"):
        read_questionnaire(TEXT.encode(), "odd.txt", ask=broken)
    assert broken.calls == 2


def test_generate_structured_sends_a_strict_schema_and_parses_the_answer():
    sent = {}

    class Response:
        def __init__(self, body):
            self.body = body

        def model_dump(self):
            return self.body

    class Responses:
        body = {"status": "completed", "output_text": '{"sections": []}'}

        def create(self, **params):
            sent.update(params)
            return Response(self.body)

    class Client:
        responses = Responses()

    processor = OpenAIProcessor()
    processor.client = Client()
    schema = questionnaire_reader.SCHEMA
    assert processor.generate_structured("Read it", [], "questionnaire", schema, 100) == {
        "sections": []
    }
    assert sent["text"]["format"] == {
        "type": "json_schema",
        "name": "questionnaire",
        "schema": schema,
        "strict": True,
    }

    Responses.body = {"status": "incomplete", "output_text": ""}
    with pytest.raises(ResponseError):
        processor.generate_structured("Read it", [], "questionnaire", schema, 100)


# --- Through the API ----------------------------------------------------------------


def _answer_for_text(content):
    return {
        "sections": [
            _section(
                "Fund identity",
                [
                    _q("When was the fund launched?", "1.1", 3),
                    _q("Who is the depositary of the fund?", "1.2", 4),
                ],
            ),
            _section("Team", [_q("How many people work in the investment team?", "2.1", 6)]),
        ]
    }


@pytest.fixture
def fake_openai(monkeypatch):
    ask = fake_model(_answer_for_text)
    monkeypatch.setattr(questionnaire_reader, "ask_openai", ask)
    return ask


def _import_ai(client, headers, code="EXT_ODD", filename="odd.txt", content=TEXT.encode()):
    return client.post(
        "/api/dd-types/import-ai",
        data={"code": code, "name": "External ODD"},
        files={"file": (filename, content, "text/plain")},
        headers=headers,
    )


def test_the_ai_import_creates_a_draft_with_its_document(
    db, client, analyst, auth_headers, fake_openai
):
    headers = auth_headers(analyst)
    response = _import_ai(client, headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_validated"] is False
    assert body["has_source"] is True
    assert body["review"] == {
        "questions": 3,
        "exact": 3,
        "close": 0,
        "missing": 0,
        "unchecked": 0,
        "possibly_missed": 1,
    }

    questions = db.query(DDQuestion).order_by(DDQuestion.id).all()
    assert [q.question_code for q in questions] == ["1.1", "1.2", "2.1"]

    source = client.get("/api/dd-types/EXT_ODD/source", headers=headers)
    assert source.status_code == 200, source.text
    data = source.json()
    assert data["kind"] == "text" and data["filename"] == "odd.txt"
    assert data["blocks"][3] == "1.1 When was the fund launched?"
    links = {link["question_id"]: (link["location"], link["match"]) for link in data["links"]}
    assert links == {
        questions[0].id: (3, "exact"),
        questions[1].id: (4, "exact"),
        questions[2].id: (6, "exact"),
    }
    assert data["unmatched"] == [{"location": 7, "text": "2.2 Who approves new investments?"}]

    file = client.get("/api/dd-types/EXT_ODD/source/file", headers=headers)
    assert file.status_code == 200
    assert file.content == TEXT.encode()
    assert file.headers["content-type"].startswith("text/plain")
    assert file.headers["content-disposition"].startswith("attachment;")

    listed = client.get("/api/dd-types/", params={"active_only": False}, headers=headers).json()
    assert [d["has_source"] for d in listed if d["code"] == "EXT_ODD"] == [True]


def test_the_document_is_private_like_its_dd_type(
    client, analyst, make_user, auth_headers, fake_openai
):
    _import_ai(client, auth_headers(analyst))
    someone_else = auth_headers(make_user())
    assert client.get("/api/dd-types/EXT_ODD/source", headers=someone_else).status_code == 404
    assert client.get("/api/dd-types/EXT_ODD/source/file", headers=someone_else).status_code == 404


def test_a_dd_type_without_document(client, analyst, auth_headers, make_dd_type):
    dd_type = make_dd_type(analyst)
    headers = auth_headers(analyst)
    response = client.get(f"/api/dd-types/{dd_type.code}/source", headers=headers)
    assert response.status_code == 404
    assert (
        client.get(f"/api/dd-types/{dd_type.code}", headers=headers).json()["has_source"] is False
    )


def test_ai_import_refusals(client, analyst, auth_headers, fake_openai):
    headers = auth_headers(analyst)
    assert _import_ai(client, headers, filename="odd.json").status_code == 400  # not an AI format
    assert _import_ai(client, headers).status_code == 200
    assert _import_ai(client, headers).status_code == 400  # code taken


def test_deleting_the_dd_type_deletes_its_document(db, client, analyst, auth_headers, fake_openai):
    headers = auth_headers(analyst)
    _import_ai(client, headers)
    assert client.delete("/api/dd-types/EXT_ODD", headers=headers).status_code in (200, 204)
    db.expire_all()
    assert db.query(DDType).filter(DDType.code == "EXT_ODD").first() is None
    assert db.query(DDTypeSource).count() == 0
