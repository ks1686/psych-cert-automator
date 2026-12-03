"""Fail fast when dxpdf scans the host font catalog.

pytest-timeout uses a signal, and dxpdf's native conversion ignores it.
This check runs the conversion in a child process and kills that process
if it exceeds the budget, so a font-scan regression fails instead of hanging.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE = _ROOT / "templates" / "apa.docx"
_BUDGET_SECONDS = 20

_SCRIPT = """
import sys
from pathlib import Path
import dxpdf
dxpdf.convert_file(sys.argv[1], sys.argv[2])
path = Path(sys.argv[2])
if not path.is_file() or path.stat().st_size < 1000:
    raise SystemExit("dxpdf did not write a PDF")
"""


def test_apa_template_conversion_stays_under_font_scan_budget(tmp_path: Path) -> None:
    pdf = tmp_path / "apa.pdf"
    started = time.perf_counter()
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _SCRIPT, str(_TEMPLATE), str(pdf)],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=_BUDGET_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        elapsed = time.perf_counter() - started
        msg = (
            f"APA template conversion exceeded {_BUDGET_SECONDS}s "
            f"(killed after {elapsed:.1f}s). dxpdf is scanning the host font catalog."
        )
        raise AssertionError(msg) from None
    elapsed = time.perf_counter() - started
    assert proc.returncode == 0, stderr or stdout
    assert elapsed < _BUDGET_SECONDS, (
        f"APA template conversion took {elapsed:.1f}s, over the {_BUDGET_SECONDS}s budget."
    )
