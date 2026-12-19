# Debrailler Dataset Tools

Local, zero-account tools for working with Braille sign annotations, verifying Wikimedia Commons photo sources, and labeling your own photos offline.

No photos or model weights are stored in Git. Release annotation archives live on [GitHub Releases](https://github.com/debrailler/debrailler-dataset/releases).

## v0.1 Release Assets

Download `SHA256SUMS`, `debrailler-commons-labels-v0.1.zip`, `debrailler-commons-addon-labels-v0.1.zip`, `commons72.jsonl`, and `COMMONS72-INSTRUCTIONS.md` into a folder outside this checkout:

| Asset | Full | Region-only | Negative | Total |
| --- | ---: | ---: | ---: | ---: |
| Default labels ZIP (`metadata.jsonl`) | 69 | 5 | 10 | 84 |
| Add-on labels ZIP (`labels.jsonl`) | 18 | 40 | 14 | 72 |
| **Combined (disjoint IDs)** | **87** | **45** | **24** | **156** |

- **Default 84-record local rebuild & viewer:** [DOWNLOAD.md](DOWNLOAD.md)
- **Add-on 72-source opt-in downloader:** [DOWNLOAD-COMMONS72.md](DOWNLOAD-COMMONS72.md)

## Quick Start

### Read labels without downloading photos (Python 3.11+, stdlib only)

```sh
python3 -B examples/read_dataset.py /path/to/default-labels
python3 -B examples/read_dataset.py /path/to/addon-labels
```

### Label your own JPEG or PNG offline (Python 3.10+, stdlib only)

```sh
python3 -m labeler edit /path/to/photo.jpg
python3 -m labeler validate /path/to/photo.jpg
```

See [labeler/README.md](labeler/README.md) for keyboard shortcuts and sidecar schema.

### Run unit tests

```sh
python3 -B -m unittest discover -s tests
```

## License

Tools, tests, and documentation in this repository are licensed under the **[MIT License](LICENSE)**. [Pillow 13.0.0](https://pillow.readthedocs.io/en/stable/about.html) installs separately under its MIT-CMU license.

The code license does not cover third-party Wikimedia Commons photographs or depicted material; preserve the per-image credits bundled in each release archive (`CREDITS.md` / credit JSONs).
