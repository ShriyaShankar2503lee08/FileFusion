"""FileFusion - combine many files into one PDF.

Run:  python app.py   then open http://127.0.0.1:5000
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, session

from utils.file_converter import (ConversionError, convert_file_to_pdf, libreoffice_available)
from utils.file_validator import (ALLOWED, IMAGE_EXTS, OFFICE_EXTS, ValidationError, category_for,
                                  get_extension, validate_file)
from utils.pdf_merger import MergeError, assemble

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("filefusion")

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_ROOT = BASE_DIR / "uploads"
CONVERTED_ROOT = BASE_DIR / "converted"

# ---- Configuration (override with environment variables) -------------------
MAX_FILE_MB = int(os.environ.get("FILEFUSION_MAX_FILE_MB", "50"))
MAX_FILES = int(os.environ.get("FILEFUSION_MAX_FILES", "50"))
MAX_REQUEST_MB = int(os.environ.get("FILEFUSION_MAX_REQUEST_MB", "300"))
SESSION_TTL_MIN = int(os.environ.get("FILEFUSION_SESSION_TTL_MIN", "60"))

app = Flask(__name__)
app.secret_key = os.environ.get("FILEFUSION_SECRET_KEY") or os.urandom(32)
app.config.update(
    MAX_CONTENT_LENGTH=MAX_REQUEST_MB * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

ID_RE = re.compile(r"^[0-9a-f]{32}$")
OUT_RE = re.compile(r"^([0-9a-f]{32})\.pdf$")
PAGE_SIZES = {"a4", "a3", "letter", "original"}
ORIENTATIONS = {"auto", "portrait", "landscape"}

# In-memory per-visitor state (single-process server; see README).
LOCK = threading.RLock()
STORE: dict[str, dict] = {}
JOBS: dict[str, dict] = {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_state() -> tuple[str, dict]:
    with LOCK:
        sid = session.get("sid")
        if not sid or sid not in STORE:
            sid = uuid.uuid4().hex
            session["sid"] = sid
            STORE[sid] = {"files": {}, "outputs": {}, "history": [], "seq": 0, "touched": time.time()}
        state = STORE[sid]
        state["touched"] = time.time()
        return sid, state


def upload_dir(sid: str) -> Path:
    d = UPLOAD_ROOT / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


def converted_dir(sid: str) -> Path:
    d = CONVERTED_ROOT / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean_display_name(raw: str) -> str:
    name = re.split(r"[\\/]", raw or "")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:150] or "file"


def safe_output_name(raw: str | None) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", (raw or "").strip()).strip(" .")
    if name.lower().endswith(".pdf"):
        name = name[:-4].strip(" .")
    name = name[:100] or "Combined_Document"
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(COM|LPT)\d", name.upper()):
        name = "Combined_Document"
    return f"{name}.pdf"


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def public_meta(meta: dict) -> dict:
    return {k: meta[k] for k in ("id", "name", "ext", "size", "category", "type_label",
                                 "pages", "exact", "seq")}


def remove_file_record(state: dict, fid: str) -> None:
    meta = state["files"].pop(fid, None)
    if meta:
        try:
            Path(meta["path"]).unlink(missing_ok=True)
        except OSError:
            pass


def app_config() -> dict:
    return {
        "maxFileMB": MAX_FILE_MB,
        "maxFiles": MAX_FILES,
        "allowed": sorted(ALLOWED.keys()),
        "officeExts": sorted(OFFICE_EXTS),
        "libreoffice": libreoffice_available(),
        "ttlMinutes": SESSION_TTL_MIN,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    get_state()
    return render_template("index.html", app_config=app_config(), ttl=SESSION_TTL_MIN)


@app.post("/upload")
def upload():
    sid, state = get_state()
    incoming = request.files.getlist("files")
    if not incoming:
        return jsonify(error="No files were received."), 400

    accepted, rejected = [], []
    folder = upload_dir(sid)
    for index, storage in enumerate(incoming):
        display = clean_display_name(storage.filename or "")
        ext = get_extension(display)
        if ext not in ALLOWED:
            rejected.append({"index": index, "name": display,
                             "error": f"Files of type .{ext or '?'} are not supported."})
            continue
        with LOCK:
            if len(state["files"]) >= MAX_FILES:
                rejected.append({"index": index, "name": display,
                                 "error": f"You can add up to {MAX_FILES} files per batch."})
                continue
        fid = uuid.uuid4().hex
        path = folder / f"{fid}.{ext}"  # never use the user-supplied name on disk
        try:
            storage.save(path)
            size = path.stat().st_size
            if size > MAX_FILE_MB * 1024 * 1024:
                raise ValidationError(f"The file is larger than the {MAX_FILE_MB} MB limit.")
            info = validate_file(path, ext)
        except ValidationError as exc:
            path.unlink(missing_ok=True)
            rejected.append({"index": index, "name": display, "error": str(exc)})
            continue
        except Exception:
            log.exception("Unexpected validation failure")
            path.unlink(missing_ok=True)
            rejected.append({"index": index, "name": display, "error": "The file could not be checked."})
            continue

        category, type_label = category_for(ext)
        with LOCK:
            state["seq"] += 1
            meta = {"id": fid, "name": display, "ext": ext, "size": size, "category": category,
                    "type_label": type_label, "pages": info["pages"], "exact": info["exact"],
                    "seq": state["seq"], "path": str(path)}
            state["files"][fid] = meta
        accepted.append({**public_meta(meta), "index": index})

    return jsonify(files=accepted, rejected=rejected)


@app.post("/remove/<fid>")
def remove(fid: str):
    _, state = get_state()
    if ID_RE.match(fid):
        with LOCK:
            remove_file_record(state, fid)
    return jsonify(ok=True)


@app.post("/clear")
def clear():
    sid, state = get_state()
    data = request.get_json(silent=True) or {}
    with LOCK:
        for fid in list(state["files"]):
            remove_file_record(state, fid)
        if data.get("everything"):
            state["outputs"].clear()
            state["history"].clear()
            shutil.rmtree(CONVERTED_ROOT / sid, ignore_errors=True)
    return jsonify(ok=True)


@app.get("/preview/<fid>")
def preview(fid: str):
    _, state = get_state()
    meta = state["files"].get(fid) if ID_RE.match(fid) else None
    if not meta or meta["ext"] != "pdf":
        return jsonify(error="Preview not available."), 404
    return send_file(meta["path"], mimetype="application/pdf", conditional=True)


@app.post("/convert")
def convert():
    sid, state = get_state()
    data = request.get_json(silent=True) or {}
    order = data.get("order")
    if not isinstance(order, list) or not order:
        return jsonify(error="Add at least one file first."), 400
    if len(set(order)) != len(order):
        return jsonify(error="The file list contains duplicates."), 400

    with LOCK:
        for job in JOBS.values():
            if job["sid"] == sid and job["state"] == "running":
                return jsonify(error="A conversion is already running."), 409
        items = []
        for fid in order:
            meta = state["files"].get(fid) if isinstance(fid, str) and ID_RE.match(fid) else None
            if not meta:
                return jsonify(error="One of the files is no longer available. Please re-add it."), 400
            items.append(dict(meta))

        page_size = str(data.get("page_size", "a4")).lower()
        orientation = str(data.get("orientation", "auto")).lower()
        if page_size not in PAGE_SIZES or orientation not in ORIENTATIONS:
            return jsonify(error="Invalid page settings."), 400
        opts = {"page_size": page_size, "orientation": orientation,
                "numbering": bool(data.get("numbering")),
                "filename": safe_output_name(data.get("filename"))}

        job_id = uuid.uuid4().hex
        JOBS[job_id] = {"sid": sid, "state": "running", "total": len(items), "done": 0,
                        "current": "", "message": "Starting…", "percent": 2, "errors": [],
                        "token": None, "created": time.time()}
    threading.Thread(target=run_job, args=(job_id, sid, items, opts), daemon=True).start()
    return jsonify(job_id=job_id)


def run_job(job_id: str, sid: str, items: list[dict], opts: dict) -> None:
    job = JOBS[job_id]
    workdir = converted_dir(sid) / f"work_{job_id}"
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        results, errors = [], []
        total = len(items)
        for i, meta in enumerate(items):
            job.update(current=meta["name"], message=f"Converting {meta['name']}",
                       percent=int(5 + 80 * i / total))
            try:
                results.append(convert_file_to_pdf(Path(meta["path"]), meta["ext"], workdir, meta["id"]))
            except ConversionError as exc:
                errors.append({"id": meta["id"], "name": meta["name"], "message": str(exc)})
            except Exception:
                log.exception("Unexpected conversion failure for %s", meta["id"])
                errors.append({"id": meta["id"], "name": meta["name"],
                               "message": "An unexpected error occurred while converting this file."})
            job["done"] = i + 1

        if errors:
            names = ", ".join(e["name"] for e in errors[:3])
            job.update(state="error", errors=errors, percent=100,
                       message=f"{len(errors)} file(s) could not be converted: {names}")
            return

        job.update(current="", message="Combining everything into one PDF…", percent=90)
        token = uuid.uuid4().hex
        out_path = converted_dir(sid) / f"{token}.pdf"
        info = assemble(results, out_path, page_size=opts["page_size"],
                        orientation=opts["orientation"], numbering=opts["numbering"],
                        title=Path(opts["filename"]).stem)
        with LOCK:
            state = STORE.get(sid)
            if state is None:  # session expired mid-job
                out_path.unlink(missing_ok=True)
                job.update(state="error", message="Your session expired. Please try again.")
                return
            record = {"token": token, "download_name": opts["filename"], "files": len(items),
                      "pages": info["pages"], "size": info["size"],
                      "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            state["outputs"][token] = record
            state["history"].insert(0, record)
        job.update(state="done", token=token, percent=100, message="Done")
    except MergeError as exc:
        job.update(state="error", message=str(exc), percent=100)
    except Exception:
        log.exception("Job %s failed", job_id)
        job.update(state="error", message="Something went wrong while building the PDF.", percent=100)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@app.get("/status/<job_id>")
def status(job_id: str):
    sid, _ = get_state()
    job = JOBS.get(job_id) if ID_RE.match(job_id) else None
    if not job or job["sid"] != sid:
        return jsonify(error="Unknown job."), 404
    return jsonify({k: job[k] for k in ("state", "total", "done", "current", "message",
                                         "percent", "errors", "token")}
                   | {"filename": f"{job['token']}.pdf" if job["token"] else None})


@app.get("/result/<token>")
def result(token: str):
    _, state = get_state()
    rec = state["outputs"].get(token) if ID_RE.match(token) else None
    if not rec:
        return jsonify(error="Result not found or expired."), 404
    fragment = request.args.get("fragment") == "1"
    return render_template("result.html", fragment=fragment, rec=rec,
                           stored_name=f"{token}.pdf", size_text=human_size(rec["size"]),
                           ttl=SESSION_TTL_MIN)


@app.get("/download/<filename>")
def download(filename: str):
    sid, state = get_state()
    m = OUT_RE.match(filename)
    rec = state["outputs"].get(m.group(1)) if m else None
    path = CONVERTED_ROOT / sid / filename if rec else None
    if not rec or not path or not path.is_file():
        return jsonify(error="This file has expired or doesn't exist."), 404
    inline = request.args.get("inline") == "1"
    return send_file(path, mimetype="application/pdf", as_attachment=not inline,
                     download_name=rec["download_name"])


@app.get("/history")
def history():
    _, state = get_state()
    return jsonify(items=[{**rec, "size_text": human_size(rec["size"]),
                           "filename": f"{rec['token']}.pdf"} for rec in state["history"]])


# ---------------------------------------------------------------------------
# Error handling / headers
# ---------------------------------------------------------------------------
@app.errorhandler(413)
def too_large(_):
    return jsonify(error=f"That upload is too large. The limit is {MAX_REQUEST_MB} MB per upload."), 413


@app.errorhandler(500)
def server_error(_):
    return jsonify(error="Something went wrong on the server."), 500


@app.after_request
def add_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    if request.path != "/" and not request.path.startswith("/static"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------------
# Cleanup of expired sessions and leftover files
# ---------------------------------------------------------------------------
def wipe_directory(root: Path) -> None:
    root.mkdir(exist_ok=True)
    for child in root.iterdir():
        if child.name == ".gitkeep":
            continue
        shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)


def cleanup_loop() -> None:
    while True:
        time.sleep(300)
        try:
            cutoff = time.time() - SESSION_TTL_MIN * 60
            with LOCK:
                running = {j["sid"] for j in JOBS.values() if j["state"] == "running"}
                for sid in [s for s, st in STORE.items() if st["touched"] < cutoff and s not in running]:
                    STORE.pop(sid, None)
                    shutil.rmtree(UPLOAD_ROOT / sid, ignore_errors=True)
                    shutil.rmtree(CONVERTED_ROOT / sid, ignore_errors=True)
                for jid in [j for j, job in JOBS.items() if job["created"] < cutoff]:
                    JOBS.pop(jid, None)
            # Orphans left behind by a crashed run.
            for root in (UPLOAD_ROOT, CONVERTED_ROOT):
                for child in root.iterdir():
                    if child.is_dir() and child.name not in STORE and child.stat().st_mtime < cutoff:
                        shutil.rmtree(child, ignore_errors=True)
        except Exception:
            log.exception("Cleanup failed")


def start_background_tasks() -> None:
    wipe_directory(UPLOAD_ROOT)
    wipe_directory(CONVERTED_ROOT)
    threading.Thread(target=cleanup_loop, daemon=True).start()


start_background_tasks()

if __name__ == "__main__":
    if not libreoffice_available():
        log.warning("LibreOffice not found: Word, Excel, PowerPoint, RTF and ODT files cannot be converted. "
                    "See README.md (LibreOffice setup).")
    app.run(host=os.environ.get("FILEFUSION_HOST", "127.0.0.1"),
            port=int(os.environ.get("FILEFUSION_PORT", "5000")), debug=False, threaded=True)
