# FileFusion – All Your Files. One Perfect PDF.

Upload many files in different formats, arrange them, and download one combined PDF.
Flask backend, plain HTML/CSS/JavaScript frontend, no database, no accounts.

## Supported formats

| Type | Extensions | How it is converted |
|---|---|---|
| PDF | pdf | Pages are used as-is (copied untouched with "Original" size) |
| Word / text | doc, docx, rtf, odt | LibreOffice headless |
| Plain text | txt | ReportLab |
| Images | jpg, jpeg, png, webp, bmp, tiff, tif | Pillow + PyMuPDF (aspect ratio kept, EXIF rotation applied, multi-page TIFF supported) |
| Spreadsheets | xlsx, xls | LibreOffice (xlsx gets fit-to-width / orientation set first with openpyxl) |
| CSV | csv | pandas + ReportLab (wide tables are split across column groups) |
| Presentations | ppt, pptx | LibreOffice headless |

Anything else is rejected with a clear message.

## Project layout

```
FileFusion/
├── app.py                  Flask app and routes
├── requirements.txt
├── templates/index.html    Main page
├── templates/result.html   Result card (also served standalone at /result/<token>)
├── static/css/style.css
├── static/js/script.js
├── uploads/                Per-session uploads (auto-deleted)
├── converted/              Per-session output (auto-deleted)
└── utils/
    ├── file_validator.py   Extension allowlist, content sniffing, page estimates
    ├── file_converter.py   One converter per format, LibreOffice discovery
    └── pdf_merger.py       Merge in order, page size/orientation, page numbers
```

## Windows setup

Requires Python 3.9 or newer (https://www.python.org/downloads/ – tick "Add python.exe to PATH").

```powershell
cd FileFusion
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### Install LibreOffice (needed for Word, Excel, PowerPoint, RTF, ODT)

Option A: download the installer from https://www.libreoffice.org/download/ and run it with defaults.

Option B: `winget install TheDocumentFoundation.LibreOffice`

FileFusion looks for `soffice.exe` on PATH and in `C:\Program Files\LibreOffice\program\`. If yours is elsewhere:

```powershell
set SOFFICE_PATH=D:\Apps\LibreOffice\program\soffice.exe
```

Without LibreOffice the site still runs; PDF, image, TXT and CSV files work, and the page shows a warning for the rest.

## Run

```powershell
venv\Scripts\activate
python app.py
```

Open http://127.0.0.1:5000. Stop with Ctrl+C.

Optional environment variables: `FILEFUSION_MAX_FILE_MB` (50), `FILEFUSION_MAX_FILES` (50), `FILEFUSION_MAX_REQUEST_MB` (300), `FILEFUSION_SESSION_TTL_MIN` (60), `FILEFUSION_PORT` (5000), `FILEFUSION_HOST` (127.0.0.1), `FILEFUSION_LO_TIMEOUT` (180 seconds), `FILEFUSION_SECRET_KEY`.

## Testing checklist

1. Drop in one file of each type: a PDF, a PNG, a JPG, a .docx, an .xlsx, a .csv, a .txt and a .pptx.
2. Reorder with the drag handle and the arrows; try the sort buttons; remove one file.
3. Preview the PDF, an image and the TXT/CSV with the eye button.
4. Convert with A4 / Auto / numbering on. Check the file order and page numbers in the result.
5. Convert again with "Original" size and numbering off, and confirm the PDF pages are unchanged.
6. Try failures: rename a .txt to .pdf (rejected at upload), upload a password-protected PDF (rejected), upload a .exe (rejected).
7. Download from the result card, then check "This session" for the history entry.

## Troubleshooting

| Problem | Fix |
|---|---|
| "LibreOffice is required…" or banner on the page | Install LibreOffice and restart, or set `SOFFICE_PATH` |
| "LibreOffice could not convert this file" | File is corrupted or password-protected. Open it in LibreOffice/Word to confirm, re-save it, upload again |
| "LibreOffice took too long" | Very large file, or LibreOffice is stuck. Close stray `soffice.exe` processes in Task Manager; raise `FILEFUSION_LO_TIMEOUT` |
| `pip install PyMuPDF` fails | Upgrade pip (`python -m pip install -U pip`) and use a 64-bit Python 3.9+ |
| "The content doesn't look like a real .xyz file" | The extension doesn't match the actual content. Re-save in the right format |
| "This PDF is password-protected" | Remove the password in a PDF reader, then re-upload |
| Upload too large | Raise `FILEFUSION_MAX_FILE_MB` / `FILEFUSION_MAX_REQUEST_MB` |
| Port in use | `set FILEFUSION_PORT=5050` then run again |
| Non-Latin characters in TXT/CSV show as boxes | Windows' Arial/Consolas lack some scripts. Convert the file to .docx/.odt and upload that instead |

## Notes and limits

- Word/Excel/PowerPoint fidelity is whatever LibreOffice produces; complex layouts and some fonts can differ from Microsoft Office.
- Choosing a fixed page size (A4/A3/Letter) or a forced orientation redraws each page scaled to fit. Text stays selectable, but links and form fields on PDF pages are not carried over. "Original" size with "Auto" orientation keeps PDF pages untouched.
- Page counts shown before conversion are estimates except for PDFs, images and PPTX.
- State is held in memory in one process (fine for local use). For multi-user hosting, put it behind a proper WSGI server with a single worker, or move session state to shared storage, and add HTTPS and authentication.
- Uploaded files are never executed. Names on disk are random IDs, never the uploaded name. Files are deleted when you clear them, after the session TTL, and on server start.
