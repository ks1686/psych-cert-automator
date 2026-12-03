"""CE type → template key and filename label.

This module is a leaf. ``src.models.certificate`` and ``src.generator.templates``
both use it, and the generator package imports the certificate model, so the
key rules cannot live in the generator package.
"""

from __future__ import annotations

import re
from typing import Literal

TemplateKey = Literal["apa", "ny", "nasp", "nbcc", "attendance"]

_APA_RE = re.compile(r"\bAPA\b|psychologist\s*\(\s*APA\s*\)", re.IGNORECASE)
_NY_RE = re.compile(
    r"\bNY\b|New York|psychologist\s*\(\s*New York\s*\)",
    re.IGNORECASE,
)
_NASP_RE = re.compile(r"\bNASP\b|school psychologist", re.IGNORECASE)
_NBCC_RE = re.compile(r"\bNBCC\b|counselor", re.IGNORECASE)

# APA is blank on purpose: Jessica's filename spec leaves that label off.
_FILENAME_LABELS: dict[TemplateKey, str] = {
    "apa": "",
    "ny": "NY",
    "nasp": "NASP",
    "nbcc": "NBCC",
    "attendance": "COA",
}


def resolve_template_key(ce_type: str) -> TemplateKey:
    """Map a Qualtrics CE type string to a template key.

    Known NY / APA / NASP / NBCC (Counselor) signals get their dedicated
    template. Everything else (including former BCBA requests) falls back to
    Certificate of Attendance.
    """
    text = ce_type.strip()
    if not text:
        return "attendance"
    if _APA_RE.search(text):
        return "apa"
    if _NY_RE.search(text):
        return "ny"
    if _NASP_RE.search(text):
        return "nasp"
    if _NBCC_RE.search(text):
        return "nbcc"
    return "attendance"


def filename_label(ce_type: str) -> str:
    """Certificate-type suffix for a generated filename.

    APA has no suffix. New York, NASP, NBCC, and Certificate of Attendance
    use ``NY``, ``NASP``, ``NBCC``, and ``COA``.
    """
    return _FILENAME_LABELS[resolve_template_key(ce_type)]
