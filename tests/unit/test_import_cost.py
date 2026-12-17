"""`import py_aep` leaves out the libraries only one feature needs.

Each costs a dozen or more module loads, which on Windows with endpoint
protection run at about 2 ms each.
"""

from __future__ import annotations

import subprocess
import sys

import py_aep

DEFERRED = (
    "importlib.metadata",
    "importlib_metadata",
    "fontTools",
    "uharfbuzz",
    "yaml",
    "py_aep.svg.reader",
)


def test_import_leaves_deferred_modules_out() -> None:
    code = (
        "import sys\n"
        "import py_aep\n"
        f"print(','.join(m for m in {DEFERRED!r} if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""


def test_version_reads_on_first_use() -> None:
    assert isinstance(py_aep.__version__, str)
    assert py_aep.__version__
