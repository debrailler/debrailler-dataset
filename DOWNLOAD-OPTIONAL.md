# Optional Commons photos: local review only

This opt-in tool is separate from the default Debrailler labels and downloader.
Its independently reviewed allowlist contains **source metadata only**, not
an unrestricted dataset. It provides no photos, thumbnails, offline catalog,
annotations, Braille masks or transcripts. The photo license does not clear
all depicted material, artwork, text, or people for redistribution, training,
or any other particular use. Use the resulting files only in your authorized
local-review workflow. Do not copy them into the default dataset or a release.

Use Python 3.11+ on Linux or macOS and the repository's pinned Pillow
requirements. The output must be on a filesystem that supports atomic
exclusive directory renames. Get the reviewed `candidate-sources.jsonl` separately. The tool
trusts only the exact independently reviewed manifest pinned in its source;
editing or supplying a fresh checksum file does not change that allowlist.
Save the manifest in its own input directory, separate from the output
and the extracted default labels ZIP.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

# Example: save the separately supplied, unmodified manifest here.
manifest="$HOME/debrailler-optional-input/candidate-sources.jsonl"

# Validate the separately reviewed manifest only. This makes no requests.
python -m debrailler_dataset.download_optional \
  --manifest "$manifest" --check-manifest

# Replace the ID with a record you have checked and positively selected.
python -m debrailler_dataset.download_optional \
  --manifest "$manifest" --id 'commons-REPLACE_WITH_REVIEWED_ID' \
  --acknowledge --output "$HOME/debrailler-optional-local"
```

Only explicitly supplied IDs can be fetched; there is no “all” or default
selection. Repeat `--id` for up to 16 IDs (up to 256 MiB of pinned original
bytes and 512 MiB of local derivatives per invocation). The output’s parent
must already exist. Use a new directory outside the tools, any Git checkout,
the default labels/browser bundle, and the optional manifest's directory.
It is created with mode `0700`. Existing directories, symlink
components and outputs are not overwritten. Use a new location for a retry.

## What the optional check verifies

For each choice, the tool checks the live Commons File page over HTTPS first.
It requires the reviewed page ID, title and revision, the exact current upload
URL, source SHA-1, length and format, and the same photo-license grant or
public-domain basis. A separate Commons parse of that same current File-page
revision must return explicit category and template arrays; missing, malformed
or incomplete checks fail. Recognized deletion nominations, copyright disputes,
and privacy or license flags block a fetch. A new File-page revision demands
re-review so a credit or permission change is not silently ignored. This is a conservative mechanical
check, not a rights clearance. It cannot certify third-party depicted rights
or catch every kind of change outside the page revision and current API fields.

The tool then fetches only the pinned query-free HTTPS Wikimedia original.
Both original SHA-1 and SHA-256 and exact length must agree. Only a single
still JPEG or PNG is supported; multi-frame containers fail rather than
silently dropping frames. Requests are
serial, rate-limited with an identifying Debrailler User-Agent, and use bounded
response size, socket timeouts and retry/backoff. A redirect, missing page,
changed bytes, or mismatch fails instead of following a mirror or replacement.
Only the known Commons API tracking query is ignored when matching the URL;
that query is not sent to the image host.

A successful item atomically publishes both files into its own
`commons-ID/` folder: a metadata-stripped, upright local lossless WebP
and one `.credit.json` retaining the reviewed photo credit, source, license
link, the page revision checked, and what changed. Failed items publish neither
file, and an existing destination is never replaced. No browser or sharing
feature is included. Raw JPEG/PNG bytes may contain EXIF/GPS; they are used
only inside a private system temporary directory and removed, never copied to
output. The output validates size, format, dimensions and absence of metadata
chunks. Its digest is a **local receipt**, not a frozen release image pin.
