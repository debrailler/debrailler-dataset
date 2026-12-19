# Offline Braille Photo Labeler

Browser-based local labeler for JPEG and PNG photos. Requires only Python 3.10+ (stdlib only, no accounts, models, or network calls).

## Usage

```sh
# Open a photo in the local browser editor (add --no-browser to print URL only)
python3 -m labeler edit "/path/to/photo.jpg"

# Validate the saved JSON sidecar
python3 -m labeler validate "/path/to/photo.jpg"
```

Pass `--labels /path/to/custom.labels.json` to store the sidecar elsewhere (default: `<photo>.labels.json` next to the photo). For HEIF images, export an upright JPEG or PNG first.

## Workflow

1. Click **Draw region** and drag around each Braille block, then select the region and use **Draw cell** to box each cell (keyboard: **New region**, **New cell**, **Pixel edges**).
2. Select a cell and toggle dots 1–6. Optionally enter a raw Unicode Braille transcript (`⠀`–`⠿`, spaces, newlines).
3. Choose a review state and click **Save labels**. Press `Ctrl+C` in the terminal to stop the local server.

## Sidecar Format

- Boxes are `[left, top, right, bottom]` in upright pixels (exclusive right/bottom edges).
- Each cell belongs to a region and stores a 6-bit dot mask (dot 1 = bit 0).
- Review states: `unreviewed`, `region_only` (regions only), `negative` (confirmed no Braille), `full` (cells or transcript present).
- Sidecars are private working files; keep photos and sidecars outside Git checkouts until reviewed.
