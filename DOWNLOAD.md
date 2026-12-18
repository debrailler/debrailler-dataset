# Rebuild the Commons photos locally

The labels archive has no photographs. Unpack it and keep that directory
unchanged. Run the downloader from this checkout on Linux or macOS with
Python 3.11+. The image output must be a separate directory, with a writable
parent and a filesystem that supports hard links. The tool does not read a
private checkout or use an account, API key, browser session, or proxy settings.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

# Optional offline check: verify all 84 IDs, source pins and browser/label agreement.
python -m debrailler_dataset.download --bundle '/path/to/extracted-labels' --check-manifest

# Download, sanitize and verify all images, then create a self-contained offline view.
mkdir -p "$HOME/debrailler-views"
python -m debrailler_dataset.download \
  --bundle '/path/to/extracted-labels' \
  --output "$HOME/debrailler-views/local-commons-view" \
  --with-browser
```

Open `$HOME/debrailler-views/local-commons-view/index.html`. The browser option copies only
`index.html`, `metadata.jsonl`, `DATASET.md`, and `CREDITS.md` after all images
and thumbnails are present and verified. Keep `images/` and `thumbs/` alongside
these files. The label archive and extracted directory stay unchanged. If you
materialized images without `--with-browser`, rerun the same command with it;
already verified images will not be fetched again.

For a small check, omit `--with-browser` and add a single `--id commons-311471`
(or repeat `--id` for a few records). Only Commons records are fetched. Do not
publish local outputs automatically; keep the individual image attribution and
modification notices if you redistribute any derivative under its license.

## Read a complete local view

Only after a successful `--with-browser` run, you can verify the image
hashes and create a private ImageFolder copy. Keep the credits alongside it.

```sh
view="$HOME/debrailler-views/local-commons-view"
python3 -B examples/read_dataset.py "$view"
python3 -B examples/prepare_imagefolder.py "$view" "$HOME/debrailler-views/imagefolder"
```

The second command requires a fresh output directory and all 84 local photos.
The add-on uses separate labels and a different frame and credit workflow.

## What the pins check

- The downloader checks the complete 84-ID v0.1 roster before any fetch,
  including subset runs with `--id`. Each label must have one matching source
  entry, and `index.html` must embed exactly the normalized `metadata.jsonl`
  rows. Use the complete extracted package, not a catalog trimmed by hand.
- `sources.jsonl` pairs each Commons `id` with its exact direct JPEG upload URL,
  original `bytes`, mandatory `sha1` and optional `sha256`, pinned `orientation`,
  and reviewed `manual_rotation_ccw`. The frozen roster pins both source hashes.
  The downloader does not follow redirects, track revised URLs, or fetch from
  mirrors, Commons thumbnails, or other collections.
- `metadata.jsonl` is the canonical label and credit record. The original source
  entry's `output_sha256` must match the label's `sha256`. The resulting upright
  lossless WebP is checked for its dimensions, permitted chunks and exact digest;
  its lossless browser thumbnail is checked against `thumbnail_sha256`.
- Originals may contain camera EXIF or GPS. They are read in a private temporary
  directory under the system temporary root, removed during processing, and
  never installed. Only sanitized, checked WebP derivatives reach the output.
  For this frozen transform the reference runtime used Pillow **13.0.0**,
  libwebp **1.6.0**, LittleCMS **2.20**, and libjpeg-turbo **3.2.0**. If the original
  passes but a WebP pin differs, use a matching build; the tool never accepts a
  different derivative just because its dimensions look right.

## Failures and retries

Download requests run serially against `upload.wikimedia.org` with an identifying
Debrailler User-Agent, at least one second between starts, a 20-second socket
timeout, bounded response time, and at most three attempts for transient errors.
Long server-requested pauses or repeated throttling stop the batch. A changed
or missing photo is reported by ID, never silently replaced; verified files may
remain while the command exits nonzero. Retry later for a transient failure. For
changed bytes or a removed file, preserve the old pins and report the ID to the
maintainer for review. Existing output with unexpected bytes or a symlink is
never overwritten. Choose a new output directory if it is not safe to reuse the
old one.
