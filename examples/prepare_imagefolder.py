"""Make a local Hugging Face ImageFolder view from a verified default local view.

This does not require the datasets library and does not upload anything.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import shutil

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    bundle, out = args.bundle.resolve(strict=True), args.output.resolve()
    if out.exists() or out.is_relative_to(bundle):
        parser.error("output must be a new directory outside the extracted bundle")
    if not (bundle / "images").is_dir() or not (bundle / "metadata.jsonl").is_file():
        parser.error("Use the complete default view created with --with-browser. "
                     "For either labels ZIP use examples/read_dataset.py after extraction.")
    records = defaultdict(list)
    for line in (bundle/"metadata.jsonl").read_text(encoding="utf-8").splitlines():
        p = json.loads(line)
        if p["split"] not in {"train","test","validation"} or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*",p["id"]):
            raise ValueError("unexpected record identifier or split")
        name = f"{p['id']}.webp"
        if p["image"] != f"images/{name}":
            raise ValueError(f"{p['id']}: image path differs from stable ID")
        src = bundle/"images"/name
        if not src.resolve(strict=True).is_relative_to(bundle) or src.is_symlink() or hashlib.sha256(src.read_bytes()).hexdigest() != p["sha256"]:
            raise ValueError(f"{p['id']}: unexpected image origin or hash")
        records[p["split"]].append((src, {
            "file_name":name, "id":p["id"], "group":p["group"], "collection":p["collection"],
            "label_type":p["label_type"], "capture_role":p["capture_role"], "language":p["language"],
            "text":p["transcript"], "width":p["width"], "height":p["height"], "sha256":p["sha256"],
            "historical_split":p["historical_split"], "fold":p["fold"],
            "outline_clipped":p["outline_clipped"],
            "regions_json":json.dumps(p["regions"],ensure_ascii=False,separators=(",",":")),
            "credit_json":json.dumps(p["credit"],ensure_ascii=False,separators=(",",":")),
        }))
    out.mkdir()
    for split, rows in sorted(records.items()):
        path = out/split
        path.mkdir()
        with (path/"metadata.jsonl").open("x", encoding="utf-8") as f:
            for src, row in rows:
                shutil.copyfile(src,path/row["file_name"])
                f.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+"\n")
    for filename in ("CREDITS.md","DATASET.md"):
        shutil.copyfile(bundle/filename, out/filename)
    print("Local only:",", ".join(f"{k}={len(v)}" for k,v in sorted(records.items())))

if __name__ == "__main__":
    main()
