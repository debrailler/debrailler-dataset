"""Synthetic transcripts only. No benchmark images or references required."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest

from debrailler_dataset import bench


def write(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')


class BenchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.manifest = Path(tmp.name, 'manifest.jsonl')
        self.predictions = Path(tmp.name, 'predictions.jsonl')
        self.rows = [
            dict(id='a', group='x', cohort='base', lines=['⠁⠃']),
            dict(id='b', group='x', cohort='base', lines=['⠁⠃']),
            dict(id='c', group='y', cohort='base', lines=['⠁']),
            dict(id='d', group='x', cohort='guided', lines=['⠁⠃']),
        ]
        write(self.manifest, self.rows)

    def test_normalize_gaps_and_line_breaks(self):
        self.assertEqual(bench.normalize(['  ⠁⠀ ⠀⠃ ', '', '⠀', '⠉']), '⠁ ⠃\n⠉')
        self.assertEqual(bench.distance('⠁ ⠃\n⠉', '⠁⠃⠉'), 2)
        self.assertEqual(bench.distance('⠁⠃', '⠁⠉'), 1)

    def test_cli_counts_missing_and_empty_in_separate_cohorts(self):
        write(self.predictions, [dict(id='c', lines=[]), dict(id='a', lines=['⠁⠃']),
                                 dict(id='b', lines=['⠃'])])
        with redirect_stdout(StringIO()) as out:
            bench.main([str(self.manifest), str(self.predictions)])
        results = json.loads(out.getvalue())
        base, guided = results['base'], results['guided']
        self.assertEqual((base['photos'], base['groups'], base['reference_chars']), (3, 2, 5))
        self.assertEqual((base['median_cer'], base['p90_cer'], base['pooled_cer']), (.5, .9, .4))
        self.assertEqual(base['median_of_group_medians'], .625)
        self.assertEqual((base['exact'], base['empty'], base['missing']), (1, 1, 0))
        self.assertEqual((guided['missing'], guided['empty'], guided['p90_cer']), (1, 1, 1))

    def test_insertions_are_not_clipped_and_two_percent_is_inclusive(self):
        result = bench.summarize([('a', '⠁', '⠁⠁⠁⠁'), ('b', '⠁' * 50, '⠁' * 49)])
        self.assertGreater(result['p90_cer'], 1)
        self.assertEqual(result['within_2pct'], 1)

    def test_invalid_predictions_and_reference_rosters(self):
        valid = dict(id='a', lines=['⠁'])
        for rows in ([valid, valid], [dict(id='z', lines=[])], [dict(id='a', lines=['print'])],
                     [dict(id='b', lines=['⣿'])], [dict(id='a', lines='⠁')], [dict(id='a')]):
            write(self.predictions, rows)
            with self.subTest(rows=rows), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                bench.main([str(self.manifest), str(self.predictions)])
        write(self.predictions, [])
        for rows in ([], self.rows * 2, [dict(self.rows[0], lines=[' '])]):
            write(self.manifest, rows)
            with self.assertRaises(ValueError):
                bench.score(self.manifest, self.predictions)

    def image_row(self):
        directory = self.manifest.parent / 'images'
        directory.mkdir()
        image = directory / 'a.pbm'
        image.write_bytes(b'P1\n2 3\n1 0\n1 0\n0 0\n')
        return dict(self.rows[0], lines=['⠃'], image='images/a.pbm',
                    sha256=hashlib.sha256(image.read_bytes()).hexdigest())

    def reader_args(self, script):
        return [str(self.manifest), str(self.predictions), '--reader', sys.executable, '-c', script]

    def test_reader_cli_roundtrip(self):
        a = self.image_row()
        b = dict(a, id='b', image='images/b.pbm', cohort='guided')
        (self.manifest.parent / b['image']).write_bytes((self.manifest.parent / a['image']).read_bytes())
        write(self.manifest, [a, b])
        script = """from pathlib import Path
import sys
assert len(sys.argv) == 3 and sys.argv[1] == '--literal=$HOME; *'
image = Path(sys.argv[2])
assert image.is_absolute() and image.read_bytes().startswith(b'P1')
if image.stem == 'a':
    print('⠃')
"""
        args = self.reader_args(script) + ['--literal=$HOME; *']
        with redirect_stdout(StringIO()) as out:
            bench.main(args)
        scores = json.loads(out.getvalue())
        self.assertEqual(scores, bench.score(self.manifest, self.predictions))
        self.assertEqual(scores['base']['exact'], 1)
        self.assertEqual(scores['guided']['empty'], 1)
        self.assertEqual(scores['guided']['missing'], 0)
        self.assertEqual(list(bench.records(self.predictions)),
                         [dict(id='a', lines=['⠃']), dict(id='b', lines=[])])
        with redirect_stderr(StringIO()), self.assertRaisesRegex(SystemExit, '2'):
            bench.main(args)

    def test_multiline_reader_preserves_output_and_scores_normalized_cells(self):
        row = self.image_row()
        row['lines'] = ['⠃ ⠁', '⠉']
        write(self.manifest, [row])
        lines = ['⠃⠀ ⠁ ', '', '⠉']
        script = "print(" + repr("\n".join(lines)) + ")"
        with redirect_stdout(StringIO()) as out:
            bench.main(self.reader_args(script))
        base = json.loads(out.getvalue())['base']
        self.assertEqual((base['exact'], base['reference_chars'], base['edits']), (1, 5, 0))
        self.assertEqual(json.loads(self.predictions.read_text(encoding='utf-8'))['lines'], lines)

    def test_reject_invalid_images_before_invoking_reader(self):
        a = self.image_row()
        target = self.manifest.parent / a['image']
        target.with_name('b.pbm').symlink_to(target)
        for bad in (dict(a, image='../a.pbm'), dict(a, image='images/wrong.pbm'),
                    dict(a, id='b', image='images/b.pbm'), dict(a, sha256='0' * 64)):
            write(self.manifest, [bad])
            with self.subTest(image=bad['image']), self.assertRaises((ValueError, OSError)):
                bench.score(self.manifest, self.predictions, reader=[sys.executable, '-c', 'pass'])
            self.assertFalse(self.predictions.exists())

    def test_reader_failure_does_not_create_predictions(self):
        write(self.manifest, [self.image_row()])
        cases = [
            ("print('print text')", 'six-dot', 5),
            ('raise SystemExit(7)', 'status 7', 5),
            ("print('⠃' * 350000)", 'row limit', 5),
            ('import time; time.sleep(1)', 'timed out', .5),
        ]
        for script, message, timeout in cases:
            with self.subTest(script=script), self.assertRaisesRegex(ValueError, message):
                command = [sys.executable, '-c', script]
                bench.score(self.manifest, self.predictions, reader=command, timeout=timeout)
            self.assertFalse(self.predictions.exists())
