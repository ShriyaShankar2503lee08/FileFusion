"""Combine intermediate PDFs into one final PDF using PyMuPDF."""
from __future__ import annotations

from pathlib import Path

import fitz  # PyMuPDF

PAGE_SIZES = {
    "a4": (595.28, 841.89),
    "a3": (841.89, 1190.55),
    "letter": (612.0, 792.0),
}
IMAGE_MARGIN = 24.0  # points of white space around images on fixed-size pages


class MergeError(Exception):
    pass


def _open(path: Path) -> "fitz.Document":
    try:
        doc = fitz.open(str(path))
        if doc.needs_pass and not doc.authenticate(""):
            raise MergeError("A PDF in the batch is password-protected.")
        return doc
    except MergeError:
        raise
    except Exception:
        raise MergeError("A PDF in the batch could not be opened.")


def assemble(items: list[tuple[Path, str]], out_path: Path, *, page_size: str = "a4",
             orientation: str = "auto", numbering: bool = False,
             title: str | None = None) -> dict:
    """Merge *items* (list of (pdf_path, kind)) in order and save to *out_path*.

    page_size:   'a4' | 'a3' | 'letter' | 'original'
    orientation: 'auto' | 'portrait' | 'landscape'
    numbering:   draw "n / total" at the bottom of every page

    With size 'original' and orientation 'auto' pages are copied untouched
    (links, selectable text and bookmarks-free page content are preserved).
    Otherwise each source page is scaled to fit its new page without distortion.
    """
    out = fitz.open()
    direct_ok = page_size == "original" and orientation == "auto"
    try:
        for path, kind in items:
            src = _open(path)
            try:
                for i in range(src.page_count):
                    page = src[i]
                    if direct_ok and not (numbering and page.rotation):
                        out.insert_pdf(src, from_page=i, to_page=i)
                        continue

                    pw, ph = page.rect.width, page.rect.height
                    if page_size == "original":
                        w, h = pw, ph
                    else:
                        w, h = PAGE_SIZES[page_size]
                    if orientation == "portrait":
                        w, h = min(w, h), max(w, h)
                    elif orientation == "landscape":
                        w, h = max(w, h), min(w, h)
                    elif page_size != "original":  # auto: follow the source page
                        w, h = (max(w, h), min(w, h)) if pw > ph else (min(w, h), max(w, h))

                    margin = IMAGE_MARGIN if (kind == "image" and page_size != "original") else 0.0
                    target = out.new_page(width=w, height=h)
                    target.show_pdf_page(fitz.Rect(margin, margin, w - margin, h - margin), src, i)
            finally:
                src.close()

        total = out.page_count
        if total < 1:
            raise MergeError("There were no pages to combine.")

        if numbering:
            for n, page in enumerate(out, start=1):
                label = f"{n} / {total}"
                width = fitz.get_text_length(label, fontname="helv", fontsize=9)
                x = (page.rect.width - width) / 2
                y = page.rect.height - 16
                page.insert_text((x, y), label, fontsize=9, fontname="helv", color=(0.35, 0.37, 0.45))

        out.set_metadata({"title": title or "", "producer": "FileFusion", "creator": "FileFusion"})
        out.save(str(out_path), garbage=3, deflate=True)
        return {"pages": total, "size": out_path.stat().st_size}
    finally:
        out.close()
