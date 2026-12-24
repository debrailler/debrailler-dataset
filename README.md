# Debrailler Dataset Tools

Work with Braille sign annotations, verify Wikimedia Commons sources, label photos and evaluate six-dot Braille readers offline.

No photos or model weights are stored in Git. Find the data on [GitHub Releases](https://github.com/debrailler/debrailler-dataset/releases).

## Dataset v0.2.0

This release pairs the unchanged Wikimedia Commons annotation files from v0.1.0 with DebraillerBench v0.1.0. Each component retains its original filename and can be downloaded independently. Use `SHA256SUMS` for Commons and `DEBRAILLERBENCH-SHA256SUMS` for the benchmark ZIP.

### Wikimedia Commons labels

Download `SHA256SUMS`, `debrailler-commons-labels-v0.1.zip`, `debrailler-commons-addon-labels-v0.1.zip`, `commons72.jsonl`, and `COMMONS72-INSTRUCTIONS.md` into a folder outside this checkout. The label archives contain annotations and source credits. Commons hosts the original photos.

| Asset | Full | Region-only | Negative | Total |
| --- | ---: | ---: | ---: | ---: |
| Default labels ZIP (`metadata.jsonl`) | 69 | 5 | 10 | 84 |
| Add-on labels ZIP (`labels.jsonl`) | 18 | 40 | 14 | 72 |
| **Combined (disjoint IDs)** | **87** | **45** | **24** | **156** |

- **Default 84-record local rebuild & viewer:** [DOWNLOAD.md](DOWNLOAD.md)
- **Add-on 72-source opt-in downloader:** [DOWNLOAD-COMMONS72.md](DOWNLOAD-COMMONS72.md)

### DebraillerBench

[Run a reader or score saved Braille transcriptions](DEBRAILLERBENCH.md) offline. Try the synthetic example with Python 3.11+, use your own images or [verify and extract the benchmark](DEBRAILLERBENCH.md#dataset-v020). Download `debraillerbench-ru-de-v0.1.0.zip` and `DEBRAILLERBENCH-SHA256SUMS` from Dataset v0.2.0. The ZIP contains 32 Russian and German Braille photos, reference transcriptions and a rights notice.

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

For both v0.1 Commons label archives, [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/legalcode.en) applies only to Debrailler’s rights in its annotations and the selection and arrangement of records. See `DATASET-LICENSE-NOTICE.md` in the default archive and `LICENSE-NOTICE.md` in the add-on.

The Commons grants do not cover third-party photos, text, artwork or brands. Check each photo’s license and any separate rights in what it depicts. Keep the per-image credits in `CREDITS.md`, `SOURCES.md` and any downloaded credit JSON alongside the corresponding material.

For DebraillerBench v0.1.0, [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/legalcode.en) applies to all rights the dataset owner holds in the photos, transcription labels and compilation. Third-party text and personal rights remain separate. See the group-by-group notice in the benchmark ZIP.
