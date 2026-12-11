"""LAN file library on port 2137.

- Host mode: connections from this Mac itself (loopback) see/download/manage
  every file. No login.
- User mode: connections from the LAN are basic users. Each browser gets an
  unguessable identity cookie (no registration/password). Users see and can
  download host files plus their own files only.
"""

import hashlib
import io
import ipaddress
import mimetypes
import os
import queue
import re
import secrets
import shutil
import sqlite3
import socket
import threading
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    request,
    render_template,
    Response,
    send_file,
    session,
    url_for,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PORT = 2137
CHUNK_SIZE = 1024 * 1024


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def is_loopback_ip(value):
    if not value:
        return False
    value = value.strip().lower()
    if value.startswith("::ffff:"):
        value = value[7:]
    if value == "::1":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def request_hostname():
    """Hostname part of the Host header (no port, no IPv6 brackets)."""
    host = (request.host or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else host.strip("[]")
    return host.split(":")[0]


def clean_text(value, max_length):
    value = (value or "").replace("\x00", " ")
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:max_length].strip()


def sanitize_original_name(raw_name):
    name = (raw_name or "").replace("\\", "/")
    name = Path(name).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    if not name or name in {".", ".."}:
        return "upload"
    if len(name) > 255:
        suffix = Path(name).suffix[:16]
        stem = Path(name).stem[:max(1, 255 - len(suffix))]
        name = stem + suffix
    return name


COMMON_FILE_EXTENSIONS = {
    "txt", "pdf", "png", "jpg", "jpeg", "gif", "webp", "svg", "mp3", "mp4",
    "mov", "mkv", "avi", "zip", "tar", "gz", "bz2", "xz", "7z", "rar",
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "json", "xml",
    "html", "htm", "md", "log", "py", "js", "css", "bin", "exe", "dmg",
    "pkg", "iso", "odt", "ods", "heic", "wav", "flac", "ogg",
}


def effective_filename(typed_name, source_name):
    """Filename built from a typed name plus the source file's ending.

    The typed name rewrites the file name but keeps the original ending
    (e.g. typing "Holiday Pic.jpg" for a .png file gives "Holiday Pic.png";
    typing "Report.txt" for a .txt file stays "Report.txt"). A blank typed
    name restores the source (originally uploaded) name.
    """
    source = sanitize_original_name(source_name)
    ext = Path(source).suffix
    typed = re.sub(r"[\x00-\x1f\x7f/\\]+", " ", typed_name or "")
    typed = re.sub(r"\s+", " ", typed).strip().strip(".")
    if not typed:
        return source
    if ext:
        suffix = Path(typed).suffix
        if suffix and (
            suffix.lower() == ext.lower()
            or suffix[1:].lower() in COMMON_FILE_EXTENSIONS
        ):
            typed = Path(typed).stem.strip().strip(".")
    if not typed:
        return source
    if len(typed) + len(ext) > 255:
        typed = typed[:max(1, 255 - len(ext))].rstrip(" .")
    return typed + ext if typed else source


ZIP_STORED_EXTENSIONS = {
    ".zip", ".gz", ".bz2", ".xz", ".7z", ".rar", ".jpg", ".jpeg", ".png",
    ".gif", ".webp", ".mp4", ".mov", ".mkv", ".mp3", ".aac", ".opus",
}


def zip_entry_name(display_name, taken):
    """A safe, unique entry name for the host ZIP download."""
    name = re.sub(r"[\x00-\x1f\x7f/\\]+", " ", display_name or "")
    name = re.sub(r"\s+", " ", name).strip().strip(".")
    if not name or name.lower() == "_manifest.txt":
        name = "file"
    path = Path(name)
    stem = path.stem or name
    suffix = path.suffix if path.stem else ""
    if len(stem) + len(suffix) > 180:
        stem = stem[:max(1, 180 - len(suffix))]
    candidate = stem + suffix
    counter = 2
    while candidate.lower() in taken:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    taken.add(candidate.lower())
    return candidate


def zip_date_time(value):
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return (1980, 1, 1, 0, 0, 0)
    if parsed.year < 1980:
        parsed = parsed.replace(year=1980, month=1, day=1, hour=0, minute=0, second=0)
    return parsed.timetuple()[:6]


class _QueueWriter(io.RawIOBase):
    """Write-only sink feeding a bounded queue (for streaming responses)."""

    def __init__(self):
        super().__init__()
        self.queue = queue.Queue(maxsize=32)

    def writable(self):
        return True

    def write(self, data):
        chunk = bytes(data)
        if chunk:
            self.queue.put(chunk)
        return len(chunk)


def get_local_ips():
    ips = set()
    # NOTE: do not resolve gethostname() here — on macOS the .local name can
    # block for seconds in mDNS and then fail. The routing trick below is
    # instant and finds the primary LAN address.
    # Ask the routing table which local address would be used for LAN traffic.
    for target in ("192.168.0.1", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 80))
                ips.add(sock.getsockname()[0])
            break
        except OSError:
            continue
    return {ip for ip in ips if ip and not is_loopback_ip(ip)}


LOCAL_IPS = get_local_ips()
LOCAL_HOSTNAMES = {
    socket.gethostname().lower(),
    f"{socket.gethostname().lower()}.local",
}


def primary_lan_ip():
    private = []
    for ip in sorted(LOCAL_IPS):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_private and not addr.is_loopback:
            private.append(ip)
    return private[0] if private else (sorted(LOCAL_IPS)[0] if LOCAL_IPS else None)


def create_app(test_config=None):
    app = Flask(__name__)

    data_dir = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
    upload_dir = data_dir / "uploads"
    data_dir.mkdir(parents=True, exist_ok=True)
    upload_dir.mkdir(parents=True, exist_ok=True)

    app.config.update(
        DATA_DIR=str(data_dir),
        UPLOAD_DIR=str(upload_dir),
        DATABASE=str(data_dir / "app.db"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME="file_library_session",
        MAX_CONTENT_LENGTH=None,  # any size, per requirements
    )

    # Persistent secret so sessions/identities survive restarts. Back up
    # data/secret.key together with the database and uploads.
    secret = os.environ.get("SECRET_KEY")
    if not secret:
        secret_path = data_dir / "secret.key"
        if secret_path.exists():
            secret = secret_path.read_text(encoding="utf-8").strip()
        if not secret:
            secret = secrets.token_hex(32)
            secret_path.write_text(secret + "\n", encoding="utf-8")
            try:
                secret_path.chmod(0o600)
            except OSError:
                pass
    app.config["SECRET_KEY"] = secret

    extra_hosts = {
        h.strip().lower()
        for h in os.environ.get("ALLOWED_HOSTS", "").split(",")
        if h.strip()
    }

    if test_config:
        app.config.update(test_config)
        # Tests may point DATA_DIR elsewhere; honour it and make the folders.
        data_dir = Path(app.config["DATA_DIR"])
        upload_dir = data_dir / "uploads"
        data_dir.mkdir(parents=True, exist_ok=True)
        upload_dir.mkdir(parents=True, exist_ok=True)
        app.config["UPLOAD_DIR"] = str(upload_dir)
        app.config["DATABASE"] = str(data_dir / "app.db")

    # ------------------------------------------------------------------ DB
    def get_db():
        if "db" not in g:
            conn = sqlite3.connect(app.config["DATABASE"])
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            g.db = conn
        return g.db

    @app.teardown_appcontext
    def close_db(_exc=None):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def init_db():
        db = get_db()
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS identities (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                owner_type TEXT NOT NULL CHECK (owner_type IN ('host', 'user')),
                owner_id TEXT,
                uploaded_by_label TEXT NOT NULL,
                source_name TEXT,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL UNIQUE,
                size_bytes INTEGER NOT NULL,
                mime_type TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_files_owner
                ON files (owner_type, owner_id);
            """
        )
        # --- one-time migrations for databases created by earlier versions.
        # `source_name` is the immutable originally-uploaded name; the typed
        # name now rewrites `original_name` (keeping the source ending).
        file_cols = {row["name"] for row in db.execute("PRAGMA table_info(files)")}
        if "source_name" not in file_cols:
            db.execute("ALTER TABLE files ADD COLUMN source_name TEXT")
            file_cols.add("source_name")
        db.execute(
            "UPDATE files SET source_name = original_name "
            "WHERE source_name IS NULL OR TRIM(source_name) = ''"
        )
        if "short_name" in file_cols:
            old_short = db.execute(
                "SELECT id, original_name, short_name FROM files "
                "WHERE short_name IS NOT NULL AND TRIM(short_name) <> ''"
            ).fetchall()
            for row in old_short:
                db.execute(
                    "UPDATE files SET original_name = ?, short_name = NULL WHERE id = ?",
                    (effective_filename(row["short_name"], row["original_name"]), row["id"]),
                )
        if "uploaded_by_label" in file_cols:
            db.execute(
                "UPDATE files SET uploaded_by_label = 'A user' WHERE owner_type = 'user'"
            )
        if "download_count" in file_cols:
            db.execute("UPDATE files SET download_count = 0")
        identity_cols = {
            row["name"] for row in db.execute("PRAGMA table_info(identities)")
        }
        if "display_name" in identity_cols:
            # Visitor names were removed; clear any legacy values.
            db.execute("UPDATE identities SET display_name = NULL WHERE display_name IS NOT NULL")
        db.commit()

    # ------------------------------------------------------------- helpers
    def current_is_host():
        return is_loopback_ip(request.remote_addr)

    def csrf_token():
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
            session.permanent = True
        return token

    def ensure_identity(create=True):
        """Return identity row dict for a LAN user, or None for the host."""
        if current_is_host():
            return None
        identity_id = session.get("identity_id")
        if identity_id:
            row = get_db().execute(
                "SELECT * FROM identities WHERE id = ?", (identity_id,)
            ).fetchone()
            if row is not None:
                # Refresh last_seen at most every 10 minutes so live-update
                # polling does not hammer the database with writes.
                try:
                    last_seen = datetime.fromisoformat(
                        (row["last_seen_at"] or "").replace("Z", "+00:00")
                    )
                except ValueError:
                    last_seen = None
                if last_seen is None or (
                    datetime.now(timezone.utc) - last_seen > timedelta(minutes=10)
                ):
                    get_db().execute(
                        "UPDATE identities SET last_seen_at = ? WHERE id = ?",
                        (utc_now_iso(), identity_id),
                    )
                    get_db().commit()
                return dict(row)
        if not create:
            return None
        identity_id = uuid.uuid4().hex
        now = utc_now_iso()
        get_db().execute(
            "INSERT INTO identities (id, created_at, last_seen_at) VALUES (?, ?, ?)",
            (identity_id, now, now),
        )
        get_db().commit()
        session["identity_id"] = identity_id
        session.permanent = True
        return {
            "id": identity_id,
            "created_at": now,
            "last_seen_at": now,
        }

    def uploader_label(row):
        # No visitor names any more: users are anonymous to each other and
        # appear simply as "A user" (the host sees which column they are in).
        return "Host" if row["owner_type"] == "host" else "A user"

    def can_access(row, create_identity=False):
        if current_is_host():
            return True
        if row["owner_type"] == "host":
            return True
        identity = ensure_identity(create=create_identity)
        return bool(identity and row["owner_id"] == identity["id"])

    def fetch_visible_files():
        sql = "SELECT f.* FROM files f "
        if current_is_host():
            sql += "ORDER BY f.rowid DESC"
            rows = get_db().execute(sql).fetchall()
        else:
            identity = ensure_identity(create=True)
            sql += (
                "WHERE f.owner_type = 'host' OR f.owner_id = ? "
                "ORDER BY f.rowid DESC"
            )
            rows = get_db().execute(sql, (identity["id"],)).fetchall()
        files = [dict(r) for r in rows]
        for f in files:
            f["uploader_label"] = uploader_label(f)
        return files

    def visible_signature(files):
        """Hash of exactly the files this requester can see.

        Used for live updates: a user's signature only changes when host
        files or their own file change, so other users' activity neither
        appears nor leaks timing/filenames to them.
        """
        digest = hashlib.sha256()
        for f in files:
            parts = [
                f["id"], f["owner_type"], f["owner_id"] or "",
                f["original_name"], str(f["size_bytes"]), f["created_at"],
            ]
            digest.update("\x1f".join(parts).encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()

    def library_context():
        is_host = current_is_host()
        identity = None if is_host else ensure_identity(create=True)
        files = fetch_visible_files()
        host_files = [f for f in files if f["owner_type"] == "host"]
        if is_host:
            user_files = [f for f in files if f["owner_type"] == "user"]
            my_files = []
        else:
            my_files = [
                f for f in files
                if f["owner_type"] == "user" and f["owner_id"] == identity["id"]
            ]
            user_files = my_files
        return {
            "is_host": is_host,
            "identity": identity,
            "my_files": my_files,
            "host_files": host_files,
            "user_files": user_files,
            "all_files": files,
            "library_version": visible_signature(files),
        }

    def is_xhr():
        return request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def upload_error(message, status=400):
        if is_xhr():
            return jsonify(ok=False, error=message), status
        flash(message, "error")
        return redirect(url_for("index"))

    # ------------------------------------------------------- request hooks
    @app.before_request
    def validate_host_header():
        hostname = request_hostname()
        if not hostname:
            abort(400, description="Missing Host header")
        allowed = (
            hostname in extra_hosts
            or hostname in LOCAL_IPS
            or hostname in LOCAL_HOSTNAMES
            or hostname == "localhost"
            or hostname.endswith(".localhost")
            or hostname.endswith(".local")
        )
        if not allowed:
            try:
                ipaddress.ip_address(hostname)
                allowed = True  # any IP literal the user typed to reach us
            except ValueError:
                allowed = False
        if not allowed:
            abort(403, description="Host not allowed")

    @app.before_request
    def validate_csrf_and_origin():
        if request.method != "POST":
            return
        origin = request.headers.get("Origin")
        if origin:
            origin_host = (urlparse(origin).hostname or "").lower()
            if origin_host and origin_host != request_hostname():
                abort(403, description="Bad Origin")
        expected = session.get("csrf_token")
        supplied = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token")
            or ""
        )
        if not expected or not secrets.compare_digest(expected, supplied):
            abort(403, description="Invalid CSRF token")

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self'; script-src 'self'; base-uri 'self'; "
            "form-action 'self'",
        )
        if request.path.startswith("/download/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(404)
    def not_found(_error):
        return "404 — File not found.", 404

    # ---------------------------------------------------------- template fx
    @app.template_filter("filesize")
    def filesize_filter(num_bytes):
        size = float(num_bytes or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} TB"

    @app.template_filter("datetimeformat")
    def datetime_filter(value):
        if not value:
            return ""
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")

    # ---------------------------------------------------------------- routes
    @app.get("/")
    def index():
        return render_template(
            "index.html",
            **library_context(),
            lan_ip=primary_lan_ip(),
            csrf_token=csrf_token(),
        )

    @app.get("/api/library-version")
    def library_version():
        """Tiny poll endpoint for live updates (visible-files signature)."""
        ctx = library_context()
        response = jsonify(version=ctx["library_version"], host=ctx["is_host"])
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/file-columns")
    def file_columns():
        """Fresh ZIP-row + file-columns fragment for live updates."""
        ctx = library_context()
        html = render_template("_library.html", **ctx, csrf_token=csrf_token())
        response = Response(html, mimetype="text/html")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Library-Version"] = ctx["library_version"]
        return response

    @app.post("/upload")
    def upload():
        is_host = current_is_host()
        identity = None if is_host else ensure_identity(create=True)

        uploaded = request.files.get("file")
        if uploaded is None or not uploaded.filename:
            return upload_error("Please choose a file first.")

        source_name = sanitize_original_name(uploaded.filename)
        typed_name = request.form.get("file_name")
        if typed_name is None:
            typed_name = request.form.get("short_name", "")
        display_name = effective_filename(typed_name, source_name)

        suffix_match = re.search(r"(\.[A-Za-z0-9]{1,15})$", source_name)
        suffix = suffix_match.group(1).lower() if suffix_match else ""
        stored_name = uuid.uuid4().hex + suffix
        tmp_path = upload_dir / f".tmp-{uuid.uuid4().hex}"
        final_path = upload_dir / stored_name

        size = 0
        try:
            with open(tmp_path, "wb") as out:
                shutil.copyfileobj(uploaded.stream, out, length=CHUNK_SIZE)
            size = tmp_path.stat().st_size
            if size == 0:
                tmp_path.unlink(missing_ok=True)
                return upload_error("That file is empty.")
            tmp_path.replace(final_path)
        except OSError:
            tmp_path.unlink(missing_ok=True)
            return upload_error("Could not save the uploaded file.", 500)

        mime_type = (
            mimetypes.guess_type(source_name)[0]
            or uploaded.mimetype
            or "application/octet-stream"
        )
        if is_host:
            owner_type, owner_id, label = "host", None, "Host"
        else:
            owner_type, owner_id = "user", identity["id"]
            label = "A user"

        file_id = uuid.uuid4().hex
        replaced_stored_names = []
        replaced = False
        try:
            db = get_db()
            if not is_host:
                # A basic user keeps exactly one file: uploading a new one
                # overrides their previous file (rows removed here, files
                # removed from disk after the commit below).
                old_rows = db.execute(
                    "SELECT stored_name FROM files "
                    "WHERE owner_type = 'user' AND owner_id = ?",
                    (owner_id,),
                ).fetchall()
                replaced_stored_names = [r["stored_name"] for r in old_rows]
                replaced = bool(replaced_stored_names)
                db.execute(
                    "DELETE FROM files WHERE owner_type = 'user' AND owner_id = ?",
                    (owner_id,),
                )
            db.execute(
                "INSERT INTO files (id, owner_type, owner_id, uploaded_by_label,"
                " source_name, original_name, stored_name, size_bytes, mime_type,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    file_id, owner_type, owner_id, label,
                    source_name, display_name, stored_name, size, mime_type,
                    utc_now_iso(),
                ),
            )
            db.commit()
        except sqlite3.Error:
            get_db().rollback()
            final_path.unlink(missing_ok=True)
            return upload_error("Could not save the file information.", 500)

        for old_stored_name in replaced_stored_names:
            old_path = (upload_dir / old_stored_name).resolve()
            if old_path.parent == upload_dir.resolve():
                try:
                    old_path.unlink(missing_ok=True)
                except OSError:
                    print(f"Warning: could not remove replaced file {old_stored_name}")

        shown = display_name
        if is_xhr():
            return jsonify(ok=True, id=file_id, name=shown, replaced=replaced), 201
        if replaced:
            flash(f"Uploaded “{shown}”, replacing your previous file.", "success")
        else:
            flash(f"Uploaded “{shown}”.", "success")
        return redirect(url_for("index"))

    @app.get("/download/<file_id>")
    def download(file_id):
        row = get_db().execute(
            "SELECT * FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        if row is None:
            abort(404)
        row = dict(row)
        if not can_access(row):
            abort(404)  # do not reveal that someone else's file exists

        stored_path = (upload_dir / row["stored_name"]).resolve()
        if stored_path.parent != upload_dir.resolve() or not stored_path.is_file():
            abort(404)

        return send_file(
            stored_path,
            as_attachment=True,
            download_name=row["original_name"],
            mimetype=row["mime_type"] or "application/octet-stream",
            conditional=True,
        )

    @app.get("/download-all.zip")
    def download_all_zip():
        """Host only: stream every file in the library as one ZIP."""
        if not current_is_host():
            abort(404)
        rows = get_db().execute(
            "SELECT f.* FROM files f ORDER BY f.rowid ASC"
        ).fetchall()

        taken = {"_manifest.txt"}
        included = []  # (row, stored_path)
        manifest_rows = []
        for raw in rows:
            row = dict(raw)
            row["uploader_label"] = uploader_label(row)
            stored_path = (upload_dir / row["stored_name"]).resolve()
            if stored_path.parent != upload_dir.resolve() or not stored_path.is_file():
                manifest_rows.append((row, None))
                continue
            row["zip_entry"] = zip_entry_name(row["original_name"], taken)
            included.append((row, stored_path))
            manifest_rows.append((row, row["zip_entry"]))

        if not included:
            flash("No files to download yet.", "error")
            return redirect(url_for("index"))

        def clean_field(value):
            return re.sub(r"[\t\r\n]+", " ", str(value or "")).strip()

        manifest_lines = [
            "All files downloaded from File Library",
            "",
            "zip entry\tsent by\tfile name\tuploaded\tbytes",
        ]
        for row, entry in manifest_rows:
            manifest_lines.append(
                "\t".join(
                    [
                        entry or "(missing on disk - skipped)",
                        clean_field(row["uploader_label"]),
                        clean_field(row["original_name"]),
                        clean_field(row["created_at"]),
                        str(row["size_bytes"]),
                    ]
                )
            )
        manifest_text = "\n".join(manifest_lines) + "\n"

        writer = _QueueWriter()
        errors = []

        def produce():
            try:
                with zipfile.ZipFile(
                    writer,
                    mode="w",
                    compression=zipfile.ZIP_DEFLATED,
                    allowZip64=True,
                ) as archive:
                    manifest_info = zipfile.ZipInfo("_manifest.txt")
                    manifest_info.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(manifest_info, manifest_text)
                    for row, stored_path in included:
                        ext = Path(row["original_name"]).suffix.lower()
                        info = zipfile.ZipInfo(
                            row["zip_entry"],
                            date_time=zip_date_time(row["created_at"]),
                        )
                        info.compress_type = (
                            zipfile.ZIP_STORED
                            if ext in ZIP_STORED_EXTENSIONS
                            else zipfile.ZIP_DEFLATED
                        )
                        info.external_attr = 0o644 << 16
                        with open(stored_path, "rb") as src, archive.open(
                            info, mode="w", force_zip64=True
                        ) as dest:
                            shutil.copyfileobj(src, dest, length=CHUNK_SIZE)
            except Exception as exc:  # surfaced to the client as a truncated ZIP
                errors.append(exc)
            finally:
                writer.queue.put(None)

        thread = threading.Thread(target=produce, daemon=True)
        thread.start()

        def generate():
            while True:
                chunk = writer.queue.get()
                if chunk is None:
                    break
                yield chunk
            thread.join()
            if errors:
                raise RuntimeError("Could not build ZIP archive") from errors[0]

        response = Response(generate(), mimetype="application/zip")
        response.headers["Content-Disposition"] = 'attachment; filename="all-files.zip"'
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/files/<file_id>/rename")
    def rename(file_id):
        row = get_db().execute(
            "SELECT * FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        if row is None or not can_access(dict(row)):
            abort(404)
        # Only the owner (or host) may rename, not just any user who can
        # download a host file.
        if not current_is_host() and dict(row)["owner_type"] == "host":
            abort(404)
        typed_name = request.form.get("file_name")
        if typed_name is None:
            typed_name = request.form.get("short_name", "")
        row = dict(row)
        source_name = row.get("source_name") or row["original_name"]
        new_name = effective_filename(typed_name, source_name)
        get_db().execute(
            "UPDATE files SET original_name = ? WHERE id = ?", (new_name, file_id)
        )
        get_db().commit()
        flash("File name saved.", "success")
        return redirect(url_for("index"))

    @app.post("/files/<file_id>/delete")
    def delete(file_id):
        row = get_db().execute(
            "SELECT * FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        if row is None or not can_access(dict(row)):
            abort(404)
        if not current_is_host() and dict(row)["owner_type"] == "host":
            abort(404)
        row = dict(row)
        stored_path = (upload_dir / row["stored_name"]).resolve()
        if stored_path.parent == upload_dir.resolve():
            try:
                stored_path.unlink(missing_ok=True)
            except OSError:
                flash("Could not delete the file from disk.", "error")
                return redirect(url_for("index"))
        get_db().execute("DELETE FROM files WHERE id = ?", (file_id,))
        get_db().commit()
        flash("File deleted.", "success")
        return redirect(url_for("index"))

    @app.get("/healthz")
    def healthz():
        return jsonify(ok=True, host=current_is_host())

    with app.app_context():
        init_db()

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", str(DEFAULT_PORT)))
    host = os.environ.get("HOST", "0.0.0.0")
    lan_ip = primary_lan_ip()
    print("File Library")
    print(f"  Host (this Mac):  http://localhost:{port}")
    if lan_ip:
        print(f"  Users (LAN):      http://{lan_ip}:{port}")
    print("  Press Ctrl+C to stop.")
    app.run(host=host, port=port, threaded=True)
