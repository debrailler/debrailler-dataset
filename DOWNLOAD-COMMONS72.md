# Debrailler v0.1 · Labels and local photo retrieval

These assets contain labels and source references, **not photos or weights**.
The default ZIP has 84 records (69 full, 5 region-only, 10 negative). The
separate add-on has 72 records (18 full, 40 region-only, 14 negative).
Together they have 132 positive and 24 negative records with no overlapping IDs.
Region-only labels have no ordered dots or transcript. Neither archive is
an independent test set.

## Check the downloaded assets

Save both label ZIPs, `commons72.jsonl`, this file and `SHA256SUMS` from the
same authorized release in a dedicated folder outside the dataset checkout.
In a shell, set `assets` to that folder and run:

```sh
assets="/absolute/path/to/release-assets"
(cd "$assets" && shasum -a 256 -c SHA256SUMS)
```

On Linux, `sha256sum -c SHA256SUMS` also works. Do not mix versions or edit
the manifest. Its SHA-256 is
`a3aa03987fd46a7666c28073edde8b0968d1bda61a9d4c1764c0b511fff6513b`.
The software independently pins those exact bytes.

## Set up the tools

Run these commands from a clean checkout of the dataset repository at the
release revision. Keep both the release assets and any photo output outside
the checkout.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

umask 077
work="$(mktemp -d "$HOME/debrailler-v0.1.XXXXXXXX")"
unzip -q "$assets/debrailler-commons-labels-v0.1.zip" -d "$work/default-labels"
unzip -q "$assets/debrailler-commons-addon-labels-v0.1.zip" -d "$work/addon-labels"
python -B -m debrailler_dataset.download \
  --bundle "$work/default-labels" --check-manifest
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --check-manifest
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --list
```

These three checks make no requests. Use the default `metadata.jsonl` or
add-on `labels.jsonl` for labels alone. The add-on's `SOURCES.md` has ordinary
Wikimedia File-page links. The add-on archive is not the downloader catalog.
No earlier 48-source catalog is required.

## Fetch a reviewed 72-source choice, if needed

Replace the example ID with your selection. Repeating `--id` previews
multiple IDs; there is no automatic bulk selection or frame override. The
offline preview shows the public File-page link, photo credit, risks,
original size and selected frame. It prints a digest binding the exact
catalog and selected IDs in order.

```sh
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --preview --id commons-69406388
```

Read that information before deciding to fetch. A photo grant does not
resolve separate rights in people, artwork, text or brands. Saving an image
does not give permission to train on, publish or redistribute it. Keep
originals and local outputs private unless separately cleared.

The next step contacts Wikimedia and temporarily downloads the **entire**
original, including all embedded frames and camera metadata. It saves only
the pinned frame as a metadata-stripped lossless WebP with a credit receipt.
Stripping metadata does not blur faces or remove visible text. Temporary
files are deleted normally, but a crash or forced termination can leave files
behind. Preserve the credit JSON next to the image.

```sh
python -B -m debrailler_dataset.download_commons72 \
  --manifest "$assets/commons72.jsonl" --fetch --id commons-69406388 \
  --confirm REPLACE_WITH_PREVIEW_DIGEST --acknowledge-scope \
  --acknowledge-original --output "$work/commons72-local-photos"
```

Replace the placeholder with the digest from the exact preview. Choose a
new destination outside Git checkouts, tools, catalogs, labels and browsers;
its parent must exist. One run accepts at most 16 distinct IDs and 256 MiB
of original bytes. Earlier successful photo/credit pairs may remain if a
later item fails. Use a fresh destination for retries and obey rate limits.
For the default 84-image offline viewer, use `DOWNLOAD.md` in the checkout
and keep its output separate from both extracted labels packages.

## Verification scope

All 72 catalog records pass offline validation. The catalog contains 59
ordinary JPEGs, two PNGs, seven MPOs with a reviewed smaller copy, and four
JPEGs with stale multi-picture indexes. Live page checks, exact source
hashes, notices, expected frame/dimensions and safe output checks are
enforced at fetch time; changes and rate limiting stop the run.

Review saved one ordinary JPEG and one PNG in an earlier live run. The
current revision passed replay with verified live source/page data for
`commons-13290315` and a live fetch of stale-index JPEG `commons-45612282`.
The other six MPOs have **not** been live-tested through this revision.
Pinned sources may change or become unavailable. Never substitute another
revision or frame.

See the individual archive credits and CC0 notices. They cover only the
project's own annotation and compilation rights, not third-party materials.
