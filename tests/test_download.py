import contextlib
from dataclasses import replace
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote

from PIL import Image

from debrailler_dataset import download as d


def url_of(name):
    p = hashlib.md5(name.encode(), usedforsecurity=False).hexdigest()
    return f'https://upload.wikimedia.org/wikipedia/commons/{p[0]}/{p[:2]}/{quote(name)}'


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class Response(io.BytesIO):
    def __init__(self, data, *, url, status=200, headers=None):
        super().__init__(data)
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = str(v)
        self.status, self.url = status, url

    def geturl(self):
        return self.url


class FixtureOpener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


class VirtualClock:
    def __init__(self):
        self.now, self.waits = 0, []

    def time(self):
        return self.now

    def sleep(self, delay):
        self.waits.append(delay)
        self.now += delay


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.metadata, self.out, self.tmpdir = self.root / 'bundle', self.root / 'local output', self.root / 'scratch'
        self.metadata.mkdir()
        self.tmpdir.mkdir()
        self.url = url_of('Synthetic & test? é.jpg')
        image = Image.new('RGB', (12, 8), (30, 70, 125))
        exif = Image.Exif()
        exif[274] = 6
        exif[272] = 'Synthetic camera metadata'
        with io.BytesIO() as raw:
            image.save(raw, 'JPEG', exif=exif)
            self.src = raw.getvalue()
        self.raw_seen = []
        self.full, self.thumb = (self.root / key for key in ('full fixture.webp', 'thumb fixture.webp'))
        sample = self.root / 'source fixture.jpg'
        sample.write_bytes(self.src)
        self.fake_materializer(sample, self.full, orientation=6, manual_rotation_ccw=0, thumbnail_path=self.thumb)
        self.raw_seen.clear()
        self.photo = d.Photo('commons-31', self.url, len(self.src), hashlib.sha1(self.src).hexdigest(), sha256(self.src),
                             6, 0, 'images/commons-31.webp', 'thumbs/commons-31.webp',
                             sha256(self.full.read_bytes()), sha256(self.thumb.read_bytes()), (8, 12))
        self.source = {'id': self.photo.id, 'url': self.photo.url, 'bytes': self.photo.bytes, 'sha1': self.photo.sha1,
                       'sha256': self.photo.sha256, 'orientation': 6, 'manual_rotation_ccw': 0,
                       'image': self.photo.image, 'output_sha256': self.photo.image_sha}
        self.label = {'id': self.photo.id, 'collection': 'commons', 'image': self.photo.image,
                      'thumbnail': self.photo.thumbnail, 'sha256': self.photo.image_sha,
                      'thumbnail_sha256': self.photo.thumb_sha, 'width': 8, 'height': 12}

    def fake_materializer(self, source, image, *, orientation, manual_rotation_ccw, thumbnail_path):
        self.raw_seen.append(source)
        self.assertEqual(source.read_bytes(), self.src)
        self.assertEqual((orientation, manual_rotation_ccw), (6, 0))
        if source.name == 'original.jpg':
            self.assertTrue(source.is_relative_to(self.tmpdir))
            self.assertFalse(source.is_relative_to(self.out))
        with Image.open(source) as incoming:
            self.assertIn(272, incoming.getexif())
            rgb = Image.frombytes('RGB', incoming.size, incoming.tobytes())
        rgb = rgb.transpose(Image.Transpose.ROTATE_270)
        rgb.save(image, 'WEBP', lossless=True, method=2, exact=True)
        rgb.thumbnail((4, 4), Image.Resampling.LANCZOS)
        rgb.save(thumbnail_path, 'WEBP', lossless=True, method=2, exact=True)

    def fixture(self, *responses):
        opener = FixtureOpener(*responses)
        clock = VirtualClock()
        return opener, clock, d.CommonsDownloader(opener, clock=clock.time, sleep=clock.sleep)

    def response(self, data=None, **kwargs):
        return Response(self.src if data is None else data, url=self.url, **kwargs)

    def write_bundle(self, sources=None, labels=None):
        originals = [self.source] if sources is None else sources
        metadata = [self.label] if labels is None else labels
        for label, rows in (('sources.jsonl', originals), ('metadata.jsonl', metadata)):
            (self.metadata / label).write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

    def retrieve(self, download, *, photos=None, materializer=None, browser=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = d.retrieve(photos or [self.photo], self.out, temp_parent=self.tmpdir,
                              downloader=download, materializer=materializer or self.fake_materializer, browser=browser)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_strict_original_paths_do_not_rewrite_or_extend_network_scope(self):
        self.assertEqual(d.original_url(self.url), self.url)
        bad = [self.url + '?tracker=1', self.url + '#x', self.url.replace('https:', 'http:'),
               self.url.replace('.org/', '.org:443/'), self.url.replace('.org/', '.org.evil.test/'),
               self.url.replace('https://', 'https://user@'), self.url.replace('/commons/', '/commons/thumb/'),
               self.url.replace('/commons/', '/commons/archive/'), self.url.replace('Synthetic', 'Wrong'),
               url_of('name/../../x.jpg'), url_of('a\\b.jpg'), url_of('a\nb.jpg'), url_of('x.png'),
               self.url.replace('Synthetic', '%252f'), self.url.replace('Synthetic', '%wrong'), '\t' + self.url]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(ValueError):
                d.original_url(url)

    def test_manifest_cross_checks_canonical_paths_digests_and_coverage(self):
        self.write_bundle(labels=[self.label, {'id': 'page-1', 'collection': 'pages'}])
        self.assertEqual(d.load_manifest(self.metadata), [self.photo])
        optional = {key: value for key, value in self.source.items() if key != 'sha256'}
        self.write_bundle([optional])
        self.assertEqual(d.load_manifest(self.metadata), [replace(self.photo, sha256=None)])
        for sources in ([dict(self.source, image='../outside.webp')], [dict(self.source, bytes=True)],
                        [dict(self.source, sha1='0'*39)], [dict(self.source, output_sha256='0'*64)],
                        [dict(self.source, unknown='abc')], [self.source, self.source], [],
                        [dict(self.source, manual_rotation_ccw=360)], [dict(self.source, orientation=9)]):
            with self.subTest(sources=sources):
                self.write_bundle(sources)
                with self.assertRaises(ValueError):
                    d.load_manifest(self.metadata)
        self.write_bundle([dict(self.source, orientation=0)])
        self.assertEqual(d.load_manifest(self.metadata), [replace(self.photo, orientation=0)])
        self.write_bundle(labels=[self.label, self.label])
        with self.assertRaisesRegex(ValueError, 'duplicate metadata ID'):
            d.load_manifest(self.metadata)
        self.write_bundle(labels=[dict(self.label, thumbnail='/abs.webp')])
        with self.assertRaisesRegex(ValueError, 'output path'):
            d.load_manifest(self.metadata)
        self.write_bundle()
        (self.metadata / 'sources.jsonl').write_text('{"id":1,"id":2}\n')
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            d.load_manifest(self.metadata)

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = d.main(['--bundle', str(self.metadata), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def embed(self, rows):
        (self.metadata / 'index.html').write_text(
            '<script type="application/json" id="catalog">' + json.dumps(rows) + '</script>',
            encoding='utf-8',
        )

    def test_cli_validates_bundle_without_network_or_output(self):
        self.write_bundle()
        self.embed([self.label])
        with patch.object(d, 'ROSTER_SIZE', 1), patch.object(d, 'ROSTER_SHA256', d.roster_pin([self.photo.id])):
            code, out, err = self.cli('--check-manifest')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('Validated 1 Commons sources', out)
        self.assertIn('no network used', out)
        self.assertFalse(self.out.exists())

    def test_cli_rejects_truncated_roster_and_every_kind_of_catalog_drift_before_fetch(self):
        original = [self.label, dict(self.label, id='commons-32', image='images/commons-32.webp',
                                    thumbnail='thumbs/commons-32.webp')]
        sources = [self.source, dict(self.source, id='commons-32', image='images/commons-32.webp',
                                     url=url_of('other sample.jpg'))]
        with patch.object(d, 'ROSTER_SIZE', 2), patch.object(d, 'ROSTER_SHA256', d.roster_pin([r['id'] for r in original])):
            for rows, manifest, embedded, error in (
                (original[:1], sources[:1], original, 'complete reviewed Commons'),
                (original[:1], sources[:1], original[:1], 'complete reviewed Commons'),
                ([original[0], dict(original[1], id='commons-33')], sources, original, 'complete reviewed Commons'),
                (original, sources[:1], original, 'one original for every'),
                (original, sources, original[:1], 'embedded catalog differs'),
                (original, sources, list(reversed(original)), 'embedded catalog differs'),
                (original, sources, [dict(original[0], width=8.0), original[1]], 'embedded catalog differs'),
            ):
                self.write_bundle(manifest, rows)
                self.embed(embedded)
                for args in (('--check-manifest',), ('--with-browser', '--output', str(self.out))):
                    with self.subTest(error=error, args=args), patch.object(d, 'retrieve') as retrieve:
                        code, _, err = self.cli(*args)
                        self.assertEqual(code, 1, err)
                        self.assertIn(error, err)
                        retrieve.assert_not_called()
                        self.assertFalse(self.out.exists())
            self.write_bundle(sources, original)
            self.embed(original)
            p = self.metadata / 'index.html'
            p.write_text(p.read_text() + '<p id="catalog">shadow catalog</p>', encoding='utf-8')
            self.assertIn('expected one embedded JSON catalog', self.cli('--check-manifest')[2])

    def test_download_verify_atomic_install_resume_and_raw_cleanup(self):
        opener, _, downloader = self.fixture(self.response(headers={'Content-Length': self.photo.bytes}))
        code, out, err = self.retrieve(downloader)
        self.assertEqual((code, err), (0, ''))
        self.assertIn('1 installed', out)
        request, timeout = opener.requests.pop()
        self.assertEqual(request.full_url, self.url)
        self.assertEqual(timeout, d.SOCKET_TIMEOUT)
        self.assertEqual(request.get_header('User-agent'), d.USER_AGENT)
        self.assertEqual(request.get_header('Accept-encoding'), 'identity')
        self.assertIsNone(request.get_header('Cookie'))
        self.assertIsNone(request.get_header('Referer'))
        self.assertTrue(self.raw_seen and not any(p.exists() for p in self.raw_seen))
        self.assertEqual(list(self.tmpdir.iterdir()), [])
        for expected, rel in ((self.full, self.photo.image), (self.thumb, self.photo.thumbnail)):
            target = self.out / rel
            self.assertEqual(expected.read_bytes(), target.read_bytes())
            with Image.open(target) as im:
                self.assertFalse(im.getexif())
        self.assertEqual(len([p for p in self.out.rglob('*') if p.is_file()]), 2)
        code, out, _ = self.retrieve(downloader)
        self.assertEqual(code, 0)
        self.assertIn('1 already verified', out)
        self.assertEqual(opener.requests, [])

    def test_browser_layer_only_adds_allowlisted_files_after_verified_assets(self):
        self.write_bundle()
        names = ('index.html', 'DATASET.md', 'CREDITS.md')
        for name in (*names, 'not-part-of-the-browser.txt'):
            (self.metadata / name).write_text('Synthetic: ' + name)
        _, _, failed = self.fixture(self.response(status=404))
        self.assertEqual(self.retrieve(failed, browser=self.metadata)[0], 1)
        self.assertFalse((self.out / 'index.html').exists())
        _, _, good = self.fixture(self.response())
        result, out, _ = self.retrieve(good, browser=self.metadata)
        self.assertEqual(result, 0)
        self.assertIn('Offline browser installed', out)
        for name in (*names, 'metadata.jsonl'):
            self.assertEqual((self.out / name).read_bytes(), (self.metadata / name).read_bytes())
        self.assertFalse((self.out / 'not-part-of-the-browser.txt').exists())
        self.assertFalse((self.out / 'sources.jsonl').exists())
        with d.directory(self.out) as fd, self.assertRaisesRegex(ValueError, 'not overwritten'):
            (self.out / 'index.html').write_text('do not replace this')
            d.install_browser(self.metadata, fd, self.tmpdir)
        self.assertEqual((self.out / 'index.html').read_text(), 'do not replace this')

    def test_actual_pixel_materializer_handles_pinned_exif_and_rotation(self):
        from debrailler_dataset.materialize_photo import materialize_photo

        raw = self.root / 'actual source.jpg'
        raw.write_bytes(self.src)
        materialize_photo(raw, self.full, orientation=6, manual_rotation_ccw=90, thumbnail_path=self.thumb)
        photo = replace(self.photo, rotation=90, size=(12, 8), image_sha=sha256(self.full.read_bytes()),
                        thumb_sha=sha256(self.thumb.read_bytes()))
        _, _, downloader = self.fixture(self.response())
        self.assertEqual(self.retrieve(downloader, photos=[photo], materializer=materialize_photo)[0], 0)
        with Image.open(self.out / photo.image) as image:
            self.assertEqual(image.size, (12, 8))
            self.assertFalse(image.getexif())

    def test_changed_pins_bad_length_missing_url_and_encoding_never_install(self):
        swapped = self.src[:-1] + bytes([self.src[-1] ^ 1])
        pairs = [(self.photo, self.response(swapped), 'source digest changed'),
                 (replace(self.photo, sha256='0'*64), self.response(), 'source digest changed'),
                 (self.photo, self.response(self.src + b'X'), 'larger than'),
                 (self.photo, self.response(self.src[:-1]), 'truncated original'),
                 (self.photo, self.response(headers={'Content-Length': self.photo.bytes+1}), 'byte count changed'),
                 (self.photo, self.response(status=404), 'pinned original is missing'),
                 (self.photo, self.response(headers={'Content-Encoding': 'gzip'}), 'identity-encoded'),
                 (self.photo, Response(self.src, url='https://invalid.test/image.jpg'), 'unexpected response URL'),
                 (self.photo, self.response(status=302), 'redirects are never followed')]
        for photo, response, error in pairs:
            with self.subTest(error=error):
                opener, _, downloader = self.fixture(response)
                code, _, err = self.retrieve(downloader, photos=[photo])
                self.assertEqual(code, 1)
                self.assertIn(error, err)
                self.assertFalse((self.out / self.photo.image).exists())
                self.assertFalse((self.out / self.photo.thumbnail).exists())
                self.assertEqual(list(self.tmpdir.iterdir()), [])
                self.assertEqual(len(opener.requests), 1)
        self.assertFalse(self.raw_seen)
        self.assertIsNone(d.RefuseRedirects().redirect_request(None, None, 301, '', None, 'https://invalid.test/'))

    def test_retry_after_is_bounded_and_stops_batch_when_host_requests_long_wait(self):
        opener, clock, downloader = self.fixture(self.response(status=429, headers={'Retry-After': 3}), self.response())
        path = self.root / 'fetch'
        downloader.fetch(self.photo, path)
        self.assertEqual(path.read_bytes(), self.src)
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(clock.waits, [3])
        opener, clock, downloader = self.fixture(self.response(status=503, headers={'Retry-After': 60}))
        photo2 = replace(self.photo, id='commons-32')
        code, out, err = self.retrieve(downloader, photos=[self.photo, photo2])
        self.assertEqual(code, 1)
        self.assertIn('stopped the batch', err)
        self.assertIn('1 not attempted', out)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(clock.waits, [])

    def test_serial_rate_and_http_error_retry_limit(self):
        opener, clock, downloader = self.fixture(self.response(), self.response())
        target = self.root / 'fetch'
        downloader.fetch(self.photo, target)
        downloader.fetch(self.photo, target)
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(clock.waits, [d.MIN_START_INTERVAL])
        fail = [HTTPError(self.url, 502, 'fake', Message(), io.BytesIO()) for _ in range(3)]
        opener, clock, downloader = self.fixture(*fail)
        with self.assertRaisesRegex(d.SourceFailure, '3 attempts made'):
            downloader.fetch(self.photo, target)
        self.assertEqual(clock.waits, [2, 4])
        self.assertEqual(len(opener.requests), 3)

    def test_attempt_deadline_triggers_retry_for_trickling_body(self):
        opener, clock, downloader = self.fixture(self.response(), self.response())
        first = next(opener.responses)
        first.read1 = lambda n: self._advance(clock, d.ATTEMPT_SECONDS + 1, self.src)
        opener.responses = iter([first, *opener.responses])
        downloader.fetch(self.photo, self.root / 'fetch')
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(clock.waits, [d.ATTEMPT_SECONDS + 1, 2])

    @staticmethod
    def _advance(clock, seconds, result):
        clock.sleep(seconds)
        return result

    def test_wrong_webp_thumb_or_dimensions_never_install_either_output(self):
        for photo, error in ((replace(self.photo, thumb_sha='0'*64), 'toolchain'),
                             (replace(self.photo, size=(1, 1)), 'unexpected dimensions')):
            _, _, downloader = self.fixture(self.response())
            result, _, err = self.retrieve(downloader, photos=[photo])
            self.assertEqual(result, 1)
            self.assertIn(error, err)
            self.assertEqual(list((self.out / 'images').iterdir()), [])
            self.assertEqual(list((self.out / 'thumbs').iterdir()), [])

    def test_symlinks_unexpected_content_and_no_clobber(self):
        outside = self.root / 'outside'
        outside.mkdir()
        self.out.symlink_to(outside, target_is_directory=True)
        opener, _, downloader = self.fixture()
        with self.assertRaises(OSError):
            self.retrieve(downloader)
        self.out.unlink()
        self.out.mkdir()
        (self.out / 'images').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.retrieve(downloader)
        (self.out / 'images').unlink()
        (self.out / 'images').mkdir()
        external = outside / 'image.webp'
        external.write_bytes(b'do not change')
        output = self.out / self.photo.image
        output.symlink_to(external)
        self.assertEqual(self.retrieve(downloader)[0], 1)
        self.assertEqual(external.read_bytes(), b'do not change')
        output.unlink()
        output.write_bytes(b'wrong existing file')
        result, _, err = self.retrieve(downloader)
        self.assertEqual(result, 1)
        self.assertIn('not overwritten', err)
        self.assertFalse(opener.requests)
        self.assertEqual(output.read_bytes(), b'wrong existing file')
        with d.directory(output.parent) as fd, self.assertRaisesRegex(ValueError, 'not overwritten'):
            d.install(self.full, fd, output.name, self.photo.image_sha)
        self.assertEqual(list(output.parent.iterdir()), [output])
        self.assertEqual(output.read_bytes(), b'wrong existing file')


if __name__ == '__main__':
    unittest.main()
