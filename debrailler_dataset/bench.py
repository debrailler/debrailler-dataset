"""Run an offline reader or score whole-photo six-dot Braille transcriptions against a DebraillerBench manifest."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess

from .download import MAX_LINE, records, regular_input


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


def checked_image(root, row):
    uid = row['id']
    name = row['image']
    if not isinstance(name, str):
        raise ValueError(f'{uid}: expected an image path')
    path = Path(name)
    if path.parent != Path('images') or path.stem != uid or (root / 'images').is_symlink():
        raise ValueError(f'{uid}: expected images/<id>.<extension> under the manifest directory')
    image = root / path
    with regular_input(image) as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != row['sha256']:
            raise ValueError(f'{uid}: image SHA-256 mismatch')
    return image


def run_reader(command, images, predictions, timeout):
    """Give a trusted local command only the path, without a shell or reference text."""
    if not command or timeout <= 0:
        raise ValueError('supply a reader command and a positive timeout')
    if predictions.exists():
        raise ValueError(f'{predictions}: choose a new predictions file')
    results = []
    for uid, image in images.items():
        try:
            proc = subprocess.run([*command, str(image)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, encoding='utf-8', timeout=timeout)
            if proc.returncode:
                raise ValueError(f'reader exited with status {proc.returncode}')
            lines = proc.stdout.removesuffix('\n').split('\n') if proc.stdout else []
            normalize(lines)
        except subprocess.TimeoutExpired:
            raise ValueError(f'{uid}: reader timed out after {timeout}s') from None
        except (OSError, ValueError) as exc:
            raise ValueError(f'{uid}: {exc}') from exc
        line = json.dumps(dict(id=uid, lines=lines), ensure_ascii=False).encode('utf-8') + b'\n'
        if len(line) > MAX_LINE:
            raise ValueError(f'{uid}: prediction exceeds the JSONL row limit')
        results.append(line)
    with predictions.open('xb') as out:
        out.writelines(results)


def score(manifest, predictions, *, reader=None, timeout=120):
    images = {}
    references = {}
    for row in records(manifest):
        uid, group, cohort = row['id'], row['group'], row['cohort']
        if not all(isinstance(x, str) and x.strip() for x in (uid, group)) or uid in references:
            raise ValueError('invalid group, missing or duplicate reference ID')
        truth = normalize(row['lines'])
        if not truth or cohort not in ('base', 'guided'):
            raise ValueError('expected a nonempty reference and base or guided cohort')
        references[uid] = cohort, group, truth
        if reader is not None:
            images[uid] = checked_image(manifest.absolute().parent, row)
    if not references:
        raise ValueError('empty manifest')

    if reader is not None:
        run_reader(reader, images, predictions, timeout)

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
    cli.add_argument('predictions', type=Path, help='existing JSONL to score, or new output with --reader')
    cli.add_argument('--timeout', type=int, default=120, help='seconds per image with --reader (default 120)')
    cli.add_argument('--reader', nargs=argparse.REMAINDER, metavar='COMMAND',
                     help='last option: run COMMAND and its arguments with each image path appended')
    args = cli.parse_args(argv)
    try:
        result = score(args.manifest, args.predictions, reader=args.reader, timeout=args.timeout)
        print(json.dumps(result, indent=2))
    except (ValueError, KeyError, OSError) as exc:
        cli.error(str(exc))


if __name__ == '__main__':
    main()
