# Label one photo offline

From the repository root, with Python 3.10+ and a browser:

    python3 -m labeler edit "/path/to/my braille photo.jpg"

This opens a private loopback page for that one file. No model, account,
network service, package installation, or access to the research checkout is
needed. The editor accepts JPEG and still PNG. For HEIF, export an upright
JPEG or PNG first. To choose another writable label location, add
`--labels /path/to/labels.json`. To print the URL instead of opening the
browser automatically, add `--no-browser`.

1. Choose **Draw region** and drag over a Braille area. Select that region,
   choose **Draw cell**, and drag one box per Braille cell. To create and edit
   boxes by keyboard, use **New region**, **New cell**, and **Pixel edges**.
2. Select a cell and toggle its six dots. The transcript is optional and may
   contain only Unicode Braille, spaces and newlines. Paste raw Braille or
   insert the selected cell. The tool does not guess the reading order.
3. Choose a review state and **Save labels**. The original photo is unchanged.
   Stop the server with Ctrl+C. Run the same command again to reopen the sidecar.

Validate the saved labels without a browser:

    python3 -m labeler validate "/path/to/my braille photo.jpg"

The JSON sidecar defaults to `<photo filename>.labels.json` next to the photo.
It records the input filename, SHA-256, upright image dimensions, review state,
optional transcript, and boxes. A box is `[left, top, right, bottom]` in upright
pixels with exclusive right/bottom edges. Each cell belongs to one region and
has a six-bit mask (dot 1 is bit 0). `unreviewed` does not mean negative;
`region_only` has regions but no cell labels/transcript; `negative` is confirmed
and has neither regions nor transcript. `full` needs cells or a transcript.

A sidecar is a **private working file**, not a dataset-release record. Review
rights, pictured material, metadata, filenames, and transcript before a
separate export. No label status confers permission to share a photo.

Translation and model suggestions are not included. They do not affect manual
editing, saving, or validation. The editor deliberately does not load historical
project manifests, prelabels, or model weights.
