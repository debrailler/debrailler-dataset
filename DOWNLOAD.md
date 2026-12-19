# Rebuild the 84 Default Commons Photos Locally

The default labels ZIP contains annotations and pinned Wikimedia Commons URLs, not photographs. This tool fetches each original, strips EXIF/GPS metadata in a private temp directory, verifies SHA-256 checksums, and builds an offline browser view.

## Setup & Download (Linux / macOS, Python 3.11+)

Unpack `debrailler-commons-labels-v0.1.zip` outside this checkout, then run from the repo root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

# Offline manifest integrity check (all 84 IDs)
python -m debrailler_dataset.download --bundle /path/to/default-labels --check-manifest

# Download, sanitize, verify all 84 photos, and generate offline viewer
mkdir -p "$HOME/debrailler-views"
python -m debrailler_dataset.download \
  --bundle /path/to/default-labels \
  --output "$HOME/debrailler-views/local-commons-view" \
  --with-browser
```

Open `$HOME/debrailler-views/local-commons-view/index.html` to browse the verified images alongside `DATASET.md` and `CREDITS.md`.

To test a single photo first, omit `--with-browser` and pass `--id commons-311471`. Re-running with `--with-browser` skips already verified files.

## Export to ImageFolder

After a complete `--with-browser` run:

```sh
view="$HOME/debrailler-views/local-commons-view"
python3 -B examples/read_dataset.py "$view"
python3 -B examples/prepare_imagefolder.py "$view" "$HOME/debrailler-views/imagefolder"
```

## Verification & Rate-Limit Guarantees

- **Strict pinning:** Checks exact direct `upload.wikimedia.org` URLs (no redirects/mirrors), source SHA-1/SHA-256, and derived lossless WebP + thumbnail SHA-256s (reference stack: Pillow `13.0.0`, libwebp `1.6.0`, LittleCMS `2.20`, libjpeg-turbo `3.2.0`).
- **EXIF stripping:** Originals are processed inside a private temp directory and deleted immediately; only sanitized lossless WebP derivatives are written to `--output`.
- **Polite fetching:** Serial requests with ≥1 s spacing, 20 s timeout, max 3 retries on transient errors. Mismatched or removed files fail closed by ID without overwriting existing outputs.
- Keep `CREDITS.md` and per-image attributions alongside any derivative copy.
