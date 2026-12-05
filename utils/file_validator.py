"""File validation for FileFusion.

Validation never trusts the browser-supplied MIME type or the file name.
Instead it checks the extension against an allowlist and then sniffs the
file's real content (magic bytes / archive structure) to make sure it matches.
"""
from __future__ import annotations

import math
import re
import zipfile
from pathlib import Path

# extension -> (category label, short type label)
ALLOWED: dict[str, tuple[str, str]] = {
    "pdf": ("Document", "PDF document"),
    "doc": ("Document", "Word document"),
    "docx": ("Document", "Word document"),
    "txt": ("Document", "Plain text"),
    "rtf": ("Document", "Rich text"),
    "odt": ("Document", "OpenDocument text"),
    "jpg": ("Image", "JPEG image"),
    "jpeg": ("Image", "JPEG image"),
    "png": ("Image", "PNG image"),
    "webp": ("Image", "WebP image"),
    "bmp": ("Image", "Bitmap image"),
    "tiff": ("Image", "TIFF image"),
    "tif": ("Image", "TIFF image"),
    "xls": ("Spreadsheet", "Excel spreadsheet"),
    "xlsx": ("Spreadsheet", "Excel spreadsheet"),
    "csv": ("Spreadsheet", "CSV table"),
    "ppt": ("Presentation", "PowerPoint"),
    "pptx": ("Presentation", "PowerPoint"),
}

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "bmp", "tiff", "tif"}
OFFICE_EXTS = {"doc", "docx", "rtf", "odt", "xls", "xlsx", "ppt", "pptx"}
TEXT_EXTS = {"txt", "csv"}

OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")

# Required members inside OOXML / ODF zip containers.
ZIP_MARKERS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
    "odt": "content.xml",
}

MAX_UNCOMPRESSED_ZIP = 1024 * 1024 * 1024  # 1 GB guard against zip bombs


class ValidationError(Exception):
    """Raised with a user-friendly message when a file is rejected."""


def get_extension(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def is_allowed_extension(ext: str) -> bool:
    return ext in ALLOWED


def category_for(ext: str) -> tuple[str, str]:
    return ALLOWED.get(ext, ("Other", "Unknown"))


def _head(path: Path, n: int = 8192) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(n)


def _check_signature(path: Path, ext: str) -> None:
    head = _head(path)
    if not head:
        raise ValidationError("The file is empty.")

    ok = True
    if ext == "pdf":
        ok = b"%PDF-" in head[:1024]
    elif ext in ("jpg", "jpeg"):
        ok = head.startswith(b"\xff\xd8\xff")
    elif ext == "png":
        ok = head.startswith(b"\x89PNG\r\n\x1a\n")
    elif ext == "webp":
        ok = head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    elif ext == "bmp":
        ok = head.startswith(b"BM")
    elif ext in ("tiff", "tif"):
        ok = head[:4] in (b"II*\x00", b"MM\x00*")
    elif ext in ("doc", "xls", "ppt"):
        ok = head.startswith(OLE_MAGIC)
    elif ext == "rtf":
        ok = head.lstrip().startswith(b"{\\rtf")
    elif ext in ZIP_MARKERS:
        ok = _check_zip(path, ext)
    elif ext in TEXT_EXTS:
        # UTF-16 text legitimately contains NUL bytes, so allow it with a BOM.
        if not head.startswith((b"\xff\xfe", b"\xfe\xff")):
            ok = b"\x00" not in head

    if not ok:
        raise ValidationError(
            f"The content doesn't look like a real .{ext} file "
            "(it may be corrupted or renamed from another format)."
        )


def _check_zip(path: Path, ext: str) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_ZIP:
                raise ValidationError("The file expands to an unsafe size and was rejected.")
            return ZIP_MARKERS[ext] in {i.filename for i in infos}
    except zipfile.BadZipFile:
        return False


def _zip_text(path: Path, member: str) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            return zf.read(member).decode("utf-8", "ignore")
    except Exception:
        return ""


def _pdf_pages(path: Path) -> int:
    """Return the page count; raise ValidationError for broken/locked PDFs."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            # Many "protected" PDFs only restrict printing and open with an empty password.
            if not reader.decrypt(""):
                raise ValidationError(
                    "This PDF is password-protected. Remove the password and upload it again."
                )
        count = len(reader.pages)
    except ValidationError:
        raise
    except Exception:
        # pypdf is strict; PyMuPDF can often repair slightly damaged files.
        try:
            import fitz  # PyMuPDF

            with fitz.open(str(path)) as doc:
                if doc.needs_pass and not doc.authenticate(""):
                    raise ValidationError(
                        "This PDF is password-protected. Remove the password and upload it again."
                    )
                count = doc.page_count
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("This PDF is corrupted or unreadable.")
    if count < 1:
        raise ValidationError("This PDF has no pages.")
    return count


def _image_pages(path: Path) -> int:
    from PIL import Image

    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            return max(1, getattr(im, "n_frames", 1))
    except Image.DecompressionBombError:
        raise ValidationError("This image is too large to process safely.")
    except Exception:
        raise ValidationError("This image is corrupted or unreadable.")


def _text_lines(path: Path) -> int:
    count = 0
    with open(path, "rb") as fh:
        for _ in fh:
            count += 1
    return max(1, count)


def validate_file(path: Path, ext: str) -> dict:
    """Validate a stored upload. Returns {'pages': int | None, 'exact': bool}.

    Raises ValidationError with a user-friendly message on any problem.
    """
    if not is_allowed_extension(ext):
        raise ValidationError(f"Files of type .{ext} are not supported.")
    _check_signature(path, ext)

    if ext == "pdf":
        return {"pages": _pdf_pages(path), "exact": True}
    if ext in IMAGE_EXTS:
        return {"pages": _image_pages(path), "exact": True}
    if ext == "docx":
        m = re.search(r"<Pages>(\d+)</Pages>", _zip_text(path, "docProps/app.xml"))
        if m and int(m.group(1)) > 0:
            return {"pages": int(m.group(1)), "exact": False}
        return {"pages": max(1, math.ceil(path.stat().st_size / 12000)), "exact": False}
    if ext == "pptx":
        with zipfile.ZipFile(path) as zf:
            slides = [n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        return {"pages": max(1, len(slides)), "exact": True}
    if ext == "xlsx":
        sheets = len(re.findall(r"<sheet\s", _zip_text(path, "xl/workbook.xml")))
        return {"pages": max(1, sheets), "exact": False}
    if ext == "odt":
        m = re.search(r'meta:page-count="(\d+)"', _zip_text(path, "meta.xml"))
        return {"pages": int(m.group(1)) if m else None, "exact": False}
    if ext == "txt":
        return {"pages": max(1, math.ceil(_text_lines(path) / 55)), "exact": False}
    if ext == "csv":
        return {"pages": max(1, math.ceil(_text_lines(path) / 40)), "exact": False}
    # doc, xls, ppt, rtf: no cheap reliable estimate without converting.
    return {"pages": None, "exact": False}
