"""Exercise the examples through the documented CLI with synthetic files."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ReadLabels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = {"id": "commons-1", "label_type": "negative",
                       "image": "images/commons-1.webp",
                       "sha256": hashlib.sha256(b"synthetic").hexdigest()}

    def call(self, script="read_dataset.py", *args):
        path = Path(__file__).resolve().parents[1] / "examples" / script
        return subprocess.run([sys.executable, "-B", path, self.root, *args],
                              capture_output=True, text=True)

    def test_labels_only(self):
        (self.root / "sources.jsonl").touch()
        default = self.root / "metadata.jsonl"
        default.write_text(json.dumps(self.record))
        self.assertIn("1 record (labels only)", self.call().stdout)
        self.assertIn("--with-browser", self.call("prepare_imagefolder.py", self.root.parent / "out").stderr)
        default.rename(self.root / "labels.jsonl")
        self.assertIn("1 record (labels only)", self.call().stdout)

    def test_view_checks_images(self):
        manifest = self.root / "metadata.jsonl"
        manifest.write_text(json.dumps(self.record))
        self.assertNotEqual(self.call().returncode, 0)
        photo = self.root / self.record["image"]
        photo.parent.mkdir()
        self.assertNotEqual(self.call().returncode, 0)
        photo.write_bytes(b"synthetic")
        self.assertIn("photo hashes checked", self.call().stdout)
        photo.write_bytes(b"changed")
        self.assertNotEqual(self.call().returncode, 0)
