import copy
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from urllib.parse import urlsplit
import zlib

from labeler.__main__ import (
    Project, StaleEdit, image_dimensions, make_server, validate_document,
)


def chunk(kind, data=b""):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def fixture_png(width=40, height=28, *, orientation=1):
    raw = b"\x89PNG\r\n\x1a\n"
    raw += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    if orientation != 1:
        tiff = b"II" + struct.pack("<HIH", 42, 8, 1)
        tiff += struct.pack("<HHIH", 0x0112, 3, 1, orientation) + b"\0\0" + b"\0" * 4
        raw += chunk(b"eXIf", tiff)
    data = b"".join(b"\0" + (b"\xf5\xf5\xf5" if y % 2 else b"\x80\x99\xac") * width for y in range(height))
    return raw + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND")


class LabelerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.photo = Path(self.temp.name) / "photo with spaces.png"
        self.original = fixture_png()
        self.photo.write_bytes(self.original)
        self.project = Project(self.photo)

    def test_roundtrip_validates_from_cli(self):
        doc, rev = self.project.read()
        self.assertIsNone(rev)
        self.assertEqual(doc["label_type"], "unreviewed")
        self.assertFalse(self.project.labels.exists())
        doc.update(label_type="full", transcript="⠃ ⠭\n⠉",
                   regions=[{"box":[1,2,38,27],"cells":[{"box":[2,3,7,9],"mask":3}]}])
        self.assertEqual(self.project.save(doc, rev), hashlib.sha256(self.project.labels.read_bytes()).hexdigest())
        self.assertEqual(Project(self.photo).read(require=True)[0], doc)
        self.assertEqual(self.photo.read_bytes(), self.original)
        self.assertEqual(self.project.labels.stat().st_mode & 0o777, 0o600)
        result = subprocess.run([sys.executable, "-B", "-m", "labeler", "validate", str(self.photo)],
                                check=True, capture_output=True, text=True)
        self.assertIn("Valid full sidecar", result.stdout)

    def test_states_are_not_interchangeable(self):
        doc, _ = self.project.read()
        for state, regions, transcript, ok in [
            ("negative", [], "", True),
            ("negative", [{"box":[1,2,38,27],"cells":[]}], "", False),
            ("region_only", [{"box":[1,2,38,27],"cells":[]}], "", True),
            ("region_only", [], "", False),
            ("full", [], "⠃", True),
            ("full", [], "arbitrary print", False),
            ("full", [], "⣀", False),
            ("full", [], "⠀", False),
        ]:
            with self.subTest(state=state, transcript=transcript):
                doc.update(label_type=state, regions=regions, transcript=transcript)
                if ok:
                    validate_document(doc, self.project.image)
                else:
                    with self.assertRaises(ValueError):
                        validate_document(doc, self.project.image)

    def test_wrong_image_bad_cell_and_stale_writer_rejected(self):
        doc, rev = self.project.read()
        wrong = copy.deepcopy(doc)
        wrong["image"]["sha256"] = "0"*64
        with self.assertRaisesRegex(ValueError, "different image"):
            self.project.save(wrong, rev)
        bad = copy.deepcopy(doc)
        bad["regions"] = [{"box":[1,2,12,22],"cells":[{"box":[0,1,7,9],"mask":3}]}]
        with self.assertRaisesRegex(ValueError, "outside its region"):
            self.project.save(bad, rev)
        bad["regions"][0]["cells"][0] = {"box":[2,3,7,9],"mask":True}
        with self.assertRaisesRegex(ValueError, "mask"):
            self.project.save(bad, rev)
        current = self.project.save(doc, rev)
        doc["label_type"] = "negative"
        with self.assertRaisesRegex(StaleEdit, "Sidecar changed"):
            self.project.save(doc, rev)
        self.assertEqual(self.project.read()[0]["label_type"], "unreviewed")
        self.photo.write_bytes(fixture_png(39, 28))
        with self.assertRaisesRegex(StaleEdit, "source image changed"):
            self.project.save(doc, current)

    def test_never_overwrite_image_or_follow_sidecar_link(self):
        photo = Path(self.temp.name) / "image.json"
        photo.write_bytes(self.original)
        with self.assertRaises(ValueError):
            Project(photo, photo)
        link = Path(self.temp.name) / "link.json"
        link.symlink_to(photo)
        with self.assertRaises(ValueError):
            Project(photo, link)
        self.assertEqual(photo.read_bytes(), self.original)

    def test_oriented_input_dimensions(self):
        self.assertEqual(image_dimensions(fixture_png(40, 28, orientation=6)), ("image/png", 28, 40))
        tiff = b"MM" + struct.pack(">HIH", 42, 8, 1)
        tiff += struct.pack(">HHIH", 0x0112, 3, 1, 8) + b"\0\0" + b"\0" * 4
        app1 = b"Exif\0\0" + tiff
        frame = b"\x08" + struct.pack(">HH", 28, 40) + b"\x01\x01\x11\x00"
        jpeg_header = (b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1)+2) + app1
                       + b"\xff\xc0" + struct.pack(">H", len(frame)+2) + frame + b"\xff\xd9")
        self.assertEqual(image_dimensions(jpeg_header), ("image/jpeg", 28, 40))
        with self.assertRaises(ValueError):
            image_dimensions(b"<svg></svg>")

    def test_loopback_session_and_http_saved_reopen(self):
        server, url = make_server(self.project)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        conn = HTTPConnection(parsed.netloc, timeout=5)
        self.addCleanup(conn.close)

        def req(method, path, body=None, headers=None):
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()

        code, h, html = req("GET", parsed.path)
        self.assertEqual(code, 200)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertIn(b"Draw cell", html)
        self.assertEqual(req("GET", parsed.path + "photo")[2], self.original)
        self.assertEqual(req("GET", "/photo")[0], 404)
        self.assertEqual(req("GET", parsed.path, headers={"Host":"example.invalid"})[0], 403)
        self.assertEqual(req("GET", parsed.path + "../../etc/passwd")[0], 404)
        state = json.loads(req("GET", parsed.path + "state")[2])
        state["document"].update(label_type="full", transcript="⠁")
        body = json.dumps(state)
        headers = {"Content-Type":"application/json","Origin":origin,"X-Labeler-Request":"1"}
        self.assertEqual(req("POST", parsed.path + "save", body, {**headers,"Origin":"http://example.invalid"})[0], 403)
        self.assertFalse(self.project.labels.exists())
        self.assertEqual(req("POST", parsed.path + "save", body, headers)[0], 200)
        new_state = json.loads(req("GET", parsed.path + "state")[2])
        self.assertEqual(new_state["document"], state["document"])
        self.assertIsNotNone(new_state["revision"])
        self.assertEqual(req("POST", parsed.path + "save", body, headers)[0], 409)
        self.assertEqual(Project(self.photo).read()[0]["transcript"], "⠁")


if __name__ == "__main__":
    unittest.main()
