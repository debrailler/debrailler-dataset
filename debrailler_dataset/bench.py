"""Score whole-photo six-dot Braille transcriptions against a DebraillerBench manifest."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

from .download import records


def normalize(lines):
    if not isinstance(lines, list) or any(not isinstance(line, str) for line in lines):
        raise ValueError('lines must be an array of strings')
    cleaned = []
    for line in lines:
        if any(c != ' ' and not '\u2800' <= c <= '\u283f' for c in line):
            raise ValueError('use six-dot Unicode Braille, ASCII spaces and one string per line')
        words = line.replace('\u2800', ' ').split()
        if words:
            cleaned.append(' '.join(words))
    return '\n'.join(cleaned)


def distance(reference, prediction):
    """Unit-cost Levenshtein distance, with one row of working memory."""
    if reference == prediction:
        return 0
    previous = list(range(len(reference) + 1))
    for i, actual in enumerate(prediction, 1):
        current = [i]
        for j, expected in enumerate(reference, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j-1] + (expected != actual)))
        previous = current
    return previous[-1]


def summarize(rows):
    by_group = defaultdict(list)
    edits = chars = empty = missing = 0
    rates = []
    for group, truth, prediction in rows:
        n = distance(truth, prediction or '')
        rate = n / len(truth)
        by_group[group].append(rate)
        rates.append(rate)
        edits += n
        chars += len(truth)
        empty += not prediction
        missing += prediction is None
    rates.sort()
    # Linear P90 at 0.9 * (n - 1), including one-item groups.
    i, tenth = divmod(9 * (len(rates) - 1), 10)
    p90 = rates[i] + (rates[min(i + 1, len(rates) - 1)] - rates[i]) * tenth / 10
    return dict(photos=len(rates), groups=len(by_group), median_cer=median(rates), p90_cer=p90,
                median_of_group_medians=median(median(g) for g in by_group.values()),
                exact=rates.count(0), within_2pct=sum(r <= .02 for r in rates),
                empty=empty, missing=missing, edits=edits, reference_chars=chars, pooled_cer=edits / chars)


def score(manifest, predictions):
    references = {}
    for row in records(manifest):
        uid, group, cohort = row['id'], row['group'], row['cohort']
        if not all(isinstance(x, str) and x.strip() for x in (uid, group)) or uid in references:
            raise ValueError('invalid group, missing or duplicate reference ID')
        truth = normalize(row['lines'])
        if not truth or cohort not in ('base', 'guided'):
            raise ValueError('expected a nonempty reference and base or guided cohort')
        references[uid] = cohort, group, truth
    if not references:
        raise ValueError('empty manifest')

    outputs = {}
    for row in records(predictions):
        uid = row['id']
        if not isinstance(uid, str) or uid not in references or uid in outputs:
            raise ValueError('unknown or duplicate prediction ID')
        outputs[uid] = normalize(row['lines'])

    cohorts = defaultdict(list)
    for uid, (cohort, group, truth) in references.items():
        cohorts[cohort].append((group, truth, outputs.get(uid)))
    return {name: summarize(rows) for name, rows in sorted(cohorts.items())}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('manifest', type=Path, help='extracted manifest.jsonl')
    cli.add_argument('predictions', type=Path, help='JSONL with id and lines per photo')
    args = cli.parse_args(argv)
    try:
        print(json.dumps(score(args.manifest, args.predictions), indent=2))
    except (ValueError, KeyError, OSError) as exc:
        cli.error(str(exc))


if __name__ == '__main__':
    main()
