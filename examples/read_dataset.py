"""Read a Debrailler ZIP after extraction, without third-party packages."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

folder = Path(sys.argv[1])
counts = Counter()
for line in (folder / "metadata.jsonl").read_text(encoding="utf-8").splitlines():
    row = json.loads(line)
    found = hashlib.sha256((folder / row["image"]).read_bytes()).hexdigest()
    if found != row["sha256"]:
        raise ValueError(f"{row['id']}: image is not the expected version")
    counts[row["label_type"]] += 1
print(f"{sum(counts.values())} photos: {dict(sorted(counts.items()))}")
