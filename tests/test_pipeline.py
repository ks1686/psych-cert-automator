"""Pipeline: offered CE types filter Qualtrics generation."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

from src.generator.templates import resolve_template_key
from src.models.certificate import EligibilityStatus
from src.pipeline import run_pipeline

from tests.synthetic import at, seg, write_qualtrics, write_zoom

_FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_ce_types_filter_rejects_unoffered_apa(tmp_path: Path) -> None:
    result = run_pipeline(
        zoom_path=str(_FIXTURES / "sample_zoom.xlsx"),
        qualtrics_path=str(_FIXTURES / "sample_qualtrics.xlsx"),
        title="Ethics Training",
        training_date=date(2026, 3, 20),
        instructor="Dr. Jane Smith",
        ce_credits=3,
        ce_types=["NASP"],
        start_time=time(8, 47),
        end_time=time(12, 11),
        output_dir=str(tmp_path),
    )
    assert result.errors == []
    rejected = [
        entry
        for entry in result.ineligible
        if entry.status == EligibilityStatus.CE_TYPE_NOT_OFFERED
    ]
    assert rejected
    assert all("not offered" in entry.reason.lower() for entry in rejected)
    assert all(str(cert.ce_type).upper().find("APA") == -1 for cert in result.eligible)


def test_unknown_qualtrics_type_still_gets_attendance(tmp_path: Path) -> None:
    result = run_pipeline(
        zoom_path=str(_FIXTURES / "sample_zoom.xlsx"),
        qualtrics_path=str(_FIXTURES / "sample_qualtrics.xlsx"),
        title="Ethics Training",
        training_date=date(2026, 3, 20),
        instructor="Dr. Jane Smith",
        ce_credits=3,
        ce_types=["APA", "NASP", "NY", "NBCC"],
        start_time=time(8, 47),
        end_time=time(12, 11),
        output_dir=str(tmp_path),
    )
    assert result.errors == []
    not_offered = [
        entry
        for entry in result.ineligible
        if entry.status == EligibilityStatus.CE_TYPE_NOT_OFFERED
    ]
    assert not_offered == []


def test_certificate_of_attendance_is_issued_only_when_offered(tmp_path: Path) -> None:
    zoom = write_zoom(
        tmp_path / "zoom.xlsx",
        [seg("Ada Example", "ada@example.test", at(9, 0), at(12, 0))],
    )
    qualtrics = write_qualtrics(
        tmp_path / "qualtrics.xlsx",
        [("Ada Example", "ada@example.test", "Certificate of Attendance", None)],
    )
    shared = {
        "zoom_path": str(zoom),
        "qualtrics_path": str(qualtrics),
        "title": "Ethics Training",
        "training_date": date(2026, 11, 2),
        "instructor": "Dr. Jane Smith",
        "ce_credits": 3,
        "start_time": time(9, 0),
        "end_time": time(12, 0),
    }
    withheld = run_pipeline(
        **shared,
        ce_types=["APA"],
        output_dir=str(tmp_path / "off"),
    )
    assert withheld.eligible == []
    assert withheld.ineligible[0].status is EligibilityStatus.CE_TYPE_NOT_OFFERED

    issued = run_pipeline(
        **shared,
        ce_types=["Attendance"],
        output_dir=str(tmp_path / "on"),
    )
    assert issued.errors == []
    assert len(issued.eligible) == 1
    assert resolve_template_key(str(issued.eligible[0].ce_type)) == "attendance"
    assert issued.generated_paths
    generated = Path(issued.generated_paths[0])
    assert generated.stem == "Example CE Certificate - Smith 11.2.26 COA"
    assert generated.suffix.lower() in {".pdf", ".docx"}


def _unique_users_csv(path: Path, rows: list[tuple[str, int]]) -> None:
    lines = ["Name (original name),Total duration (minutes),Guest"]
    lines.extend(f"{name},{minutes},No" for name, minutes in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_unique_users_total_uses_the_entered_session(tmp_path: Path) -> None:
    """A file with no meeting clock is judged from the workshop date and times."""
    zoom = tmp_path / "zoom.csv"
    _unique_users_csv(zoom, [("Ada Example", 170)])
    qualtrics = write_qualtrics(
        tmp_path / "qualtrics.xlsx",
        [("Ada Example", "ada@example.test", "Psychologist (APA)", None)],
    )
    result = run_pipeline(
        zoom_path=str(zoom),
        qualtrics_path=str(qualtrics),
        title="Ethics Training",
        training_date=date(2026, 11, 2),
        instructor="Dr. Jane Smith",
        ce_credits=3,
        ce_types=["APA"],
        start_time=time(9, 0),
        end_time=time(12, 0),
        output_dir=str(tmp_path / "out"),
    )
    assert result.errors == []
    assert len(result.eligible) == 1
    assert result.ineligible == []


def test_repeated_unique_user_name_is_not_certified_from_one_row(tmp_path: Path) -> None:
    """Two rows with one display name are not added, and neither total is assumed."""
    zoom = tmp_path / "zoom.csv"
    _unique_users_csv(zoom, [("Ada Example", 40), ("Ada Example", 180)])
    qualtrics = write_qualtrics(
        tmp_path / "qualtrics.xlsx",
        [("Ada Example", "ada@example.test", "Psychologist (APA)", None)],
    )
    common = {
        "zoom_path": str(zoom),
        "qualtrics_path": str(qualtrics),
        "title": "Ethics Training",
        "training_date": date(2026, 11, 2),
        "instructor": "Dr. Jane Smith",
        "ce_credits": 3,
        "ce_types": ["APA"],
        "start_time": time(9, 0),
        "end_time": time(12, 0),
    }
    withheld = run_pipeline(**common, output_dir=str(tmp_path / "off"))
    assert withheld.eligible == []
    assert withheld.ineligible[0].status is EligibilityStatus.NAME_MATCH_AMBIGUOUS
    assert "not combined" in withheld.ineligible[0].reason

    picked = run_pipeline(
        **common,
        overrides={"Ada Example": "Ada Example (180 min)"},
        output_dir=str(tmp_path / "on"),
    )
    assert picked.errors == []
    assert len(picked.eligible) == 1
    assert picked.ineligible == []
