# DebraillerBench · Document transcription

This local review candidate measures whole-photo Braille reading. The photos and references are separate from the Commons releases. There is no public download. Keep the candidate private while photo licensing, personal details and third-party text are under review. CC0 covers only Debrailler’s own annotation and compilation rights.

| Cohort | Stills | Text groups | Normalized reference length |
| --- | ---: | ---: | ---: |
| Base | 32 | 19 | 11,504 |
| Guided repeats | 10 | 4 of the same 19 | 6,276 |

The base photos show 20 Russian, 7 German and 5 English pages including repeated views. The guided photos repeat four Russian groups under different lighting. All 42 image rasters are distinct. The references are six-dot Braille transcriptions. There are no detection boxes, dot locations, translations or negative examples.

## Run the scorer

Use Python 3.11+ from this repository. The scorer needs only the standard library. Verify the candidate and extract it into a new folder outside Git.

```sh
assets="/path/to/candidate"
(cd "$assets" && sha256sum -c SHA256SUMS)  # macOS uses shasum -a 256 -c SHA256SUMS
work="$(mktemp -d)"
unzip -q "$assets/debraillerbench-v0.1-local.zip" -d "$work"
```

Give the reader only the full, upright WebP images in `$work/images`. Each filename stem is the photo ID. Use one prediction per photo, in any order, in a UTF-8 JSONL file. A synthetic example follows.

```json
{"id":"db-001","lines":["⠁⠃ ⠉","⠙"]}
{"id":"db-002","lines":[]}
```

```sh
python3 -B -m debrailler_dataset.bench "$work/manifest.jsonl" /path/to/predictions.jsonl
```

Each reference row contains `id`, relative `image` path, image `sha256`, `width`, `height`, `lang`, `group`, `cohort` and ordered `lines`. Guided language follows the matching base reference. Each WebP preserves the orientation-corrected RGB pixels with camera metadata and color profile removed.

## Interpret the result

- Keep the two cohorts separate. Report median and P90 per-photo cell error rate (CER), exact reads, reads within 2% and empty outputs. CER values are fractions. P90 uses linear interpolation at 0.9 × (n − 1) in sorted order. Treat the guided tail estimate cautiously with just four groups.
- The scorer converts blank Braille cells and runs of ASCII spaces to one word gap, trims line edges, drops empty lines and joins lines with a newline. Each gap or newline counts as one character. CER is unit-cost Levenshtein distance divided by normalized reference length. Insertions can push it above 100%.
- Missing predictions count as empty (100% error) and are also reported as `missing`. Unknown and duplicate IDs fail. `pooled_cer` divides total edits by total reference length. `median_of_group_medians` weights each text group equally.
- Use the full manifest for comparable results. Record its digest, reader version and settings. Keep captures of the same group together in any experiment. Historical Research scores used region boundaries on 30 of the 32 base photos. Rerun readers on this whole-photo protocol before comparing scores.

## Why this is a regression set

Two earlier experimental models each trained on the opposite fold. Together their pseudo-labels drew on 29 of the 32 base photos across all 19 groups. Reader development and repeated evaluations used these materials. The v4 document model used public training inputs and public checkpoint controls, with the 42 photos included in its subsequent evaluation. A reviewer used model disagreements to locate possible reference errors and checked the images. This history rules out an unseen-test claim. Use newly collected, independently transcribed groups to estimate generalization.
