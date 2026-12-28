"""Leftover chatbot text: exact quotes, locations, and few false alarms."""
import pytest

from refchecker.watermark import chatbot_traces as ct


def _kinds(text):
    return [(i["kind"], i["level"]) for i in ct.find_traces(text)[0]]


@pytest.mark.parametrize("text,kind", [
    ("Rates fell :contentReference[oaicite:3]{index=3} in 2021.", "token"),
    ("Rates fell citeturn0search4 in 2021.", "token"),
    ("Rates fell turn2view0 in 2021.", "token"),
    ("Rates fell \u301012\u2020source\u3011 in 2021.", "token"),
    ("Roe J. https://example.org/a?utm_source=chatgpt.com Accessed.", "link"),
    ("Roe J. https://example.org/a?id=1&utm_source=openai", "link"),
    ("Roe J. https://example.org/long/path?utm_source=chatgpt.\ncom Accessed.", "link"),
    ("In summary, as an AI language model, I don't have access to patient data.", "phrase"),
    ("I\u2019m very sorry, but I don\u2019t have access to real-time information, as I am an AI language model.", "phrase"),
    ("As of my last knowledge update in 2021, no trial existed.", "phrase"),
    ("Certainly, here is a possible introduction for your topic: Lithium", "phrase"),
    ("The effect was small. Regenerate response The next", "phrase"),
    ("As an AI\nlanguage model, I cannot confirm this.", "phrase"),
])
def test_strong_traces_are_found(text, kind):
    items, _ = ct.find_traces(text)
    assert items and items[0]["kind"] == kind and items[0]["level"] == "strong"
    assert ct.check_document(text)["status"] == "found"


@pytest.mark.parametrize("text", [
    "[Insert your findings here]", "[Your University]", "url = INSERT_SOURCE_URL_30",
    "Would you like me to expand this section?",
])
def test_weaker_traces_are_marked_worth_a_look(text):
    result = ct.check_document(text)
    assert result["status"] == "check" and result["items"][0]["level"] == "check"
    assert "can have another cause" in "\n".join(ct.describe_lines(result))


@pytest.mark.parametrize("text", [
    # Papers about chatbots, journal conventions and ordinary prose.
    "As an AI language model, ChatGPT can draft summaries.",
    "An AI language model was used to polish the English of this manuscript.",
    "Participants saw \u201cAs an AI language model, I cannot give medical advice\u201d on screen.",
    'The reply began "Certainly, here is a summary" in most cases.',
    "The tool left the code \u201coaicite:1\u201d in the text.",
    "[Insert Figure 1 about here]", "[Insert Table 2 here]", "[insert supplementary figure]",
    "Roe J. https://example.org/a?utm_source=newsletter",
    "Data from https://chatgpt.com were not used.",
    "Patients turn 90 degrees; turn2 and search0 are variables.",
    "Certainly, the effect here is an artefact.",
    "We regenerate response curves for each dose.",
    "Of course, there is a limit.",
    "References [1], [2: 14] and [web page] were read.",
    "I am an academic radiologist. As an author, I am responsible.",
])
def test_ordinary_text_is_not_flagged(text):
    assert ct.find_traces(text)[0] == []


def test_quoted_wording_is_counted_but_not_reported():
    result = ct.check_document("It said \u201cAs an AI language model, I cannot help\u201d twice.")
    assert result["status"] == "none" and result["quoted_skipped"] == 1
    assert "1 more in quotation marks, not counted." in "\n".join(ct.describe_lines(result))


def test_quote_and_line_are_exact():
    text = "Title line\n\nFirst sentence. Rates fell oaicite:2 in 2021. Last sentence."
    item = ct.find_traces(text)[0][0]
    assert item["match"] == "oaicite:2" and item["line"] == 3
    assert item["quote"] == "Rates fell oaicite:2 in 2021."


def test_no_text_is_not_checkable_and_none_is_not_reassurance():
    assert ct.check_document("")["status"] == "not_checkable"
    lines = "\n".join(ct.describe_lines(ct.check_document("Plain words only.")))
    assert "none found in 3 words" in lines and "Finding none means nothing" in lines


def _pdf(tmp_path, pages, link=None):
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for body in pages:
        doc.new_page().insert_textbox(fitz.Rect(50, 50, 550, 750), body)
    if link:
        doc[link[0]].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(50, 50, 90, 70), "uri": link[1]})
    path = tmp_path / "doc.pdf"
    doc.save(path)
    return str(path)


def test_pdf_traces_carry_the_page_and_hidden_link_addresses(tmp_path):
    pages = ["Intro text.", "Rates fell oaicite:2 in 2021.", "References: Roe J, a study."]
    path = _pdf(tmp_path, pages, link=(2, "https://example.org/a?utm_source=chatgpt.com"))
    result = ct.check_document("\n".join(pages), path)
    assert [(i["kind"], i["page"]) for i in result["items"]] == [("token", 2), ("link", 3)]
    assert result["items"][1]["hidden_link"] is True
    text = "\n".join(ct.describe_lines(result))
    assert "page 2: \"" in text and "page 3 (link address, not printed)" in text


def test_a_printed_link_is_not_reported_twice(tmp_path):
    url = "https://example.org/a?utm_source=chatgpt.com"
    path = _pdf(tmp_path, [f"Roe J. {url}"], link=(0, url))
    result = ct.check_document(f"Roe J. {url}", path)
    assert result["total"] == 1 and result["items"][0]["page"] == 1


def test_example_answers_in_a_paper_about_chatbots_are_only_worth_a_look():
    phrase = "As an AI language model, I cannot give medical advice."
    about = "We compared how two chatbots and ChatGPT answer patients. " * 10
    result = ct.check_document(about + phrase)
    assert result["status"] == "check" and "printed examples" in result["note"]
    assert ct.check_document("We measured vessel diameter twice. " * 10 + phrase)["status"] == "found"
    # A copied citation code has no such excuse.
    assert ct.check_document(about + "Rates fell oaicite:2 in 2021.")["status"] == "found"



def test_what_people_say_in_interviews_is_not_strong_evidence():
    said = ("Participant 4: I don't have access to the internet at home. "
            "Participant 5: I do not have access to real-time buses. "
            "Participant 6: Sure, here is the form I was given.")
    traces, _ = ct.find_traces(said)
    assert [t["level"] for t in traces] == ["check"]


def test_a_note_to_self_is_only_worth_a_look():
    traces, _ = ct.find_traces("Widgets are common [cite: 12, 14].")
    assert [t["level"] for t in traces] == ["check"]


def test_a_long_text_full_of_codes_is_searched_in_seconds():
    import time
    started = time.monotonic()
    found, _skipped = ct.find_traces('word turn0search1\n' * 100_000)
    assert len(found) == 100_000 and [found[0]['line'], found[-1]['line']] == [1, 100_000]
    assert time.monotonic() - started < 20


@pytest.mark.parametrize("text", [
    # Interviews are printed without quotation marks.
    "Nurse 4: I don't have access to real-time data when I am on the ward.",
    "Participant: I cannot access patient-specific information from home.",
    "As of my last training, nobody had told us about sepsis bundles.",
    "The registry held 40 entries as of my last update in March.",
])
def test_what_people_also_say_is_only_worth_a_look(text):
    assert ct.check_document(text)["status"] == "check"


@pytest.mark.parametrize("text", [
    "I am a large language model researcher.", "I am an artificial intelligence model developer at a fictional firm.",
])
def test_a_profession_is_not_a_trace(text):
    assert ct.find_traces(text)[0] == []


def test_the_note_does_not_overrule_the_doubt_on_a_weak_trace():
    note = ct.check_document("[Insert your findings here]")["note"]
    assert "shows that this spot was copied" not in note and "can have another cause" in note
