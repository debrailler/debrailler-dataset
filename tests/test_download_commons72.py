"""Synthetic-only tests. No connection to Commons and no repository photos."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from email.message import Message
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image, PngImagePlugin, MpoImagePlugin
from debrailler_dataset import commons, download_commons72 as app, download_optional

d, f = app.digest, app.frames
MARKER = 'FAKE-private-camera-9A2'
LINK = 'https://creativecommons.org/licenses/by-sa/4.0'
SELECT = 'commons-300000001'


def sample(kind='JPEG', index=None):
    png, stale = kind == 'PNG', kind == 'JPEG_STALE_MPF'
    mpo = kind == 'MPO' or stale
    filename = 'Synthetic.png' if png else 'Synthetic.jpg'
    title = 'File:' + filename
    page = 'https://commons.wikimedia.org/wiki/' + title
    shard = hashlib.md5(filename.encode(), usedforsecurity=False).hexdigest()[:2]
    url = f'https://upload.wikimedia.org/wikipedia/commons/{shard[0]}/{shard}/{filename}'
    exif = Image.Exif()
    exif[274] = 1 if stale else 6
    exif[272] = MARKER
    exif[34853] = {1: 'N', 2: (1.0, 2.0, 3.0), 3: 'E', 4: (1.0, 2.0, 3.0)}
    buf = BytesIO()
    primary = Image.new('RGB', (12, 8), 'red')
    if png:
        notes = PngImagePlugin.PngInfo()
        notes.add_text('Comment', MARKER)
        Image.new('RGBA', primary.size, (255, 0, 0, 128)).save(buf, 'PNG', exif=exif, pnginfo=notes)
    elif mpo:
        secondary = Image.new('RGB', (12, 8), 'blue')
        primary.save(buf, 'MPO', save_all=True, append_images=[secondary], exif=exif)
    else:
        primary.save(buf, 'JPEG', exif=exif, xmp=MARKER.encode(), progressive=True)
    raw = buf.getvalue()
    if stale:
        with MpoImagePlugin.MpoImageFile(BytesIO(raw)) as im:
            raw = raw[:im.mpinfo[0xb002][0]['Size']]
    if index is None:
        index = 1 if kind == 'MPO' else 0
    with Image.open(BytesIO(raw)) as im:
        im.seek(index)
        orientation = im.getexif().get(274, 1)
        rgb = d(im.convert('RGB').tobytes())
    frame = {'container': kind, 'frame_count': 2 if kind == 'MPO' else 1, 'frame_index': index,
             'width': 12, 'height': 8, 'orientation': orientation, 'rgb_sha256': rgb,
             'reference_sha256': d(b'historical reference'), 'binding_review_sha256': d(b'intended view check')}
    if stale:
        frame.update(declared_frames=2, primary_end=len(raw))
    src = {'page_title': title, 'file_page': page, 'uploaded_at': '2013-09-16T13:21:46Z',
           'sha1': hashlib.sha1(raw, usedforsecurity=False).hexdigest(), 'bytes': len(raw),
           'width': 12, 'height': 8, 'mime': 'image/png' if png else 'image/jpeg'}
    ref = {'width': 8 if orientation == 6 else 12, 'height': 12 if orientation == 6 else 8,
           'manual_rotation_ccw': 0, 'sha256': frame['reference_sha256']}
    rights = {'handling': 'opt_in_with_scope_warning', 'photo_license': 'CC BY-SA 4.0', 'photo_license_url': LINK,
              'credit_required': True, 'credit_provenance': 'Retain exact attribution',
              'warning_codes': ['depicted_work'], 'label_scope_warning': 'coordinates_only_after_scope_review',
              'public_warning': 'Focal map may carry separate rights.', 'fop_or_permission_notice': True}
    credit = {'source': page, 'title': title, 'display': 'Synthetic credit', 'original_source': None,
              'license': rights['photo_license'], 'license_url': LINK}
    review = {'original_sha256': d(raw), 'url': url, 'lastrevid': 400000002, 'credit': credit,
              'notices': ['Preserve this synthetic notice.'], 'frame': frame, 'credit_review_sha256': d(b'credit audit')}
    row = {'id': SELECT, 'status': app.ALLOWED, 'source': src, 'reference': ref,
           'rights': rights, 'review': review, 'label_scope': 'region_only'}
    return row, raw


class Response(BytesIO):
    def __init__(self, value, mime='application/json', status=200):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.status, self.url = status, None
        self.headers = Message()
        self.headers['Content-Type'] = mime
        self.headers['Content-Length'] = str(len(self.getvalue()))

    def geturl(self):
        return self.url


class FakeOpener:
    def __init__(self, replies):
        self.replies, self.requests = iter(replies), []

    def open(self, request, timeout):
        self.requests.append(request)
        response = next(self.replies)
        response.url = response.url or request.full_url
        return response


def pages(r):
    s, v = r['source'], r['review']
    photo = {'url': v['url'] + '?' + commons.TRACKING, 'descriptionurl': s['file_page'], 'timestamp': s['uploaded_at'],
             'sha1': s['sha1'], 'size': s['bytes'], 'width': s['width'], 'height': s['height'], 'mime': s['mime'],
             'extmetadata': {'LicenseShortName': {'value': 'CC BY-SA 4.0'}, 'LicenseUrl': {'value': LINK},
                             'Restrictions': {'value': ''}}}
    page = {'pageid': int(r['id'][8:]), 'ns': 6, 'lastrevid': v['lastrevid'], 'title': s['page_title'],
            'canonicalurl': s['file_page'], 'imageinfo': [photo]}
    notices = {'pageid': page['pageid'], 'title': page['title'], 'revid': v['lastrevid'],
               'categories': [{'category': 'Example'}], 'templates': [{'title': 'Template:Information'}],
               'parsewarnings': []}
    return {'batchcomplete': True, 'query': {'pages': [page]}}, {'parse': notices}


def replies(row, raw):
    return [Response(p) for p in pages(row)] + [Response(raw, row['source']['mime'])]


class Tests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.out, self.tmp = self.root / 'local', self.root / 'temporary'
        self.tmp.mkdir()
        (self.root / 'inputs').mkdir()
        self.manifest = self.root / 'inputs/catalog.jsonl'
        self.manifest.touch()
        self.row, self.raw = sample()
        self.args = ['--manifest', str(self.manifest)]
        self.net = patch('socket.socket.connect', side_effect=AssertionError('unexpected network'))
        self.blocked = self.net.start()
        self.addCleanup(self.net.stop)

    def tearDown(self):
        self.blocked.assert_not_called()

    def cli(self, *args):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            ret = app.main([*self.args, *args])
        return ret, out.getvalue(), err.getvalue()

    def stage(self, row, raw, responses=None):
        opener = FakeOpener(replies(row, raw) if responses is None else responses)
        self.opener, self.slept, self.errors = opener, [], StringIO()
        with patch.object(app, 'load_catalog', return_value=([row], {row['id']: row})), \
                patch.object(app, 'Client', return_value=app.Client(opener, clock=lambda: 0, sleep=self.slept.append)), \
                redirect_stdout(StringIO()), redirect_stderr(self.errors):
            return app._download([row], self.manifest, self.out)

    def test_jpeg_and_png_pair_no_private_metadata(self):
        for kind in ('JPEG', 'PNG'):
            self.out = self.root / kind
            row, raw = sample(kind)
            self.assertIn(MARKER.encode(), raw)
            self.assertEqual(self.stage(row, raw), 0)
            folder = self.out / SELECT
            self.assertEqual(set(x.name for x in folder.iterdir()), {SELECT + '.webp', SELECT + '.credit.json'})
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
            body = (folder / (SELECT + '.credit.json')).read_bytes()
            image = (folder / (SELECT + '.webp')).read_bytes()
            self.assertNotIn(MARKER.encode(), body + image)
            self.assertEqual(image[12:16], b'VP8L')
            self.assertEqual(len(image), 20 + int.from_bytes(image[16:20], 'little') + image[16] % 2)
            receipt = json.loads(body)
            for k in ('credit', 'notices', 'original_sha256'):
                self.assertEqual(receipt[k], row['review'][k])
            self.assertEqual(receipt['rights'], row['rights'])
            self.assertNotIn('transcript', receipt)
            self.assertNotIn('cells', receipt)
            self.assertEqual(receipt['local_webp_sha256'], d(image))
            self.assertEqual(receipt['file_page_revision'], row['review']['lastrevid'])
            self.assertTrue(receipt['changes'])
            with Image.open(BytesIO(image)) as im:
                self.assertEqual(im.size, (8, 12))
                self.assertFalse(im.getexif())
                if kind == 'PNG':
                    self.assertEqual(im.getpixel((0, 0)), (255, 127, 127))
            self.assertEqual(self.slept, [app.SPACE, app.SPACE])
            self.assertEqual([urlsplit(r.full_url).hostname for r in self.opener.requests],
                             ['commons.wikimedia.org'] * 2 + ['upload.wikimedia.org'])
            self.assertEqual(self.opener.requests[-1].full_url, row['review']['url'])
            self.assertTrue(all(r.get_header('User-agent') == app.base.USER_AGENT for r in self.opener.requests))
            if kind == 'PNG':
                with self.assertRaises(ValueError):
                    app.base.original_url(row['review']['url'])
            self.assertFalse(any('Cookie' in r.headers or 'Authorization' in r.headers for r in self.opener.requests))

    def test_mpo_nonzero_and_zero_only_with_explicit_binding(self):
        for index in (1, 0):
            self.out = self.root / f'index-{index}'
            row, raw = sample('MPO', index)
            self.assertEqual(self.stage(row, raw), 0)
            with Image.open(self.out / SELECT / (SELECT + '.webp')) as im:
                self.assertEqual(im.n_frames, 1)
                self.assertGreater(im.getpixel((0, 0))[index * 2], 245)
                self.assertNotIn('mp', im.info)
            body = json.loads((self.out / SELECT / (SELECT + '.credit.json')).read_bytes())
            self.assertEqual(body['selected_frame'], row['review']['frame'])
            self.assertIn('every embedded frame', body['transfer'])

    def test_mpo_wrong_index_missing_evidence_and_unexpected_frame_fail(self):
        row, raw = sample('MPO')
        for change in ({'frame_count': 3}, {'frame_index': 0}, {'frame_index': 2}, {'frame_index': False},
                       {'orientation': 3}, {'rgb_sha256': '0' * 64}, {'reference_sha256': 'a' * 64},
                       {'container': 'JPEG', 'frame_count': 1, 'frame_index': 0},
                       {'binding_review_sha256': None}, {'width': 120}):
            self.out = self.root / str(len(list(self.root.iterdir())))
            variant = deepcopy(row)
            variant['review']['frame'].update(change)
            self.assertEqual(self.stage(variant, raw), 1)
            self.assertEqual(list(self.out.iterdir()), [])
        for field in f.FRAME_KEYS:
            variant = deepcopy(row)
            del variant['review']['frame'][field]
            with self.assertRaises(ValueError):
                app.validate_record(variant)
        raw_path = self.tmp / 'raw'
        raw_path.write_bytes(raw)
        row['review']['frame'] = sample('MPO', 0)[0]['review']['frame']
        row['review']['frame'].update(container='JPEG', frame_count=1)
        with self.assertRaises(ValueError):
            f.render(row, raw_path, self.tmp / 'leak')

    def test_stale_mpf_requires_exact_exception_and_no_trailing_bytes(self):
        row, raw = sample('JPEG_STALE_MPF')
        with self.assertRaises(ValueError):
            app.validate_record(row)
        with patch.object(app, 'STALE_ORIGINALS', {SELECT: d(raw)}), \
                patch.object(app, 'FOLLOWUP_REVIEW', row['review']['frame']['binding_review_sha256']):
            self.assertEqual(self.stage(row, raw), 0)
            self.assertTrue((self.out / SELECT / (SELECT + '.webp')).is_file())
            wrong = deepcopy(row)
            wrong['review']['original_sha256'] = '0' * 64
            with self.assertRaises(ValueError):
                app.validate_record(wrong)
        for malformed in (raw + b'\0', raw[:-1], sample('MPO')[1]):
            with self.assertRaises(ValueError):
                f.jpeg_frame(malformed, dict(row['review']['frame'], primary_end=len(malformed)))
        with self.assertRaises(ValueError):
            f.jpeg_frame(raw, dict(row['review']['frame'], declared_frames=3))

    def reviewed_pair(self, gap=b''):
        row, _ = sample('MPO', 0)
        buf = BytesIO()
        Image.new('RGB', (12, 8), 'red').save(buf, 'MPO', save_all=True,
                                             append_images=[Image.new('RGB', (6, 4), 'red')])
        raw = bytearray(buf.getvalue())
        # Synthetic Pillow writer uses little-endian MP entries at TIFF+50.
        # Mark the auxiliary image as the reviewed VGA thumbnail.
        table = raw.index(b'MPF\0') + 4 + 50
        self.assertEqual(raw[table:table+4], b'\0\0\3\0')
        raw[table+16:table+20] = b'\1\0\1\0'
        if gap:
            end = f.jpeg_end(raw, 0)[0]
            offset = int.from_bytes(raw[table+24:table+28], 'little')
            raw[table+24:table+28] = (offset + len(gap)).to_bytes(4, 'little')
            raw[end:end] = gap
        raw = bytes(raw)
        row['source'].update(bytes=len(raw), sha1=hashlib.sha1(raw, usedforsecurity=False).hexdigest())
        row['reference'].update(width=12, height=8, sha256=d(raw))
        row['review']['original_sha256'] = d(raw)
        frame = row['review']['frame']
        del frame['rgb_sha256']
        frame.update(binding='exact_historical_mpo_primary', reference_sha256=d(raw), orientation=1,
                     binding_review_sha256=app.FRAME_AUDIT, auxiliary_size=[6, 4])
        return row, raw

    def test_exact_historical_mpo_requires_primary_and_reviewed_thumbnail(self):
        row, raw = self.reviewed_pair()
        frame = row['review']['frame']
        self.assertEqual(self.stage(row, raw), 0)
        with self.assertRaises(ValueError):
            f.jpeg_frame(raw, dict(frame, auxiliary_size=[4, 3]))
        for change in ({'frame_index': 1}, {'orientation': 'source_exif'}, {'binding_review_sha256': d(b'bad')},
                       {'auxiliary_size': [12, 8]}, {'reference_sha256': d(b'another image')}):
            v = deepcopy(row)
            v['review']['frame'].update(change)
            with self.assertRaises(ValueError):
                app.as_photo(v)
        with self.assertRaises(ValueError):
            row['review']['original_sha256'] = d(b'unrelated file')
            app.as_photo(row)

    def test_nonadjacent_mpo_frames_only_for_reviewed_source_boundaries_and_pixels(self):
        gap = MARKER.encode().ljust(459, b'x')
        row, raw = self.reviewed_pair(gap)
        end = f.jpeg_end(raw, 0)[0]
        with Image.open(BytesIO(raw)) as im:
            pixels = d(im.convert('RGB').tobytes())
        layout = (end, end + 459, len(raw), d(gap), pixels)
        frame = row['review']['frame']
        self.assertEqual(self.stage(row, raw), 1)
        self.assertIn(app.DIAGNOSTICS['layout'], self.errors.getvalue())
        self.assertEqual(list(self.out.iterdir()), [])
        self.out = self.root / 'approved'
        with patch.dict(f.REVIEWED_LAYOUTS, {d(raw): layout}):
            self.assertEqual(f.jpeg_frame(raw, frame), raw[:end])
            self.assertEqual(self.stage(row, raw), 0)
            image = (self.out / SELECT / (SELECT + '.webp')).read_bytes()
            self.assertNotIn(MARKER.encode(), image)
            with Image.open(BytesIO(image)) as im:
                self.assertEqual(pixels, d(im.convert('RGB').tobytes()))
            for altered in (raw + b'\0', raw[:end] + b'x' + raw[end+1:], raw[:end] + raw[end+1:]):
                with self.assertRaises(ValueError):
                    f.jpeg_frame(altered, frame)
            # Same length, different preliminary source pins may never use that gap.
            alt, other = self.reviewed_pair(b'z' * 459)
            with self.assertRaises(ValueError):
                f.jpeg_frame(other, alt['review']['frame'])
        for i in range(5):
            invalid = list(layout)
            invalid[i] = invalid[i] + 1 if i < 3 else 'a' * 64
            self.out = self.root / f'wrong-{i}'
            with patch.dict(f.REVIEWED_LAYOUTS, {d(raw): tuple(invalid)}):
                self.assertEqual(self.stage(row, raw), 1)
                self.assertEqual(list(self.out.iterdir()), [])

    def test_public_diagnostic_excludes_private_values(self):
        secret = MARKER + ' /private/tmp/sensitive ?token=SECRET'
        for key, target, member in (('render', f, 'render'), ('receipt', app, 'receipt'),
                                    ('install', commons, 'install_pair'), ('page', commons, 'current_version'),
                                    ('notices', commons, 'check_notices'), ('source', app.Client, '_fetch_once')):
            self.out = self.root / key
            with patch.object(target, member, side_effect=ValueError(secret)):
                self.assertEqual(self.stage(self.row, self.raw), 1)
            self.assertEqual(self.errors.getvalue(), f'{SELECT} {app.DIAGNOSTICS[key]} Batch stopped.\n')
            self.assertEqual(list(self.out.iterdir()), [])
        self.out = self.root / 'rate'
        self.assertEqual(self.stage(self.row, self.raw, [Response({}, status=429)]), 1)
        self.assertIn('Retry-After', self.errors.getvalue())
        self.assertEqual(len(self.opener.requests), 1)

    def test_sole_still_exact_exif_and_dimensions(self):
        for kind in ('JPEG', 'PNG'):
            row, raw = sample(kind)
            self.out = self.root / kind
            frame = row['review']['frame']
            del frame['rgb_sha256']
            frame.update(width=8, height=12, binding='sole_original_still', binding_review_sha256=app.FRAME_AUDIT,
                         orientation='source_exif')
            row['source'].update(width=8, height=12)
            self.assertEqual(self.stage(row, raw), 0)
            receipt = json.loads((self.out / SELECT / (SELECT + '.credit.json')).read_bytes())
            self.assertEqual(receipt['observed_orientation'], 6)
            frame['orientation'] = 1
            self.out = self.root / (kind + '-bad')
            self.assertEqual(self.stage(row, raw), 1)
            self.assertEqual(list(self.out.iterdir()), [])

    def test_live_cc0_correction_requires_matching_live_photo_license(self):
        row, raw = sample()
        row['id'] = 'commons-53119307'
        row['rights'].update(photo_license='Public domain', photo_license_url=None, credit_required=False,
                             warning_codes=['license_alt'])
        row['review']['credit'].update(license='CC0', license_url='https://creativecommons.org/publicdomain/zero/1.0/')
        self.assertEqual(self.stage(row, raw), 1)
        self.assertEqual(len(self.opener.requests), 1)
        self.out = self.root / 'good'
        a, b = pages(row)
        meta = a['query']['pages'][0]['imageinfo'][0]['extmetadata']
        meta.update(LicenseShortName={'value': 'CC0'}, LicenseUrl={'value': row['review']['credit']['license_url']})
        self.assertEqual(self.stage(row, raw, [Response(a), Response(b), Response(raw, 'image/jpeg')]), 0)

    def test_animated_and_concatenated_inputs(self):
        with self.assertRaises(ValueError):
            f.jpeg_frame(self.raw * 2, self.row['review']['frame'])
        buf = BytesIO()
        Image.new('RGB', (3, 5), 'red').save(buf, 'PNG', save_all=True, append_images=[Image.new('RGB', (3, 5))])
        for raw in (buf.getvalue(), sample('PNG')[1] + b'X'):
            with self.assertRaises(ValueError):
                f.png_frame(raw)

    def test_older_upload_cursor_is_not_followed_and_does_not_skip_notices(self):
        items = replies(self.row, self.raw)
        payload, _ = pages(self.row)
        payload.pop('batchcomplete')
        payload['continue'] = {'iistart': '2013-09-16T13:19:44Z', 'continue': '||info'}
        items[0] = Response(payload)
        self.assertEqual(self.stage(self.row, self.raw, items), 0)
        requests = [req.full_url for req in self.opener.requests]
        self.assertEqual(len(requests), 3)
        self.assertTrue(all('iistart=' not in url and 'continue=' not in url for url in requests))
        self.assertIn('action=parse', requests[1])
        self.assertEqual(requests[-1], self.row['review']['url'])

    def test_busy_api_or_file_stops_without_a_retry(self):
        for i in range(3):
            self.out = self.root / str(i)
            items = replies(self.row, self.raw)
            items[i] = Response({'error': {'code': 'maxlag'}}) if i < 2 else Response(b'', status=429)
            self.assertEqual(self.stage(self.row, self.raw, items), 1)
            self.assertIn('Retry-After', self.errors.getvalue())
            self.assertEqual(len(self.opener.requests), i + 1)
            self.assertEqual(list(self.out.iterdir()), [])

    def test_bad_live_identity_license_and_warning_before_original(self):
        for i, bad in enumerate(('width', 'revision', 'timestamp', 'license', 'privacy', 'missing', 'warning',
                                 'parse', 'sha1', 'url', 'restriction', 'redirect', 'mirror', 'content-type', 'oversize')):
            a, b = pages(self.row)
            page = a['query']['pages'][0]
            current = page['imageinfo'][0]
            if bad in ('width', 'timestamp', 'url', 'sha1'):
                current[bad] = 'changed'
            if bad == 'revision':
                page['lastrevid'] += 1
            if bad == 'license':
                current['extmetadata']['LicenseShortName']['value'] = 'CC BY 4.0'
            if bad == 'privacy':
                b['parse']['templates'].append({'title': 'Template:Personality rights'})
            if bad == 'restriction':
                current['extmetadata']['Restrictions']['value'] = 'unknown'
            if bad == 'missing':
                del b['parse']['categories']
            if bad == 'warning':
                b['parse']['categories'].append({'category': 'Deletion requests'})
            if bad == 'parse':
                b['parse']['parsewarnings'] = ['unavailable']
            replies_ = [Response(a), Response(b)]
            if bad == 'redirect':
                replies_[0].status = 302
            if bad == 'mirror':
                replies_[0].url = 'https://mirrored.example/api'
            if bad == 'content-type':
                replies_[0].headers.replace_header('Content-Type', 'text/html')
            if bad == 'oversize':
                replies_[0].headers.replace_header('Content-Length', str(app.MAX_API + 1))
            self.out = self.root / str(i)
            self.assertEqual(self.stage(self.row, self.raw, replies_), 1, bad)
            self.assertEqual(list(self.out.iterdir()), [], bad)
            self.assertTrue(all(r.full_url.startswith(commons.API + '?') for r in self.opener.requests), bad)

    def test_bad_original_bounds_mime_and_rate_limit(self):
        for i, bad in enumerate(('mime', 'location', 'chunked', 'length', 'missing', 'smaller', 'larger', 'digest',
                                 'sha256', 'rate', 'encoding', 'duplicate')):
            row = deepcopy(self.row)
            self.out = self.root / str(i)
            items = replies(row, self.raw)
            picture = items[-1]
            if bad == 'mime':
                picture.headers.replace_header('Content-Type', 'text/plain')
            elif bad == 'location':
                picture.url = 'https://other.invalid/file.jpg'
            elif bad == 'chunked':
                picture.headers['Transfer-Encoding'] = 'chunked'
            elif bad == 'length':
                picture.headers.replace_header('Content-Length', '1')
            elif bad == 'missing':
                del picture.headers['Content-Length']
            elif bad == 'smaller':
                picture.truncate(20)
            elif bad == 'larger':
                picture.seek(0, 2)
                picture.write(b'X')
                picture.seek(0)
            elif bad == 'digest':
                picture.write(b'X')
                picture.seek(0)
            elif bad == 'sha256':
                row['review']['original_sha256'] = 'b' * 64
            elif bad == 'rate':
                items[0].status = 429
            elif bad == 'encoding':
                picture.headers['Content-Encoding'] = 'gzip'
            elif bad == 'duplicate':
                picture.headers['Content-Type'] = 'text/plain'
            self.assertEqual(self.stage(row, self.raw, items), 1, bad)
            self.assertEqual(list(self.out.iterdir()), [], bad)
            if bad == 'rate':
                self.assertEqual(len(self.opener.requests), 1)

    def test_bad_privacy_credit_and_transport_inputs(self):
        for section, key, value in (
                ('source', 'width', 16384), ('source', 'bytes', True), ('source', 'transcript', 'unapproved'),
                ('credit', 'license', 'CC BY-NC 4.0'), ('credit', 'license_url', 'https://evil.example/'),
                ('credit', 'source', 'https://commons.wikimedia.org/wiki/File:Wrong.jpg'),
                ('rights', 'handling', 'targeted_review_before_public_raw_fetch'),
                ('rights', 'warning_codes', ['bystander']), ('rights', 'warning_codes', ['private_details']),
                ('rights', 'warning_codes', []), ('rights', 'public_warning', 'a@example.test'),
                ('review', 'lastrevid', True), ('review', 'notices', []), ('review', 'original_sha256', ''),
                ('review', 'url', 'https://attacker.invalid/'), ('review', 'url', self.row['review']['url'] + '?'),
                ('review', 'url', self.row['review']['url'].replace('https:', 'http:')),
                ('credit', 'display', 'a@example.test'), ('credit', 'display', '<b>HTML</b>'),
                ('credit', 'license_url', 'https://creativecommons.org/licenses/by/4.0'),
                ('credit', 'original_source', 'https://other.invalid/'),
                ('source', 'file_page', 'https://commons.wikimedia.org/wiki/File:Another.jpg')):
            row = deepcopy(self.row)
            part = row[section] if section != 'credit' else row['review']['credit']
            part[key] = value
            with self.assertRaises((ValueError, TypeError), msg=key):
                app.as_photo(row)

    def test_failure_after_first_install_leaves_no_pair(self):
        def fail(*args):
            raise OSError('synthetic')
        with patch.object(commons, 'exclusive_directory_rename', return_value=fail):
            self.assertEqual(self.stage(self.row, self.raw), 1)
        self.assertEqual(list(self.out.iterdir()), [])
        with self.assertRaises(ValueError):
            self.stage(self.row, self.raw)

    def test_staging_failure_and_derivative_limits_leave_no_partial_pair(self):
        install = app.base.install

        def fail_credit(path, fd, name, pin):
            if name.endswith('.credit.json'):
                [staged] = self.out.iterdir()
                self.assertTrue(staged.is_dir() and staged.name.startswith('.pending-'))
                self.assertFalse((self.out / SELECT).exists())
                raise OSError('synthetic credit write failed')
            return install(path, fd, name, pin)

        with patch.object(app.base, 'install', side_effect=fail_credit):
            self.assertEqual(self.stage(self.row, self.raw), 1)
        self.assertIn(app.DIAGNOSTICS['install'], self.errors.getvalue())
        self.assertEqual(list(self.out.iterdir()), [])

        self.out = self.root / 'small'
        with patch.object(app, 'MAX_BATCH_DERIVATIVE', 1):
            self.assertEqual(self.stage(self.row, self.raw), 1)
        self.assertIn(app.DIAGNOSTICS['receipt'], self.errors.getvalue())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_atomic_commit_refuses_even_an_empty_concurrent_destination(self):
        publish = commons.exclusive_directory_rename()
        for populated in (False, True):
            with self.subTest(populated=populated):
                self.out = self.root / f'concurrent-{populated}'
                identities = []

                def race(fd, staged, rid):
                    ready = self.out / staged
                    self.assertEqual(len(list(ready.iterdir())), 2)
                    os.mkdir(rid, mode=0o700, dir_fd=fd)
                    competing = self.out / rid
                    if populated:
                        (competing / 'untouched').write_bytes(b'other writer')
                    identities.append(competing.stat().st_ino)
                    publish(fd, staged, rid)

                with patch.object(commons, 'exclusive_directory_rename', return_value=race):
                    self.assertEqual(self.stage(self.row, self.raw), 1)
                competing = self.out / SELECT
                self.assertEqual(list(self.out.iterdir()), [competing])
                self.assertEqual(competing.stat().st_ino, identities[0])
                self.assertEqual([f.name for f in competing.iterdir()], ['untouched'] if populated else [])

    def test_changed_selection_is_rejected_at_download_boundary(self):
        changed = deepcopy(self.row)
        changed['review']['frame']['frame_index'] = 1
        with patch.object(app, 'load_catalog', return_value=([self.row], {SELECT: self.row})), \
                patch.object(app, 'Client') as client, self.assertRaises(ValueError):
            app._download([changed], self.manifest, self.out)
        self.assertFalse(self.out.exists())
        client.assert_not_called()

    def test_output_scope(self):
        for i, marker in enumerate(('.git', 'labels.jsonl', 'index.html', 'sources.jsonl', 'metadata.jsonl',
                                    'DATASET.md', 'CREDITS.md', 'SOURCES.md', 'candidate-sources.jsonl', 'commons72.jsonl')):
            path = self.root / str(i)
            path.mkdir()
            (path / marker).touch()
            self.out = path / 'out'
            with self.assertRaises(ValueError):
                self.stage(self.row, self.raw)
            self.assertFalse(self.out.exists())
        self.out = self.manifest.parent / 'out'
        with self.assertRaises(ValueError):
            self.stage(self.row, self.raw)
        link = self.root / 'alias'
        link.symlink_to(self.tmp, target_is_directory=True)
        for existing in (self.tmp, link):
            self.out = existing
            with self.assertRaises(ValueError):
                self.stage(self.row, self.raw)
            self.assertFalse(self.opener.requests)
        self.out = link / 'out'
        with self.assertRaises((ValueError, OSError)):
            self.stage(self.row, self.raw)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_deprecated_command_uses_only_the_current_catalog_and_controls(self):
        self.manifest.write_text('{"id":"commons-1","review":"source-verified; optional local review only"}\n')
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err, patch.object(app, 'Client') as client:
            self.assertEqual(download_optional.main([*self.args, '--check-manifest']), 1)
            self.assertIn('SHA-256 mismatch', err.getvalue())
            self.assertIn('download_commons72', err.getvalue())
            with self.assertRaises(SystemExit) as exc:
                download_optional.main([*self.args, '--id', SELECT, '--output', str(self.out), '--acknowledge'])
            self.assertEqual(exc.exception.code, 2)
            with patch.object(app, 'load_catalog', return_value=([self.row], {SELECT: self.row})):
                self.assertEqual(download_optional.main([*self.args, '--preview', '--id', SELECT]), 0)
                self.assertIn(self.row['rights']['public_warning'], out.getvalue())
                self.assertIn('--acknowledge-scope --acknowledge-original', out.getvalue())
            client.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_selection_bounds_and_confirmations_bind_exact_id_order(self):
        rows = [dict(self.row, id=f'commons-{i}') for i in range(1, 18)]
        visible = {r['id']: r for r in rows}
        args = [arg for rid in visible for arg in ('--id', rid)]
        with patch.object(app, 'load_catalog', return_value=(rows, visible)), patch.object(app, 'Client') as client:
            self.assertEqual(self.cli('--preview', *args)[0], 1)
            self.assertEqual(self.cli('--preview', *args[:-2])[0], 0)
            with patch.object(app, 'MAX_BATCH_SOURCE', len(self.raw)):
                self.assertEqual(self.cli('--preview', *args[:4])[0], 1)
            status, preview, _ = self.cli('--preview', *args[:4])
            self.assertEqual(status, 0)
            confirm = preview.split('--confirm ')[1].split()[0]
            status, _, _ = self.cli('--fetch', *args[2:4], *args[:2], '--output', str(self.out),
                                    '--confirm', confirm, '--acknowledge-scope', '--acknowledge-original')
            self.assertEqual(status, 1)
            client.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_actual_selection_preview_confirmation_and_cli(self):
        # Trust injection is test-only. Production accepts only the pinned catalog.
        with patch.object(app, 'load_catalog', return_value=([self.row], {SELECT: self.row})):
            args = ['--id', SELECT]
            status, printed, _ = self.cli('--preview', *args)
            self.assertEqual(status, 0)
            self.assertIn(self.row['rights']['public_warning'], printed)
            self.assertIn('every embedded frame', printed)
            self.assertIn('Synthetic credit', printed)
            confirm = printed.split('--confirm ')[1].split()[0]
            fetch = ['--fetch', *args, '--output', str(self.out), '--acknowledge-scope', '--acknowledge-original']
            for flags in ([], ['--fetch'], ['--id', SELECT], ['--preview', *args, '--frame', '0'],
                          fetch, fetch[:-1] + ['--confirm', confirm], ['--preview', '--all'],
                          ['--preview', *args, '--output', str(self.out)]):
                with self.assertRaises(SystemExit):
                    self.cli(*flags)
            for flags in (['--preview', '--id', 'withheld-01'], ['--preview', *args, *args],
                          [*fetch, '--confirm', 'wrong']):
                self.assertEqual(self.cli(*flags)[0], 1)
            self.assertFalse(self.out.exists())
            client = app.Client(FakeOpener(replies(self.row, self.raw)), clock=lambda: 0, sleep=lambda _: None)
            with patch.object(app, 'Client', return_value=client):
                self.assertEqual(self.cli(*fetch, '--confirm', confirm)[0], 0)
            self.assertTrue((self.out / SELECT / (SELECT + '.webp')).is_file())
            self.assertEqual((self.out / SELECT / (SELECT + '.credit.json')).stat().st_mode & 0o777, 0o600)

    def test_reviewed_privacy_warning_requires_the_exact_scope_and_evidence(self):
        for rid in app.READABLE | app.STATIONS:
            row = deepcopy(self.row)
            row['id'] = rid
            with self.assertRaises(ValueError):
                app.validate_record(row)
            row['label_scope'] = 'region_only' if rid in app.READABLE else 'negative'
            row['rights'].update(label_scope_warning='geometry_only_no_text' if rid in app.READABLE else 'neutral_negative',
                                 warning_codes=['contextual_privacy', 'readable_details' if rid in app.READABLE else 'public_bystanders'])
            with self.assertRaises(ValueError):
                app.validate_record(row)
            row['review']['frame'].update(binding_review_sha256=app.FOLLOWUP_REVIEW, orientation=1)
            row['reference'].update(width=12, height=8)
            app.validate_record(row)
            row['rights']['handling'] = 'targeted_review_before_public_raw_fetch'
            with self.assertRaises(ValueError):
                app.validate_record(row)

    def test_catalog_exact_counts_immutable_rights_and_roster(self):
        rows = []
        for n in range(72):
            row = deepcopy(self.row)
            row.update(id=f'commons-{n+1}', review=None, status=app.PENDING)
            for key in ('file_page', 'page_title'):
                row['source'][key] = row['source'][key].replace('.jpg', f'{n}.jpg')
            rows.append(row)
        body = app.scope_bytes(rows)
        self.manifest.write_bytes(body)
        with patch.object(app, 'CATALOG_SHA256', d(body)), patch.object(app, 'SCOPE_SHA256', d(body)), \
                patch.object(app, 'Client') as client:
            self.assertEqual(self.cli('--check-manifest')[0], 0)
            self.assertEqual(self.cli('--list')[0], 0)
            self.assertEqual(self.cli('--preview', '--id', 'commons-1')[0], 1)
            self.manifest.write_bytes(body + b'\n')
            self.assertEqual(self.cli('--check-manifest')[0], 1)
            # A new catalog checksum alone cannot authorize a different roster or warning.
            for bad in (body.replace(b'opt_in_with_scope_warning', b'targeted_review_before_public_raw_fetch'),
                        body.replace(b'Focal map', b'Approved', 1),
                        body.replace(b'commons-1"', b'commons-91"', 1),
                        body.replace(b'region_only', b'full', 1),
                        body.split(b'\n', 1)[1]):
                self.manifest.write_bytes(bad)
                with patch.object(app, 'CATALOG_SHA256', d(bad)):
                    self.assertEqual(self.cli('--check-manifest')[0], 1)
            client.assert_not_called()


if __name__ == '__main__':
    unittest.main()
