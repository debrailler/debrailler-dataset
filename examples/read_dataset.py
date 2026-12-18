"Read either extracted labels package or verify a local default image view."
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    folder = args.folder
    manifests = [folder / p for p in ("metadata.jsonl", "labels.jsonl")
                 if (folder / p).is_file()]
    if len(manifests) != 1:
        parser.error("Choose one extracted labels folder or local default view.")
    manifest, = manifests
    images = folder / "images"
    verify = images.exists() or images.is_symlink()
    if verify and (images.is_symlink() or not images.is_dir() or manifest.name != "metadata.jsonl"):
        parser.error("Use a regular images directory in the default view only.")
    if not verify and manifest.name == "metadata.jsonl" and not (folder / "sources.jsonl").is_file():
        parser.error("Missing images in the local view or sources.jsonl in the default labels.")
    counts = Counter()
    seen = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        rid = row["id"]
        if not re.fullmatch(r"commons-[1-9][0-9]*", rid) or rid in seen:
            parser.error("Invalid or duplicate Commons ID.")
        seen.add(rid)
        if verify:
            photo = images / f"{rid}.webp"
            if (row["image"] != f"images/{photo.name}" or photo.is_symlink()
                    or not photo.is_file()
                    or hashlib.sha256(photo.read_bytes()).hexdigest() != row["sha256"]):
                parser.error(f"{rid} has a missing or unexpected image.")
        counts[row["label_type"]] += 1
    if not counts:
        parser.error("Empty labels file.")
    scope = "photo hashes checked" if verify else "labels only"
    print(f"{len(seen)} {'record' if len(seen) == 1 else 'records'} ({scope})", dict(sorted(counts.items())))


if __name__ == "__main__":
    main()
