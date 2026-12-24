# DebraillerBench

Evaluate a reader on whole photos of six-dot Braille. Run a local command on each image or bring predictions from a batch reader. Both modes use the same transcription scorer and need only Python 3.11+ on Linux or macOS. The synthetic example needs no model or downloads.

## Try it offline

From the repository root, make a synthetic one-cell bitmap and a reader that understands only this tiny bitmap format. No downloads are needed.

```sh
work="$(mktemp -d)"
python3 - "$work" <<'PY'
from hashlib import sha256
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
image = root / "images/toy.pbm"
image.parent.mkdir()
image.write_bytes(b"P1\n2 3\n1 0\n1 0\n0 0\n")
row = dict(id="toy", image="images/toy.pbm", sha256=sha256(image.read_bytes()).hexdigest(),
           width=2, height=3, lang="en", group="g1", cohort="base", lines=["⠃"])
(root / "manifest.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
PY

cat > "$work/reader.py" <<'PY'
from pathlib import Path
import sys

pixels = [int(b) for b in Path(sys.argv[1]).read_bytes().split()[3:]]
# Braille dot order runs down the left column, then down the right.
print(chr(0x2800 + sum(pixels[i] << dot for dot, i in enumerate((0, 2, 4, 1, 3, 5)))))
PY

python3 -B -m debrailler_dataset.bench "$work/manifest.jsonl" "$work/predictions.jsonl" \
  --reader python3 "$work/reader.py"
```

Expect one exact read and zero edits. Rescore the saved predictions without running the reader again.

```sh
python3 -B -m debrailler_dataset.bench "$work/manifest.jsonl" "$work/predictions.jsonl"
```

## Evaluate your reader

Use a manifest and images you are authorized to process. For a provided archive, verify the published checksum and extract into a fresh directory outside Git. For your own images, follow the example above. Each UTF-8 JSONL reference has a unique `id`, a `group` for repeated text, a `cohort` of `base` or `guided`, and ordered nonempty reference `lines` after normalization. For the runner include `image` as `images/<id>.<extension>` and `sha256` of the file bytes. The optional `width`, `height` and `lang` fields describe the input.

```sh
python3 -B -m debrailler_dataset.bench /path/to/manifest.jsonl /path/to/new-predictions.jsonl \
  --timeout 120 --reader /path/to/your-reader --your-option
```

- Put `--reader` last with your executable and its arguments. The runner checks every image hash, then invokes the command once per image with its absolute path appended as a single argument. It passes no reference, uses no shell and makes no network calls. Use a trusted offline command. It runs with your permissions and has no sandbox.
- Write one UTF-8 Braille line per output line on stdout. Use only U+2800 through U+283F and ASCII spaces. Send logs to stderr. For no reading, exit successfully with empty stdout. Invalid output, a nonzero exit or a timeout (default 120 seconds per image) stops the run. Choose a fresh prediction path. The runner writes the JSONL after all reads succeed and prints the score as JSON.
- For batch inference, give your reader only the full upright images, then supply a UTF-8 predictions file to the scorer without `--reader`. It needs one row per ID in any order, for example `{"id":"toy","lines":["⠃"]}`. Use `[]` for no reading. Unknown or duplicate IDs fail.

## Interpret the result

- Report the manifest digest, reader version, settings and separate results for each cohort. The scorer converts blank Braille cells and runs of ASCII spaces to one word gap, trims line edges, drops empty lines and joins lines with a newline. Each gap or newline counts as one character.
- Cell error rate (CER) is unit-cost Levenshtein distance divided by normalized reference length. Rates are fractions. Insertions can push CER above 100%. Report per-photo median and P90 (linear interpolation at 0.9 × (n − 1)), exact reads, reads within 2% and empty outputs. Missing IDs count as empty (100% error) and also as `missing`.
- `pooled_cer` divides total edits by total reference length. `median_of_group_medians` weights each text group equally. Keep matching and overlapping texts together in any split. Repeated captures and small cohorts give limited evidence about new pages. Region-filtered results are not comparable with this whole-photo protocol.

## Dataset v0.2.0

Dataset v0.2.0 includes DebraillerBench v0.1.0. Download only `debraillerbench-ru-de-v0.1.0.zip` and `DEBRAILLERBENCH-SHA256SUMS` from the same [Dataset release](https://github.com/debrailler/debrailler-dataset/releases) to a directory outside Git. The ZIP already contains `README.md` and `manifest.jsonl`.

Use the verification commands below for the combined release. The standalone instructions inside the ZIP assume a separate manifest and a file named `SHA256SUMS`. In Dataset v0.2.0 that filename belongs to the Commons files. On macOS use `shasum -a 256 -c DEBRAILLERBENCH-SHA256SUMS`.

```sh
assets="/path/to/release-assets"
(cd "$assets" && sha256sum -c DEBRAILLERBENCH-SHA256SUMS)
work="$(mktemp -d)"
unzip -q "$assets/debraillerbench-ru-de-v0.1.0.zip" -d "$work"
python3 -B -m debrailler_dataset.bench "$work/manifest.jsonl" "$work/predictions.jsonl" \
  --reader /path/to/your-reader
```

For existing predictions omit `--reader` and replace the predictions path with your JSONL file.

| Cohort | Russian | German | Text groups | Normalized reference characters |
| --- | ---: | ---: | ---: | ---: |
| Base | 15 | 7 | 9 | 8,788 |
| Guided repeats | 10 | 0 | 4 of the same 9 | 6,276 |

The images are upright, lossless WebPs with camera metadata removed. IDs have gaps. The guided captures repeat four Russian texts under different lighting. German group g01 is the end of g11 after normalization. Keep all five of those images together in any split.

The dataset owner dedicates all rights they hold in the photos, labels and compilation under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/legalcode.en). The owner reports permission to include the teaching materials and exercises in this benchmark. CC0 does not extend to third-party texts, editions or personal rights. See the ZIP’s README for each group, including the professional listing in g08 and the public-domain story in g17.

For the v4 document model these 32 photos were **evaluation-only**. No exact image matched the 182 distinct v4 training hashes. Checkpoint control used 87 public inputs before the broader evaluation replay. Earlier cross-fit experiments used pseudo-labels from 19 of these 22 base photos across all nine groups, and development used previous evaluation results. Use independently collected pages for claims about unseen data.
