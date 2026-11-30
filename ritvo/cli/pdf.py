"""Render the report to PDF with a headless Chromium (docs/SPEC.md section 7.10)."""

import shutil
import subprocess
import tempfile
from pathlib import Path

NAMES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "chrome",
    "msedge",
)
PLACES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)
TIMEOUT_SECONDS = 60


class PdfError(Exception):
    """The PDF was not written. The HTML report is the file to print from a browser."""


def find_browser() -> str | None:
    for name in NAMES:
        found = shutil.which(name)
        if found:
            return found
    return next((place for place in PLACES if Path(place).is_file()), None)


def render_pdf(html: Path, out: Path, browser: str | None = None) -> None:
    """Print the local report file. The PDF replaces an old one only when it is written whole."""
    exe = browser or find_browser()
    if exe is None:
        raise PdfError("no Chromium-based browser was found")
    with tempfile.TemporaryDirectory(prefix="ritvo-pdf-") as profile:
        temp = Path(profile) / "report.pdf"
        command = [
            exe,
            "--headless",
            "--disable-gpu",
            f"--user-data-dir={profile}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={temp}",
            html.resolve().as_uri(),
        ]
        try:
            subprocess.run(  # noqa: S603 - fixed argv, no shell
                command, capture_output=True, timeout=TIMEOUT_SECONDS, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            raise PdfError("the browser failed or took too long") from None
        if not temp.is_file() or temp.stat().st_size == 0:
            raise PdfError("the browser wrote no PDF")
        shutil.move(str(temp), out.with_name(out.name + ".tmp"))
        out.with_name(out.name + ".tmp").replace(out)
