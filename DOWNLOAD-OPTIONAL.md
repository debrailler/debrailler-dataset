# Optional Wikimedia Commons retrieval

Follow [the 72-source guide](DOWNLOAD-COMMONS72.md) with the `commons72.jsonl` catalog from v0.1. The default 84 records remain separate.

`python -m debrailler_dataset.download_optional` is a deprecated alias for `python -m debrailler_dataset.download_commons72`. Both require the same preview digest and two acknowledgements to fetch. The old 48-source `candidate-sources.jsonl` manifest and single `--acknowledge` flag are no longer accepted.
