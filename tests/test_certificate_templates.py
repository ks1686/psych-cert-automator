"""Tests for Word-template certificate mapping and filename conventions."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from zipfile import ZipFile

from lxml import etree
from src.generator.certificate import CertificateRenderOptions, generate_certificate
from src.generator.templates import (
    TemplateRenderContext,
    _replace_in_xml,
    build_replacements,
    fill_template,
    format_training_date,
    resolve_template_key,
    template_path_for,
)
from src.models.certificate import CertificateOutput, allocate_unique_basenames
from src.models.training import CEType

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NSMAP = {"w": _W_NS}


def _leaf_paragraph_texts(docx: Path) -> list[str]:
    """Return concatenated text of paragraphs that do not wrap nested paragraphs."""
    with ZipFile(docx) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    texts: list[str] = []
    for paragraph in root.xpath(".//w:p", namespaces=_NSMAP):
        nested = paragraph.xpath("./descendant::w:p", namespaces=_NSMAP)
        if nested:
            continue
        full = "".join(
            node.text or ""
            for node in paragraph.xpath(".//w:t", namespaces=_NSMAP)
        )
        if full.strip():
            texts.append(full)
    return texts


def test_resolve_template_key_maps_known_types() -> None:
    assert resolve_template_key("Psychologist (APA)") == "apa"
    assert resolve_template_key("APA") == "apa"
    assert resolve_template_key("Psychologist (New York)") == "ny"
    assert resolve_template_key("NY") == "ny"
    assert resolve_template_key("NASP") == "nasp"
    assert resolve_template_key("NBCC") == "nbcc"
    assert resolve_template_key("Counselor") == "nbcc"
    assert resolve_template_key("Counselor (NBCC)") == "nbcc"
    assert resolve_template_key("BCBA") == "attendance"
    assert resolve_template_key("Something Else") == "attendance"


def test_template_files_exist() -> None:
    for ce in ("APA", "NY", "NASP", "NBCC", "Other"):
        path = template_path_for(ce)
        assert path.is_file()
        assert path.suffix == ".docx"


def test_output_filename_pattern() -> None:
    out = CertificateOutput(
        full_name="Jessica Benas",
        ce_type=CEType("APA"),
        ce_credits=3,
        training_title="Ethics",
        training_date=date(2026, 3, 20),
        instructor_name="Dr. Jane Smith",
        license_number=None,
        issue_date=date(2026, 3, 21),
    )
    assert out.output_basename == "Benas CE Certificate - Smith 3.20.26"
    assert out.output_filename == "Benas CE Certificate - Smith 3.20.26.pdf"


def test_output_filename_labels_every_certificate_type() -> None:
    """Jessica Benas: last name, instructor, date, then the type label.

    APA has no label. The same person requesting two types keeps one last
    name and is distinguished by the label.
    """
    shared = {
        "ce_credits": 3,
        "training_title": "Ethics",
        "training_date": date(2026, 10, 26),
        "instructor_name": "Dr. Jane Smith",
        "license_number": None,
        "issue_date": date(2026, 10, 27),
        "full_name": "Robert Zambrano",
    }
    expected = {
        "APA": "Zambrano CE Certificate - Smith 10.26.26",
        "Psychologist (New York)": "Zambrano CE Certificate - Smith 10.26.26 NY",
        "NASP": "Zambrano CE Certificate - Smith 10.26.26 NASP",
        "Counselor (NBCC)": "Zambrano CE Certificate - Smith 10.26.26 NBCC",
        "Certificate of Attendance": "Zambrano CE Certificate - Smith 10.26.26 COA",
    }
    for ce_type, stem in expected.items():
        out = CertificateOutput(ce_type=CEType(ce_type), **shared)
        assert out.output_basename == stem


def test_output_filename_sanitizes_at_sign() -> None:
    out = CertificateOutput(
        full_name="Pat O@Brien",
        ce_type=CEType("APA"),
        ce_credits=1,
        training_title="T",
        training_date=date(2026, 1, 2),
        instructor_name="Alex",
        license_number=None,
        issue_date=date(2026, 1, 2),
    )
    assert "@" not in out.output_filename
    assert out.output_basename.startswith("O_Brien CE Certificate -")
    assert out.output_basename.endswith("1.2.26")
    assert "1_2_26" not in out.output_basename


def test_allocate_unique_basenames_disambiguates_same_last_name() -> None:
    shared = {
        "ce_credits": 3,
        "training_title": "T",
        "training_date": date(2026, 3, 20),
        "instructor_name": "Dr. Jane Smith",
        "license_number": None,
        "issue_date": date(2026, 3, 21),
    }
    outputs = [
        CertificateOutput(full_name="Alice Jones", ce_type=CEType("APA"), **shared),
        CertificateOutput(full_name="Bob Jones", ce_type=CEType("APA"), **shared),
        CertificateOutput(full_name="Alice Jones", ce_type=CEType("NASP"), **shared),
    ]
    stems = allocate_unique_basenames(outputs)
    assert len(stems) == len(set(stems))
    assert stems[0] == "Jones CE Certificate - Smith 3.20.26"
    assert stems[1] == "Jones Bob CE Certificate - Smith 3.20.26"
    assert stems[2] == "Jones CE Certificate - Smith 3.20.26 NASP"


def test_allocate_unique_basenames_identical_full_names() -> None:
    shared = {
        "ce_type": CEType("APA"),
        "ce_credits": 3,
        "training_title": "T",
        "training_date": date(2026, 3, 20),
        "instructor_name": "Dr. Pat Lee",
        "license_number": None,
        "issue_date": date(2026, 3, 21),
    }
    outputs = [
        CertificateOutput(full_name="Sam Sam", **shared),
        CertificateOutput(full_name="Sam Sam", **shared),
    ]
    stems = allocate_unique_basenames(outputs)
    assert stems[0] != stems[1]
    assert stems[0] == "Sam CE Certificate - Lee 3.20.26"


def test_format_training_date_range() -> None:
    assert format_training_date(date(2026, 3, 18), date(2026, 3, 20)) == (
        "March 18–20, 2026"
    )
    assert format_training_date(date(2026, 3, 20)) == "March 20, 2026"


def test_generate_certificate_writes_filled_docx(tmp_path: Path) -> None:
    out = CertificateOutput(
        full_name="Jamie Example",
        ce_type=CEType("Psychologist (APA)"),
        ce_credits=3,
        training_title="Sample Training",
        training_date=date(2026, 3, 20),
        instructor_name="Dr. Pat Instructor",
        license_number=None,
        issue_date=date(2026, 3, 21),
    )
    path = Path(
        generate_certificate(
            out,
            str(tmp_path),
            options=CertificateRenderOptions(is_virtual=True),
        )
    )
    assert path.exists()
    # Soft-fail may leave .docx when PDF tools are missing.
    assert path.suffix.lower() in {".pdf", ".docx"}
    if path.suffix.lower() == ".pdf":
        leftover = path.with_suffix(".docx")
        assert not leftover.exists()
        return
    with ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "Jamie Example" in xml
    assert "Sample Training" in xml
    assert ">NAME<" not in xml


def test_replace_does_not_merge_nested_textbox_into_parent_run() -> None:
    raw = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p>"
        b"<w:r><w:t>Letterhead</w:t></w:r>"
        b"<w:r><w:drawing><w:txbxContent>"
        b"<w:p><w:r><w:t>NAME</w:t></w:r></w:p>"
        b"</w:txbxContent></w:drawing></w:r>"
        b"</w:p></w:body></w:document>"
    )
    updated = etree.fromstring(_replace_in_xml(raw, [("NAME", "Sasan Haghani")]))
    parent, nested = updated.xpath(".//w:p", namespaces=_NSMAP)
    parent_text = "".join(parent.xpath("./w:r/w:t/text()", namespaces=_NSMAP))
    nested_text = "".join(nested.xpath(".//w:t/text()", namespaces=_NSMAP))
    assert parent_text == "Letterhead"
    assert nested_text == "Sasan Haghani"


def test_replace_only_updates_placeholder_run() -> None:
    raw = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p>"
        b"<w:r><w:t>This is to certify that </w:t></w:r>"
        b'<w:r><w:rPr><w:b/><w:u w:val="single"/></w:rPr><w:t>NAME</w:t></w:r>'
        b"<w:r><w:t> has attended </w:t></w:r>"
        b"<w:r><w:rPr><w:b/></w:rPr><w:t>Rutgers.</w:t></w:r>"
        b"</w:p></w:body></w:document>"
    )
    updated = etree.fromstring(_replace_in_xml(raw, [("NAME", "Sasan Haghani")]))
    runs = updated.xpath(".//w:r", namespaces=_NSMAP)
    texts = ["".join(run.xpath(".//w:t/text()", namespaces=_NSMAP)) for run in runs]
    assert texts == [
        "This is to certify that ",
        "Sasan Haghani",
        " has attended ",
        "Rutgers.",
    ]
    name_rpr = runs[1].find(f"{{{_W_NS}}}rPr")
    assert name_rpr is not None
    assert name_rpr.find(f"{{{_W_NS}}}b") is not None
    school_rpr = runs[3].find(f"{{{_W_NS}}}rPr")
    assert school_rpr is not None
    assert school_rpr.find(f"{{{_W_NS}}}b") is not None


def test_fill_apa_keeps_name_in_template_textbox(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    fill_template(
        template_path_for("APA"),
        dest,
        {
            "NAME": "Sasan Haghani",
            "TITLE": "Ethics in School Psychology",
            "COMPLETION DATE:": "COMPLETION DATE: March 20, 2026",
            "CE CREDITS:": "CE CREDITS: 3",
            "LOCATION: Virtual Event": "LOCATION: Virtual Event",
            "FORMAT: Live Webinar": "FORMAT: Live Webinar",
        },
    )
    drawing_ns = {
        **_NSMAP,
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    }
    with ZipFile(dest) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    anchored = [
        "".join(node.text or "" for node in anchor.xpath(".//w:t", namespaces=_NSMAP)).strip()
        for anchor in root.xpath(".//wp:anchor", namespaces=drawing_ns)
    ]
    assert "Sasan Haghani" in anchored
    leaves = _leaf_paragraph_texts(dest)
    assert "152 Frelinghuysen Road" in {text.strip() for text in leaves}
    assert "This is to certify that" in {text.strip() for text in leaves}


def test_fill_nasp_preserves_inline_bold_and_strips_highlight(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    ctx = TemplateRenderContext(
        full_name="Sasan Haghani",
        training_title="Ethics in School Psychology",
        instructor_name="Dr. Jane Smith",
        ce_credits=3,
        license_number=None,
        date_display="March 20, 2026",
        time_display="9:00 AM – 12:00 PM",
        is_virtual=True,
        location=None,
    )
    fill_template(template_path_for("NASP"), dest, build_replacements("nasp", ctx))
    with ZipFile(dest) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    w_b = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}b"
    w_u = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}u"
    w_rpr = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rPr"
    name_bold_underline = False
    school_bold = False
    for run in root.xpath(".//w:r", namespaces=_NSMAP):
        text = "".join(run.xpath(".//w:t/text()", namespaces=_NSMAP))
        rpr = run.find(w_rpr)
        has_b = rpr is not None and rpr.find(w_b) is not None
        has_u = rpr is not None and rpr.find(w_u) is not None
        if text == "Sasan Haghani" and has_b and has_u:
            name_bold_underline = True
        if "Rutgers Graduate School of Applied and Professional Psychology." in text and has_b:
            school_bold = True
    assert name_bold_underline
    assert school_bold
    highlights = root.xpath(".//w:highlight", namespaces=_NSMAP)
    assert highlights == []


def test_fill_nbcc_writes_program_date_and_credit_hours(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    ctx = TemplateRenderContext(
        full_name="Jamie Example",
        training_title="Ethics in School Psychology",
        instructor_name="Dr. Jane Smith",
        ce_credits=3,
        license_number=None,
        date_display="March 20, 2026",
        time_display="9:00 AM – 12:00 PM",
        is_virtual=True,
        location=None,
    )
    fill_template(template_path_for("NBCC"), dest, build_replacements("nbcc", ctx))
    with ZipFile(dest) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "Jamie Example" in xml
    assert "Ethics in School Psychology" in xml
    assert "PROGRAM DATE: March 20, 2026" in xml
    assert "CE CREDIT HOURS: 3" in xml
    assert "LOCATION: Virtual Event" in xml
    assert "FORMAT: Live Webinar" in xml
    assert ">NAME<" not in xml
    assert ">TITLE<" not in xml


def test_strip_visible_hyperlink_field_text() -> None:
    raw = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p><w:r><w:t> HYPERLINK &quot;mailto:ada@example.com&quot; </w:t></w:r>"
        b"<w:r><w:t>ada@example.com</w:t></w:r></w:p></w:body></w:document>"
    )
    updated = etree.fromstring(_replace_in_xml(raw, []))
    xml = etree.tostring(updated, encoding="unicode")
    assert "HYPERLINK" not in xml
    assert "ada@example.com" in xml


def test_fill_attendance_puts_name_in_the_certify_line(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    fill_template(
        template_path_for("Certificate of Attendance"),
        dest,
        {
            "NAME": "Quinn Alvarez",
            "TITLE": "Ethics in School Psychology",
            "DATE:": "DATE: March 20, 2026",
            "TIME:": "TIME: 9:00 AM - 12:00 PM",
            "Location: Virtual Event": "Location: Virtual Event",
            "Format: Live Webinar": "Format: Live Webinar",
        },
    )
    with ZipFile(template_path_for("Certificate of Attendance")) as archive:
        media = sorted(name for name in archive.namelist() if name.startswith("word/media/"))
        document = archive.read("word/document.xml")
    assert media == ["word/media/image1.jpeg", "word/media/image2.jpeg"]
    assert document.count(b"r:embed=") == 2
    texts = _leaf_paragraph_texts(dest)
    certify = texts.index("This is to certify that")
    assert texts[certify + 1] == "Quinn Alvarez"
    assert texts[certify + 2].startswith("attended, in its entirety")
    joined = "\n".join(texts)
    assert "HYPERLINK" not in joined
    assert "jbenas@rutgers.edu" in joined
    assert "Gordon" not in joined
    assert "nj-charactered" not in joined
    assert "445-2000" in joined
    assert "445-7970" in joined


def test_ny_omits_license_label_when_number_missing(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    ctx = TemplateRenderContext(
        full_name="Renée Chloé D'Amico",
        training_title="Short Title",
        instructor_name="Dr. Amira Solano",
        ce_credits=3,
        license_number=None,
        date_display="October 6, 2026",
        time_display="9:00 AM - 12:00 PM",
        is_virtual=True,
        location=None,
    )
    fill_template(template_path_for("NY"), dest, build_replacements("ny", ctx))
    texts = _leaf_paragraph_texts(dest)
    assert "Renée Chloé D'Amico" in texts
    assert all("NY Psychology License" not in text for text in texts)


def test_ny_prints_license_between_name_and_has_attended(tmp_path: Path) -> None:
    dest = tmp_path / "filled.docx"
    ctx = TemplateRenderContext(
        full_name="Renée Chloé D'Amico",
        training_title="Short Title",
        instructor_name="Dr. Amira Solano",
        ce_credits=3,
        license_number="012345",
        date_display="October 6, 2026",
        time_display="9:00 AM - 12:00 PM",
        is_virtual=True,
        location=None,
    )
    fill_template(template_path_for("NY"), dest, build_replacements("ny", ctx))
    texts = _leaf_paragraph_texts(dest)
    name_at = texts.index("Renée Chloé D'Amico")
    assert texts[name_at + 1] == "NY Psychology License # 012345"
    assert texts[name_at + 2].startswith("has attended")
