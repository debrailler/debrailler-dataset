"""Synthetic transcripts only. No benchmark images or references required."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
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
