"""Parser for Qualtrics CE request .xlsx exports.

Reads a Qualtrics survey export and produces typed ``CERequest`` objects,
auto-detecting column structure via header keyword matching. Supports
single-select, multi-select (comma-separated), and checkbox-style CE
type columns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum, auto, unique
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

from src.models.certificate import CERequest
from src.models.training import CEType
from src.parser.tabular import read_rows

# ── Column detection constants ─────────────────────────────────────────────

_CE_QUESTION_KW: tuple[str, ...] = ("type of ce credit",)
_CE_SELECTED_KW: tuple[str, ...] = ("selected choice",)
_LICENSE_KW: tuple[str, ...] = (
    "license #", "license number", "certificate #", "certificate number",
)
_NAME_KW: tuple[str, ...] = ("name (as you would like", "name on certificate")
_EMAIL_KW: tuple[str, ...] = ("preferred email",)
_SUBMITTED_HEADERS: tuple[str, ...] = ("recorded date", "recordeddate", "end date", "enddate")
"""Submission-time columns, best first (Recorded Date, then End Date)."""
_LICENSE_PROMPT_RE: re.Pattern[str] = re.compile(
    r"\([^)]*(?:license|certificate|#)[^)]*\)",
    re.IGNORECASE,
)
"""Match a parenthetical that asks for a license or certificate number.

``enter`` is not enough on its own: ``(Mentor)`` and ``(Center …)`` are real
choice text, not a license prompt. ``(please enter license #)`` still matches
because it contains ``license`` and ``#``. ``(New York)`` does not match.
"""


@unique
class _CeColKind(StrEnum):
    """Classification of a CE-related survey column."""

    SELECTION = auto()  # Main dropdown or per-type checkbox selection
    LICENSE = auto()    # Text entry for license/certificate number
    UNKNOWN = auto()    # CE-related but unrecognised format


# ── Header parsing helpers ─────────────────────────────────────────────────


def _contains(header: str, keywords: tuple[str, ...]) -> bool:
    """Check whether any *keyword* appears (case-insensitive) in *header*."""
    lower = header.lower()
    return any(kw in lower for kw in keywords)


def _extract_ce_name(header: str, kind: _CeColKind) -> str | None:
    """Extract CE type name from a license or checkbox column header.

    Header format: ``<question text> - <CE Type Name> (<prompt>) - Text``.

    The CE type name may itself contain parentheses (e.g.
    ``"Psychologist (New York)"``). For license columns we locate the
    trailing prompt parenthetical and return text between the preceding
    `` - `` separator and that prompt. For selection columns the segment
    after the last `` - `` *is* the CE type name.
    """
    text = header.strip()
    if text.endswith(" - Text"):
        text = text.removesuffix(" - Text")

    sep = text.rfind(" - ")
    if sep == -1:
        return None
    segment = text[sep + 3 :].strip()

    # For selection columns the segment may be the plain dropdown
    # (``"Selected Choice"``) or a checkbox column
    # (``"Psychologist (APA) - Selected Choice"``).  Extract the CE
    # name from the checkbox form, return None for the plain dropdown.
    if kind is _CeColKind.SELECTION:
        if segment.lower() == "selected choice":
            return None  # plain master dropdown — no CE name in header
        suffix = " - selected choice"
        if segment.lower().endswith(suffix):
            segment = segment[: -len(suffix)].strip()
        return segment or None

    # For license columns: find prompt parenthetical, return text before it.
    match = _LICENSE_PROMPT_RE.search(segment)
    if match:
        return segment[: match.start()].strip() or None

    return None


def _classify_ce_column(header: str) -> _CeColKind:
    """Classify a CE-question column as selection, license, or unknown."""
    if _contains(header, _CE_SELECTED_KW):
        return _CeColKind.SELECTION
    if _contains(header, _LICENSE_KW) or _LICENSE_PROMPT_RE.search(header):
        return _CeColKind.LICENSE
    return _CeColKind.UNKNOWN


# ── Column detection ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _ColumnLayout:
    """Detected column indices for a Qualtrics export."""

    name_col: int
    email_col: int
    # Main CE selection column (single/multi-select format). None in checkbox format.
    main_ce_col: int | None
    # Mapping: CE type display name → license number column index.
    license_cols: dict[str, int]
    # In checkbox format: list of (ce_type_name, column_index).
    ce_checkbox_cols: list[tuple[str, int]]
    # Submission time column (Recorded Date or End Date), if present.
    submitted_col: int | None = None


def _detect_columns(headers: list[str]) -> _ColumnLayout:
    """Scan header row and return a ``_ColumnLayout`` of detected column indices.

    Raises:
        ValueError: If required columns (name, email) cannot be detected.
    """
    name_col: int | None = None
    email_col: int | None = None
    license_cols: dict[str, int] = {}
    ce_checkbox_cols: list[tuple[str, int]] = []

    for i, raw in enumerate(headers):
        hdr = raw or ""

        if name_col is None and _contains(hdr, _NAME_KW):
            name_col = i
            continue
        if email_col is None and _contains(hdr, _EMAIL_KW):
            email_col = i
            continue

        _scan_ce_column(hdr, i, license_cols, ce_checkbox_cols)

    main_ce_col: int | None = (
        None if ce_checkbox_cols else _find_plain_selection(headers)
    )

    if name_col is None:
        msg = f"Missing name column (keywords: {_NAME_KW})"
        raise ValueError(msg)
    if email_col is None:
        msg = f"Missing email column (keywords: {_EMAIL_KW})"
        raise ValueError(msg)

    return _ColumnLayout(
        name_col=name_col,
        email_col=email_col,
        main_ce_col=main_ce_col,
        license_cols=license_cols,
        ce_checkbox_cols=ce_checkbox_cols,
        submitted_col=_find_exact(headers, _SUBMITTED_HEADERS),
    )


def _find_exact(headers: list[str], names: tuple[str, ...]) -> int | None:
    """Return the first column whose whole header equals one of *names*."""
    lowered = [(raw or "").strip().lower() for raw in headers]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def _scan_ce_column(
    header: str,
    col_idx: int,
    license_cols: dict[str, int],
    ce_checkbox_cols: list[tuple[str, int]],
) -> None:
    """If *header* is a CE-question column, classify it and record its index."""
    if not _contains(header, _CE_QUESTION_KW):
        return
    kind = _classify_ce_column(header)
    ce_name = _extract_ce_name(header, kind)
    if ce_name is None:
        return
    match kind:
        case _CeColKind.SELECTION:
            ce_checkbox_cols.append((ce_name, col_idx))
        case _CeColKind.LICENSE:
            license_cols[_normalize_ce_name(ce_name)] = col_idx
        case _CeColKind.UNKNOWN:
            pass


def _find_plain_selection(headers: list[str]) -> int | None:
    """Find a plain ``Selected Choice`` column (no CE type in its header)."""
    for i, raw in enumerate(headers):
        hdr = (raw or "").lower()
        if all(kw in hdr for kw in (*_CE_QUESTION_KW, *_CE_SELECTED_KW)):
            return i
    return None


# ── Cell normalization ─────────────────────────────────────────────────────


def _cell_str(value: object) -> str | None:
    """Normalize an openpyxl cell value to a stripped string, or ``None``."""
    if value is None:
        return None
    return str(value).strip() or None


def _cell_datetime(value: object) -> datetime | None:
    """Read a submission time from a datetime cell or an ISO-like string."""
    if isinstance(value, datetime):
        return value
    text = _cell_str(value)
    if text is None:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _split_ce_types(raw: str) -> list[str]:
    """Split comma-separated CE type selection into individual types."""
    return [t.strip() for t in raw.split(",") if t.strip()]


def _normalize_ce_name(name: str) -> str:
    """Drop a trailing ``(please enter license #)`` prompt from a choice label.

    Qualtrics stores that prompt both in the license column header and in the
    selected-choice cell. The header parser already removes it when it names
    the license column; the selected value has to be cleaned the same way or
    the NY license number never attaches.
    """
    cleaned = _LICENSE_PROMPT_RE.sub("", name).strip()
    return cleaned or name.strip()


# ── Row parsing ────────────────────────────────────────────────────────────


def _parse_row(
    row_values: list[object],
    layout: _ColumnLayout,
) -> Iterator[CERequest]:
    """Yield one ``CERequest`` per CE type found in a single survey response row."""
    name = _cell_str(row_values[layout.name_col])
    if not name:
        return

    email = _cell_str(row_values[layout.email_col])
    submitted_at = (
        _cell_datetime(row_values[layout.submitted_col])
        if layout.submitted_col is not None and layout.submitted_col < len(row_values)
        else None
    )

    match layout:
        case _ColumnLayout(main_ce_col=int(ce_col)) if ce_col >= 0:
            raw_ce = _cell_str(row_values[ce_col])
            if raw_ce:
                for request in _from_selection(name, email, raw_ce, layout, row_values):
                    yield replace(request, submitted_at=submitted_at)
        case _ColumnLayout(ce_checkbox_cols=cols) if cols:
            for request in _from_checkboxes(name, email, row_values, cols, layout):
                yield replace(request, submitted_at=submitted_at)
        case _:
            return


def _from_selection(
    name: str,
    email: str | None,
    raw_ce: str,
    layout: _ColumnLayout,
    row_values: list[object],
) -> Iterator[CERequest]:
    """Yield CERequests from a single/multi-select CE dropdown value."""
    for raw_name in _split_ce_types(raw_ce):
        ce_name = _normalize_ce_name(raw_name)
        license_number = _lookup_license(ce_name, layout.license_cols, row_values)
        yield CERequest(
            name_on_certificate=name,
            email=email,
            ce_type=CEType(ce_name),
            license_number=license_number,
        )


def _from_checkboxes(
    name: str,
    email: str | None,
    row_values: list[object],
    cols: list[tuple[str, int]],
    layout: _ColumnLayout,
) -> Iterator[CERequest]:
    """Yield CERequests from checkbox-style CE type columns."""
    for raw_name, col_idx in cols:
        value = _cell_str(row_values[col_idx])
        if not value:
            continue
        ce_name = _normalize_ce_name(raw_name)
        license_number = _lookup_license(ce_name, layout.license_cols, row_values)
        yield CERequest(
            name_on_certificate=name,
            email=email,
            ce_type=CEType(ce_name),
            license_number=license_number,
        )


def _lookup_license(
    ce_name: str,
    license_cols: dict[str, int],
    row_values: list[object] | None,
) -> str | None:
    """Return the license number for *ce_name*, or ``None``."""
    col_idx = license_cols.get(ce_name)
    if col_idx is None or row_values is None:
        return None
    return _cell_str(row_values[col_idx])


# ── Public API ──────────────────────────────────────────────────────────────


def parse_qualtrics_export(filepath: str) -> list[CERequest]:
    """Parse a Qualtrics CE request .xlsx export into typed ``CERequest`` objects.

    Auto-detects column structure by scanning header row keywords for name,
    email, CE type selection (single/multi-select/checkbox), and license
    number columns.

    Multi-select CE responses (comma-separated) are split into individual
    ``CERequest`` entries, one per CE type per person.

    Args:
        filepath: Path to a ``.xlsx`` or ``.csv`` file exported from Qualtrics
            (one label row, or the three header rows of the API/CSV export).

    Returns:
        One ``CERequest`` per person per CE type.

    Raises:
        FileNotFoundError: If *filepath* does not exist.
        ValueError: If required columns cannot be detected.
    """
    path = Path(filepath)
    if not path.exists():
        msg = f"Qualtrics export not found: {filepath}"
        raise FileNotFoundError(msg)

    rows = read_rows(filepath)
    header_idx = _find_header_row(rows)
    if header_idx is None:
        msg = f"Missing name column (keywords: {_NAME_KW})"
        raise ValueError(msg)
    headers = [str(cell) if cell is not None else "" for cell in rows[header_idx]]
    layout = _detect_columns(headers)
    finished_col = _find_exact(headers, ("finished",))

    requests: list[CERequest] = []
    for row in rows[header_idx + 1 :]:
        row_values: list[object] = list(row)
        if len(row_values) < len(headers):
            row_values.extend([None] * (len(headers) - len(row_values)))
        if _is_import_id_row(row_values) or _is_unfinished(row_values, finished_col):
            continue
        requests.extend(_parse_row(row_values, layout))

    return requests


_HEADER_SCAN_ROWS = 10


def _find_header_row(rows: list[tuple[object, ...]]) -> int | None:
    """Return the row with the question labels.

    Qualtrics API/CSV exports put short codes (Q1, Q2...) in row 1, the
    question labels in row 2, and ``{"ImportId": ...}`` JSON in row 3, so
    the header is located by keyword rather than assumed to be row 1.
    """
    for i, row in enumerate(rows[:_HEADER_SCAN_ROWS]):
        if any(_contains(str(cell or ""), _NAME_KW) for cell in row):
            return i
    return None


def _is_import_id_row(row_values: list[object]) -> bool:
    return any(str(cell or "").lstrip().startswith('{"ImportId"') for cell in row_values)


def _is_unfinished(row_values: list[object], finished_col: int | None) -> bool:
    """True for partial responses (Qualtrics Finished = False / 0)."""
    if finished_col is None:
        return False
    value = row_values[finished_col]
    if isinstance(value, bool):
        return not value
    return str(value).strip().lower() in {"false", "0", "0.0"} if value is not None else False
