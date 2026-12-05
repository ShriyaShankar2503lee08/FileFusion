"""Per-format conversion to an intermediate PDF.

convert_file_to_pdf() returns (pdf_path, kind) where kind is one of
'pdf', 'image' or 'document' (used later to decide page margins).
"""
from __future__ import annotations

import html
import io
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .file_validator import IMAGE_EXTS, OFFICE_EXTS

log = logging.getLogger("filefusion.convert")

SETUP_MESSAGE = (
    "LibreOffice is required to convert this file type but was not found. "
    "Install LibreOffice (https://www.libreoffice.org/download) or set the "
    "SOFFICE_PATH environment variable, then restart FileFusion."
)

LO_TIMEOUT_SECONDS = int(os.environ.get("FILEFUSION_LO_TIMEOUT", "180"))
LO_SLOTS = threading.Semaphore(2)  # at most two LibreOffice processes at once
MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_CSV_ROWS = 50_000


class ConversionError(Exception):
    """Raised with a user-friendly message when a file can't be converted."""


# --------------------------------------------------------------------------
# LibreOffice discovery
# --------------------------------------------------------------------------
_soffice_cache: list = []


def find_soffice() -> str | None:
    if _soffice_cache:
        return _soffice_cache[0]
    candidates: list[str] = []
    env = os.environ.get("SOFFICE_PATH")
    if env:
        candidates.append(env)
    for name in ("soffice", "soffice.exe", "libreoffice"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 r"C:\Program Files", r"C:\Program Files (x86)"):
        if base:
            candidates.append(os.path.join(base, "LibreOffice", "program", "soffice.exe"))
    candidates += ["/usr/bin/soffice", "/usr/local/bin/soffice",
                   "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    for c in candidates:
        if c and os.path.isfile(c):
            _soffice_cache.append(c)
            return c
    return None


def libreoffice_available() -> bool:
    return find_soffice() is not None


# --------------------------------------------------------------------------
# Fonts (Unicode-capable system fonts when available, else built-ins)
# --------------------------------------------------------------------------
_fonts: dict = {}


def _register_fonts() -> dict:
    if _fonts:
        return _fonts
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    win = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    sets = {
        "mono": ["consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"],
        "sans": ["arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
        "sansbold": ["arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    }
    fallback = {"mono": "Courier", "sans": "Helvetica", "sansbold": "Helvetica-Bold"}
    for key, files in sets.items():
        _fonts[key] = fallback[key]
        for f in files:
            p = f if os.path.isabs(f) else os.path.join(win, f)
            if os.path.isfile(p):
                try:
                    name = f"FF-{key}"
                    pdfmetrics.registerFont(TTFont(name, p))
                    _fonts[key] = name
                    break
                except Exception:
                    continue
    return _fonts


def _read_text(path: Path) -> str:
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise ConversionError("This text file is too large to render (limit about 8 MB).")
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


# --------------------------------------------------------------------------
# Converters
# --------------------------------------------------------------------------
def _pdf_passthrough(src: Path) -> Path:
    import fitz  # PyMuPDF

    try:
        with fitz.open(str(src)) as doc:
            if doc.needs_pass and not doc.authenticate(""):
                raise ConversionError("This PDF is password-protected.")
            if doc.page_count < 1:
                raise ConversionError("This PDF has no pages.")
    except ConversionError:
        raise
    except Exception:
        raise ConversionError("This PDF is corrupted or unreadable.")
    return src


def _flatten(im):
    """Return an RGB or L image suitable for embedding (alpha -> white)."""
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode in ("RGB", "L"):
        return im
    if im.mode == "1":
        return im.convert("L")
    return im.convert("RGB")


def _image_to_pdf(src: Path, out: Path) -> None:
    import fitz
    from PIL import Image, ImageOps

    pdf = fitz.open()
    try:
        with Image.open(src) as im:
            fmt = (im.format or "").upper()
            dpi = im.info.get("dpi")
            for i in range(max(1, getattr(im, "n_frames", 1))):
                im.seek(i)
                frame = _flatten(ImageOps.exif_transpose(im.copy()))
                px_w, px_h = frame.size
                dpi_x = dpi[0] if isinstance(dpi, tuple) and dpi and 30 <= dpi[0] <= 1200 else 96
                w, h = px_w * 72.0 / dpi_x, px_h * 72.0 / dpi_x
                scale = min(1.0, 1800.0 / max(w, h))
                w, h = max(w * scale, 36), max(h * scale, 36)
                buf = io.BytesIO()
                if fmt in ("JPEG", "WEBP", "TIFF"):
                    frame.save(buf, "JPEG", quality=95)
                else:
                    frame.save(buf, "PNG")
                page = pdf.new_page(width=w, height=h)
                page.insert_image(page.rect, stream=buf.getvalue())
        pdf.save(str(out))
    except Exception as exc:
        log.warning("Image conversion failed: %s", exc)
        raise ConversionError("This image could not be read. It may be corrupted.")
    finally:
        pdf.close()


def _text_to_pdf(src: Path, out: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    text = _read_text(src).replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    font = _register_fonts()["mono"]
    style = ParagraphStyle("txt", fontName=font, fontSize=9.5, leading=12.5, splitLongWords=True)
    story = []
    for line in text.split("\n"):
        if not line.strip():
            story.append(Spacer(1, 12.5))
            continue
        stripped = line.lstrip(" ")
        indent = "&nbsp;" * (len(line) - len(stripped))
        story.append(Paragraph(indent + html.escape(stripped), style))
    if not story:
        raise ConversionError("This text file is empty.")
    SimpleDocTemplate(str(out), pagesize=A4, leftMargin=50, rightMargin=50,
                      topMargin=50, bottomMargin=50).build(story)


def _csv_to_pdf(src: Path, out: Path) -> None:
    import pandas as pd
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

    text = _read_text(src)
    try:
        df = pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str,
                         keep_default_na=False, on_bad_lines="skip")
    except Exception:
        raise ConversionError("This CSV file could not be parsed.")
    if df.shape[1] == 0 or df.shape[0] == 0:
        raise ConversionError("This CSV file has no rows to show.")
    if len(df) > MAX_CSV_ROWS:
        raise ConversionError(f"This CSV has more than {MAX_CSV_ROWS:,} rows, which is too many to render.")

    fonts = _register_fonts()
    body = ParagraphStyle("cell", fontName=fonts["sans"], fontSize=8, leading=10, splitLongWords=True)
    head = ParagraphStyle("head", parent=body, fontName=fonts["sansbold"], textColor=colors.white)
    note = ParagraphStyle("note", parent=body, textColor=colors.grey, spaceAfter=6)

    page = landscape(A4)
    usable = page[0] - 60

    def clip(value: str) -> str:
        value = value if len(value) <= 1500 else value[:1500] + "…"
        return html.escape(value)

    columns = [str(c) for c in df.columns]
    widths = []
    for col in columns:
        longest = max([len(col)] + [len(v) for v in df[col].head(300).tolist()])
        widths.append(min(max(longest * 4.6 + 12, 44), 220))

    chunks, current, used = [], [], 0.0
    for i, w in enumerate(widths):
        if current and used + w > usable:
            chunks.append(current)
            current, used = [], 0.0
        current.append(i)
        used += w
    if current:
        chunks.append(current)

    story = []
    for n, idx in enumerate(chunks):
        if n:
            story.append(PageBreak())
        if len(chunks) > 1:
            story.append(Paragraph(f"Columns {idx[0] + 1}–{idx[-1] + 1} of {len(columns)}", note))
        data = [[Paragraph(html.escape(columns[i]), head) for i in idx]]
        for row in df.iloc[:, idx].itertuples(index=False):
            data.append([Paragraph(clip(str(v)), body) for v in row])
        table = Table(data, colWidths=[min(widths[i], usable) for i in idx], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2B3050")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F4F9")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C9CCDA")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(table)
    SimpleDocTemplate(str(out), pagesize=page, leftMargin=30, rightMargin=30,
                      topMargin=30, bottomMargin=30).build(story)


def _prepare_xlsx(src: Path, workdir: Path, tag: str) -> Path:
    """Set fit-to-width + sensible orientation so wide sheets stay readable.

    Skipped (original file is used) when the workbook has charts/images, because
    re-saving with openpyxl could alter them.
    """
    try:
        from openpyxl import load_workbook
        from openpyxl.worksheet.properties import PageSetupProperties

        wb = load_workbook(src)
        if any(getattr(ws, "_charts", None) or getattr(ws, "_images", None) for ws in wb.worksheets):
            return src
        for ws in wb.worksheets:
            ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0
            ws.page_setup.orientation = "landscape" if ws.max_column > 6 else "portrait"
        dest = workdir / f"{tag}_prepared.xlsx"
        wb.save(dest)
        return dest
    except Exception as exc:
        log.info("xlsx page-setup step skipped: %s", exc)
        return src


def _office_to_pdf(src: Path, ext: str, out: Path, workdir: Path, tag: str) -> None:
    soffice = find_soffice()
    if not soffice:
        raise ConversionError(SETUP_MESSAGE)
    if ext == "xlsx":
        src = _prepare_xlsx(src, workdir, tag)

    outdir = Path(tempfile.mkdtemp(prefix="lo_out_", dir=workdir))
    profile = Path(tempfile.mkdtemp(prefix="lo_profile_", dir=workdir))
    cmd = [
        soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault",
        "--nofirststartwizard", f"-env:UserInstallation={profile.as_uri()}",
        "--convert-to", "pdf", "--outdir", str(outdir), str(src),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with LO_SLOTS:
            proc = subprocess.run(cmd, capture_output=True, timeout=LO_TIMEOUT_SECONDS,
                                  creationflags=flags, shell=False)
    except subprocess.TimeoutExpired:
        raise ConversionError("LibreOffice took too long to convert this file.")
    except OSError as exc:
        log.error("Could not start LibreOffice: %s", exc)
        raise ConversionError(SETUP_MESSAGE)

    produced = sorted(outdir.glob("*.pdf"))
    if proc.returncode != 0 or not produced:
        log.warning("LibreOffice failed (code %s): %s", proc.returncode,
                    proc.stderr.decode("utf-8", "ignore")[:500])
        raise ConversionError(
            "LibreOffice could not convert this file. It may be corrupted or password-protected."
        )
    shutil.move(str(produced[0]), str(out))


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def convert_file_to_pdf(src: Path, ext: str, workdir: Path, tag: str) -> tuple[Path, str]:
    """Convert one stored upload to a PDF inside *workdir*."""
    out = workdir / f"{tag}.pdf"
    if ext == "pdf":
        return _pdf_passthrough(src), "pdf"
    if ext in IMAGE_EXTS:
        _image_to_pdf(src, out)
        return out, "image"
    if ext == "txt":
        _text_to_pdf(src, out)
        return out, "document"
    if ext == "csv":
        _csv_to_pdf(src, out)
        return out, "document"
    if ext in OFFICE_EXTS:
        _office_to_pdf(src, ext, out, workdir, tag)
        return out, "document"
    raise ConversionError(f"Files of type .{ext} are not supported.")
