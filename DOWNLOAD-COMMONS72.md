# v0.1 Add-On: 72-Source Commons Opt-In Downloader

The add-on release provides 72 disjoint records (18 full, 40 region-only, 14 negative) plus a pinned catalog (`commons72.jsonl`, SHA-256 `a3aa03987fd46a7666c28073edde8b0968d1bda61a9d4c1764c0b511fff6513b`) for explicit, per-ID local image retrieval.

## 1. Verify Release Checksums

Save `SHA256SUMS`, both label ZIPs, `commons72.jsonl`, and `COMMONS72-INSTRUCTIONS.md` from the same release in one folder outside the checkout.

```sh
assets="/path/to/release-assets"
(cd "$assets" && shasum -a 256 -c SHA256SUMS)   # Linux: sha256sum -c SHA256SUMS
```

## 2. Offline Setup & Manifest Checks

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

umask 077
work="$(mktemp -d "$HOME/debrailler-v0.1.XXXXXXXX")"
unzip -q "$assets/debrailler-commons-labels-v0.1.zip" -d "$work/default-labels"
unzip -q "$assets/debrailler-commons-addon-labels-v0.1.zip" -d "$work/addon-labels"

python -B -m debrailler_dataset.download --bundle "$work/default-labels" --check-manifest
python -B -m debrailler_dataset.download_commons72 --manifest "$assets/commons72.jsonl" --check-manifest
python -B -m debrailler_dataset.download_commons72 --manifest "$assets/commons72.jsonl" --list
```

## 3. Preview & Fetch Selected IDs

Preview one or more IDs offline first (prints Wikimedia File link, credit, risks, byte size, and a confirmation digest):

```sh
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --preview --id commons-69406388
```

**For private local review only.** Fetching transfers the entire original, including camera metadata and every embedded frame, into temporary storage. The tool saves only the reviewed frame as a lossless WebP with a credit JSON. Stripping metadata leaves faces and text visible.

Use the preview digest for the same IDs in the same order. Choose a fresh output folder outside checkouts, catalogs and label folders. Each run accepts up to 16 IDs and 256 MiB of originals.

```sh
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --fetch --id commons-69406388 \
  --confirm REPLACE_WITH_PREVIEW_DIGEST --acknowledge-scope \
  --acknowledge-original --output "$work/commons72-local-photos"
```

## Notes

- Match add-on records between `labels.jsonl` and `commons72.jsonl` by `id`, never by line number.
- The 72-record catalog covers 59 JPEGs, 2 PNGs, 7 MPOs, and 4 stale-index JPEGs; source hashes, frame indices, and dimensions are enforced at fetch time.
- Keep each credit JSON with its image. The [CC0 dedication for labels](README.md#license) grants no rights to photos or third-party text. Check the photo license and separate rights in artwork, brands and likenesses before any reuse.
