"""Upload validation and storage helpers (stdlib only).

Rules (documented in README / DEPLOY-NIPR.md):
- Max 10 MB per file.
- Allowlist of extensions only: pdf, png, jpg, jpeg, gif, txt, docx, xlsx,
  pptx, csv. Everything else (executables, scripts, archives, ...) rejected.
- Files are stored under data/uploads/ with a numeric id prefix and a
  sanitized name. The directory is never served as executable content and
  downloads are served with a safe Content-Disposition filename.
"""
import os
import re

from db import ALLOWED_EXTS, MAX_UPLOAD_BYTES

_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")

# Server-side MIME map: downloads are served from the file extension,
# never from the uploader-supplied multipart Content-Type (which any
# client can lie about).
MIME_BY_EXT = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "txt": "text/plain",
    "docx": "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument."
            "presentationml.presentation",
    "csv": "text/csv",
}


def mime_for_filename(name):
    """MIME type derived server-side from the extension, or a safe default."""
    ext = os.path.splitext(name or "")[1].lower().lstrip(".")
    return MIME_BY_EXT.get(ext, "application/octet-stream")


def safe_filename(name):
    """Strip directories and unsafe characters from an uploaded filename."""
    base = os.path.basename(name or "file")
    base = _SAFE_CHARS.sub("_", base).strip("._")
    return base or "file"


def validate_upload(filename, size):
    """Return (ok, error_message)."""
    if not filename:
        return False, "No file selected."
    if size > MAX_UPLOAD_BYTES:
        return False, "File is too large (max 10 MB)."
    if size <= 0:
        return False, "File is empty."
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    if ext not in ALLOWED_EXTS:
        return False, ("File type '.%s' is not allowed. Allowed types: %s."
                       % (ext or "?", ", ".join(sorted(ALLOWED_EXTS))))
    return True, ""


def store_upload(upload_dir, upload_id, filename, data):
    """Write bytes to data/uploads/<id>_<safe name>. Returns stored name."""
    os.makedirs(upload_dir, exist_ok=True)
    stored = "%d_%s" % (upload_id, safe_filename(filename))
    path = os.path.join(upload_dir, stored)
    with open(path, "wb") as fh:
        fh.write(data)
    return stored


def parse_multipart(body, boundary):
    """Minimal multipart/form-data parser (stdlib only).

    Returns (fields, files) where fields maps name -> str and files maps
    name -> (filename, content_type, bytes). Raises ValueError on bad input.
    """
    if not boundary:
        raise ValueError("Missing multipart boundary.")
    sep = b"--" + boundary.encode("ascii", "ignore")
    parts = body.split(sep)
    fields, files = {}, {}
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        elif part.endswith(b"\n"):
            part = part[:-1]
        head, _, payload = part.partition(b"\r\n\r\n")
        if not head:
            head, _, payload = part.partition(b"\n\n")
        headers = {}
        for line in head.decode("latin-1", "replace").splitlines():
            if ":" in line:
                key, _, val = line.partition(":")
                headers[key.strip().lower()] = val.strip()
        disp = headers.get("content-disposition", "")
        attrs = {}
        for seg in disp.split(";"):
            seg = seg.strip()
            if "=" in seg:
                k, _, v = seg.partition("=")
                attrs[k.strip()] = v.strip().strip('"')
        name = attrs.get("name")
        if not name:
            continue
        filename = attrs.get("filename")
        if filename is not None:
            files[name] = (filename,
                           headers.get("content-type",
                                       "application/octet-stream"),
                           payload)
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files
