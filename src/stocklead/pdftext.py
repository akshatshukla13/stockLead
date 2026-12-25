"""Print a PDF's text. Runs as its own process, so a bad PDF can be stopped safely."""

import sys

from pypdf import PdfReader


def main() -> None:
    path, max_pages = sys.argv[1], int(sys.argv[2])
    pages = PdfReader(path).pages
    text = "\n\n".join(pages[i].extract_text() or "" for i in range(min(len(pages), max_pages)))
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))


if __name__ == "__main__":
    main()
