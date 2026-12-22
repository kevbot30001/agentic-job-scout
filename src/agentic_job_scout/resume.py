"""Turn a résumé PDF into text for profile.resume.

    uv run job-scout-resume ~/cv.pdf            # prints the text
    uv run job-scout-resume ~/cv.pdf --redacted # what the model will see

Paste the output into Settings → profile → résumé. The Settings page also
accepts a PDF directly.
"""

from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

from .config import redact_contact_details


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path)
    parser.add_argument("--redacted", action="store_true", help="show the redacted version")
    args = parser.parse_args(argv)
    data = args.path.read_bytes()
    text = pdf_text(data) if args.path.suffix.lower() == ".pdf" else data.decode("utf-8", "replace")
    if not text:
        print("No text found: is the PDF a scanned image?", file=sys.stderr)
        return 1
    print(redact_contact_details(text) if args.redacted else text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
