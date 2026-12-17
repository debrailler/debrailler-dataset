"""Open or validate a private sidecar for one local JPEG or PNG."""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import struct
import tempfile
from threading import Lock
from urllib.parse import urlsplit
import webbrowser

MAX_IMAGE_BYTES = 96 * 1024**2
MAX_IMAGE_PIXELS = 52_000_000
MAX_LABEL_BYTES = 4 * 1024**2
MAX_REGIONS, MAX_CELLS = 400, 16_000
SCHEMA = 1
LABEL_TYPES = ("unreviewed", "full", "region_only", "negative")
RAW_BRAILLE = re.compile(r"[ \n\u2800-\u283f]*\Z")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_limited(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path.name}: file exceeds {limit:,} bytes")
    return raw


def exif_orientation(raw: bytes) -> int:
    """Read the TIFF IFD0 orientation, ignoring unrelated metadata."""
    if raw[:2] not in (b"II", b"MM") or len(raw) < 8:
        return 1
    endian = "<" if raw[:2] == b"II" else ">"
    if struct.unpack_from(endian + "H", raw, 2)[0] != 42:
        return 1
    ifd = struct.unpack_from(endian + "I", raw, 4)[0]
    if ifd + 2 > len(raw):
        return 1
    count = struct.unpack_from(endian + "H", raw, ifd)[0]
    if ifd + 2 + count * 12 > len(raw):
        return 1
    for at in range(ifd + 2, ifd + 2 + count * 12, 12):
        if struct.unpack_from(endian + "HHI", raw, at) == (0x0112, 3, 1):
            value = struct.unpack_from(endian + "H", raw, at + 8)[0]
            return value if 1 <= value <= 8 else 1
    return 1


def image_dimensions(data: bytes) -> tuple[str, int, int]:
    """Get upright dimensions from image metadata; browser decodes the pixels."""
    orient = 1
    width = height = 0
    if data.startswith(PNG_MAGIC):
        mime = "image/png"
        if len(data) < 33 or data[8:16] != b"\x00\x00\x00\x0dIHDR":
            raise ValueError("Invalid PNG header")
        width, height = struct.unpack_from(">II", data, 16)
        at = 8
        while at + 12 <= len(data):
            size, kind = struct.unpack_from(">I4s", data, at)
            end = at + 12 + size
            if end > len(data):
                raise ValueError("Truncated PNG chunk")
            if kind == b"acTL":
                raise ValueError("Animated PNG is not supported; use a single still image")
            if kind == b"eXIf":
                orient = exif_orientation(data[at + 8 : end - 4])
            if kind == b"IEND":
                break
            at = end
        else:
            raise ValueError("PNG end marker not found")
    elif data.startswith(b"\xff\xd8"):
        mime = "image/jpeg"
        at = 2
        while at < len(data) and data[at] == 0xFF:
            while at < len(data) and data[at] == 0xFF:
                at += 1
            if at >= len(data):
                break
            marker = data[at]
            at += 1
            if marker in (0xD9, 0xDA):
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            if at + 2 > len(data):
                raise ValueError("Truncated JPEG segment")
            size = struct.unpack_from(">H", data, at)[0]
            end = at + size
            if size < 2 or end > len(data):
                raise ValueError("Invalid JPEG segment length")
            if marker == 0xE1 and data[at + 2 : at + 8] == b"Exif\0\0":
                orient = exif_orientation(data[at + 8 : end])
            if marker in JPEG_SOF and size >= 8:
                height, width = struct.unpack_from(">HH", data, at + 3)
            at = end
    else:
        raise ValueError("Choose a local JPEG or PNG still image")
    if min(width, height) < 1 or width * height > MAX_IMAGE_PIXELS:
        raise ValueError("Image dimensions are missing or exceed 52 megapixels")
    if orient in (5, 6, 7, 8):
        width, height = height, width
    return mime, width, height


def exact_keys(obj, keys: set[str], context: str) -> None:
    if not isinstance(obj, dict) or set(obj) != keys:
        raise ValueError(f"{context}: expected fields {', '.join(sorted(keys))}")


def validate_box(box, width: int, height: int, context: str) -> None:
    if not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box):
        raise ValueError(f"{context}: expected four integer pixel edges")
    l, t, r, b = box
    if not (0 <= l < r <= width and 0 <= t < b <= height):
        raise ValueError(f"{context}: box is degenerate or outside the image")


def validate_document(doc, image: dict) -> None:
    exact_keys(doc, {"schema_version", "image", "label_type", "transcript", "regions"}, "Sidecar")
    if type(doc["schema_version"]) is not int or doc["schema_version"] != SCHEMA:
        raise ValueError("Unsupported sidecar version")
    exact_keys(doc["image"], {"name", "width", "height", "sha256"}, "Image")
    if (
        any(type(doc["image"][key]) is not type(value) or doc["image"][key] != value for key, value in image.items())
    ):
        raise ValueError("Sidecar belongs to a different image, filename or orientation")
    label = doc["label_type"]
    if label not in LABEL_TYPES:
        raise ValueError("Unknown label type")
    transcript = doc["transcript"]
    if not isinstance(transcript, str) or not RAW_BRAILLE.fullmatch(transcript):
        raise ValueError("Transcript must contain only six-dot Unicode Braille, spaces and newlines")
    regions = doc["regions"]
    if not isinstance(regions, list) or len(regions) > MAX_REGIONS:
        raise ValueError(f"Expected at most {MAX_REGIONS} regions")
    count = 0
    for i, region in enumerate(regions, 1):
        where = f"Region {i}"
        exact_keys(region, {"box", "cells"}, where)
        validate_box(region["box"], image["width"], image["height"], where)
        cells = region["cells"]
        if not isinstance(cells, list):
            raise ValueError(f"{where}: cells must be an array")
        count += len(cells)
        if count > MAX_CELLS:
            raise ValueError(f"Expected at most {MAX_CELLS:,} cells")
        l, t, r, b = region["box"]
        for j, cell in enumerate(cells, 1):
            cwhere = f"{where}, cell {j}"
            exact_keys(cell, {"box", "mask"}, cwhere)
            validate_box(cell["box"], image["width"], image["height"], cwhere)
            cl, ct, cr, cb = cell["box"]
            if not (l <= cl < cr <= r and t <= ct < cb <= b):
                raise ValueError(f"{cwhere}: box is outside its region")
            if type(cell["mask"]) is not int or not 1 <= cell["mask"] <= 63:
                raise ValueError(f"{cwhere}: mask must be between 1 and 63")
    has_transcript = bool(transcript.strip(" \n\u2800"))
    if label == "full" and not (count or has_transcript):
        raise ValueError("Full labels need at least one cell or a Braille transcript")
    if label == "region_only" and (not regions or count or transcript):
        raise ValueError("Region-only labels need regions and no cells or transcript")
    if label == "negative" and (regions or transcript):
        raise ValueError("A confirmed negative cannot have regions or a transcript")


def default_document(image: dict) -> dict:
    return {"schema_version": SCHEMA, "image": image.copy(), "label_type": "unreviewed", "transcript": "", "regions": []}


def decode_json(data: bytes):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    return json.loads(data.decode("utf-8"), object_pairs_hook=pairs)


def atomic_write(path: Path, data: bytes) -> None:
    """Replace the sidecar only after a fully flushed private temporary file."""
    fd, name = tempfile.mkstemp(prefix=".braille-label-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class Project:
    def __init__(self, path: Path, sidecar: Path | None = None):
        self.path = path.expanduser().absolute()
        if not self.path.is_file():
            raise ValueError("Choose an existing local image file")
        self.labels = (
            sidecar.expanduser().absolute()
            if sidecar is not None
            else self.path.with_name(self.path.name + ".labels.json")
        )
        if self.labels.suffix.lower() != ".json" or self.labels.is_symlink() or self.labels.resolve() == self.path.resolve():
            raise ValueError("Sidecar must be a separate, non-symlink .json file")
        if not self.labels.parent.is_dir():
            raise ValueError("Sidecar parent directory does not exist")
        if self.labels.exists() and not self.labels.is_file():
            raise ValueError("Sidecar is not a regular file")
        self.data = read_limited(self.path, MAX_IMAGE_BYTES)
        self.mime, width, height = image_dimensions(self.data)
        self.image = {"name": self.path.name, "width": width, "height": height, "sha256": sha256(self.data)}
        self.lock = Lock()

    def read(self, *, require: bool = False) -> tuple[dict, str | None]:
        if self.labels.is_symlink() or (self.labels.exists() and not self.labels.is_file()):
            raise ValueError("Sidecar is not a regular, non-symlink file")
        try:
            raw = read_limited(self.labels, MAX_LABEL_BYTES)
        except FileNotFoundError:
            if require:
                raise ValueError("No saved sidecar yet") from None
            return default_document(self.image), None
        doc = decode_json(raw)
        validate_document(doc, self.image)
        return doc, sha256(raw)

    def save(self, doc, revision) -> str:
        validate_document(doc, self.image)
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)):
            raise ValueError("Invalid prior sidecar revision")
        raw = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        if len(raw) > MAX_LABEL_BYTES:
            raise ValueError("Sidecar is too large")
        with self.lock:
            _, current = self.read()
            if revision != current:
                raise StaleEdit("Sidecar changed. Reload before saving; the newer file was kept.")
            if not self.path.is_file() or sha256(read_limited(self.path, MAX_IMAGE_BYTES)) != self.image["sha256"]:
                raise StaleEdit("The source image changed. Reopen the editor before saving.")
            atomic_write(self.labels, raw)
        return sha256(raw)


class StaleEdit(ValueError):
    pass


def make_server(project: Project, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    html = Path(__file__).with_name("index.html").read_bytes()
    script_hash = inline_hash(html, b"script")
    style_hash = inline_hash(html, b"style")
    csp = (
        "default-src 'none'; script-src " + script_hash
        + "; style-src " + style_hash
        + "; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    route = "/" + secrets.token_urlsafe(24) + "/"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, code: int, mime: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", csp)
            self.end_headers()
            self.wfile.write(data)

        def reply_json(self, code: int, obj: dict) -> None:
            self.respond(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode())

        def permitted(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if not self.permitted():
                self.reply_json(403, {"error": "Loopback host required"})
            elif path == route:
                self.respond(200, "text/html; charset=utf-8", html)
            elif path == route + "photo":
                self.respond(200, project.mime, project.data)
            elif path == route + "state":
                try:
                    doc, revision = project.read()
                    self.reply_json(200, {"document": doc, "revision": revision})
                except (ValueError, OSError, RecursionError) as exc:
                    self.reply_json(400, {"error": str(exc)})
            else:
                self.reply_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (
                not self.permitted() or self.headers.get("Origin") != origin
                or self.headers.get("X-Labeler-Request") != "1"
            ):
                self.reply_json(403, {"error": "Same-session request required"})
                return
            if urlsplit(self.path).path != route + "save":
                self.reply_json(404, {"error": "Not found"})
                return
            if self.headers.get("Content-Type") != "application/json":
                self.reply_json(415, {"error": "Expected JSON"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_LABEL_BYTES + 1024:
                    raise ValueError("Invalid request size")
                payload = decode_json(self.rfile.read(size))
                exact_keys(payload, {"document", "revision"}, "Request")
                self.reply_json(200, {"revision": project.save(payload["document"], payload["revision"])})
            except StaleEdit as exc:
                self.reply_json(409, {"error": str(exc)})
            except (ValueError, OSError, RecursionError) as exc:
                self.reply_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, f"http://127.0.0.1:{server.server_port}{route}"


def inline_hash(html: bytes, element: bytes) -> str:
    body = html.split(b"<" + element + b">", 1)[1].split(b"</" + element + b">", 1)[0]
    digest = base64.b64encode(hashlib.sha256(body).digest()).decode()
    return f"'sha256-{digest}'"


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="command", required=True)
    for name in ("edit", "validate"):
        sub = modes.add_parser(name)
        sub.add_argument("photo", type=Path)
        sub.add_argument("--labels", type=Path, help="Override the local sidecar path")
        if name == "edit":
            sub.add_argument("--port", type=int, default=0, help="Loopback port (default: choose a free port)")
            sub.add_argument("--no-browser", action="store_true", help="Print the local URL without opening it")
    args = cli.parse_args()
    try:
        project = Project(args.photo, args.labels)
        if args.command == "validate":
            doc, _ = project.read(require=True)
            count = sum(len(r["cells"]) for r in doc["regions"])
            print(f"Valid {doc['label_type']} sidecar: {len(doc['regions'])} regions, {count} cells")
            return
        project.read()
        server, url = make_server(project, args.port)
        with server:
            print(f"Labeler (local only): {url}", flush=True)
            print(f"Sidecar: {project.labels}", flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (ValueError, OSError, OverflowError) as exc:
        cli.exit(1, f"Labeler: {exc}\n")


if __name__ == "__main__":
    main()
