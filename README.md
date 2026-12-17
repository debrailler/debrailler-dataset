# Debrailler dataset tools

This source checkout contains the Commons downloader, an offline Braille
labeler, local conversion examples, and synthetic tests. It includes no
photographs, annotation records, models, or private test files. The Commons
annotations have not been released. The photographed text and the annotation
release need separate review before the accompanying data is published.

## Annotate your own JPEG or PNG

Use Python 3.11+ from this directory. Open only photos you are authorized to
work with. The labeler runs locally and needs no account, model, or dataset:

```sh
python3 -m labeler edit /path/to/photo.jpg
python3 -m labeler validate /path/to/photo.jpg
```

See the [offline labeler guide](labeler/README.md). Keep your input photos and
annotation sidecars outside the source checkout until separately reviewed.
Run the synthetic tests with `python3 -B -m unittest discover -s tests`.

## When an approved Commons labels release is available

The planned separate GitHub Release will provide a versioned labels ZIP and
its matching `.sha256` file. No download link is live yet. The ZIP is intended
to contain labels, credited sources and hashes, not photos. Each photo keeps
its individual terms. Use the archive credits and source records to inspect
those terms and URLs before redistribution.

When both same-version assets are available, save them to `release/` and set
`archive` below to the actual ZIP filename:

```sh
python3 -m pip install -r requirements.txt
archive='debrailler-commons-labels-<approved-version>.zip'
(cd release && sha256sum -c "$archive.sha256")
mkdir -p release/commons-labels
unzip -n "release/$archive" -d release/commons-labels
python3 -B -m debrailler_dataset.download --bundle release/commons-labels --check-manifest
python3 -B -m debrailler_dataset.download --bundle release/commons-labels \
  --output release/commons-view --with-browser
```

The manifest check is offline. The downloader makes no requests until you
explicitly run it in download mode with an approved extracted bundle. It
fetches only the pinned original Commons URLs in that bundle, not arbitrary
manual URLs or live search results, and verifies both source and output hashes.
Open `release/commons-view/index.html` once it finishes; the view works offline.
See [DOWNLOAD.md](DOWNLOAD.md) for platform requirements and failure handling.

## Optional source retrieval

A separate source-only opt-in review may be made available after approval.
It is not bundled with the code or default dataset and is not an alternate
roster for the default downloader. See [the opt-in guide](DOWNLOAD-OPTIONAL.md).

## License

The Debrailler dataset tools, synthetic tests, and associated first-party
software documentation in this source checkout are licensed under
[MIT-0](LICENSE). The tools use Python 3.11+ and standard browser features.
Image conversion installs [Pillow 13.0.0](https://pillow.readthedocs.io/en/stable/about.html)
separately under its own MIT-CMU license. No third-party library or binary
is bundled here.

This license does not cover dataset releases, annotations, source manifests,
image credits, photographs, or anything depicted in them. Those materials
have separate terms and release decisions. See the accompanying dataset card
and credits before redistributing any of them.
