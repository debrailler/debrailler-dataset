# Debrailler dataset tools

Local tools for working with Braille annotations and Wikimedia Commons
sources. This checkout contains code, documentation and synthetic tests.
It contains no source photos, models, or release annotation records.

## Get the v0.1 data assets

From the same authorized GitHub release, save `SHA256SUMS`,
`debrailler-commons-labels-v0.1.zip`, `debrailler-commons-addon-labels-v0.1.zip`,
`commons72.jsonl`, and `COMMONS72-INSTRUCTIONS.md` together outside this checkout.

| Asset | Full | Region-only | Negative | Total |
| --- | ---: | ---: | ---: | ---: |
| Default labels ZIP | 69 | 5 | 10 | 84 |
| Add-on labels ZIP | 18 | 40 | 14 | 72 |
| Combined, disjoint IDs | 87 | 45 | 24 | 156 |

There are 132 positive records, counting both full and region-only labels,
and 24 negatives. The two ZIPs contain no photo or model files. The add-on
links to all 72 Wikimedia File pages; the separate pinned JSONL catalog
supports explicit opt-in local source retrieval. Neither archive is an
independent test set.

Use [the 84-record guide](DOWNLOAD.md) for the default archive and [the
72-source guide](DOWNLOAD-COMMONS72.md) for the add-on catalog and exact
commands from a clean checkout. You can read the labels without downloading
photos. A photo grant does not settle separate rights in artwork, text,
brands or people.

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

## License

The Debrailler tools, synthetic tests and first-party software documentation
in this checkout are licensed under [MIT-0](LICENSE).
[Pillow 13.0.0](https://pillow.readthedocs.io/en/stable/about.html) installs
separately under its own MIT-CMU license. The code license does not apply to
release annotations, source manifests, image credits, photographs, or their
depicted material; read the scoped notices and credits with each archive.
