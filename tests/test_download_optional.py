from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from email.message import Message
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from PIL import Image, PngImagePlugin

from debrailler_dataset import download_optional as opt


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sample_photo(mime='image/jpeg'):
    png = mime == 'image/png'
    filename = 'Synthetic_opt_in.png' if png else 'Synthetic_opt_in.jpg'
    stem = hashlib.md5(filename.encode(), usedforsecurity=False).hexdigest()[:2]
    url = f'https://upload.wikimedia.org/wikipedia/commons/{stem[0]}/{stem}/{quote(filename)}'
    source = f'https://commons.wikimedia.org/wiki/File:{quote(filename)}'
    image = Image.new('RGBA' if png else 'RGB', (12, 8), (31, 74, 129, 128) if png else (31, 74, 129))
    exif = Image.Exif()
    exif[274] = 6
    exif[272] = 'Synthetic private camera marker'
    exif[34853] = {1: 'N', 2: (1.0, 2.0, 3.0), 3: 'E', 4: (1.0, 2.0, 3.0)}
    with BytesIO() as raw:
        if png:
            text = PngImagePlugin.PngInfo()
            text.add_text('Comment', 'Synthetic private camera marker')
            image.save(raw, 'PNG', pnginfo=text, exif=exif)
        else:
            image.save(raw, 'JPEG', exif=exif)
        contents = raw.getvalue()
    row = {'id': 'commons-300000001', 'review': opt.REVIEW, 'url': url, 'sha1': hashlib.sha1(contents).hexdigest(),
           'sha256': digest(contents), 'bytes': len(contents), 'width': 8, 'height': 12, 'orientation': 6,
           'manual_rotation_ccw': 0, 'lastrevid': 400000002, 'credit': {'title': filename, 'display': 'Synthetic Photographer',
               'source': source, 'original_source': 'https://example.test/credits', 'license': 'CC BY-SA 4.0',
               'license_url': 'https://creativecommons.org/licenses/by-sa/4.0/'}}
    photo = opt.OptionalSource(row['id'], url, row['sha1'], row['sha256'], len(contents), 6, 0, (8, 12), 400000002, mime, row['credit'])
    return row, photo, contents


def api_body(photo):
    return {'batchcomplete': True, 'query': {'pages': [{
        'pageid': int(photo.id.removeprefix('commons-')), 'ns': 6,
        'title': 'File:' + opt.commons_file(photo.credit['source']), 'canonicalurl': photo.credit['source'],
        'lastrevid': photo.lastrevid,
        'imageinfo': [{'url': photo.url + '?' + opt.TRACKING, 'descriptionurl': photo.credit['source'],
                      'timestamp': '2013-09-16T13:21:46Z', 'sha1': photo.sha1, 'size': photo.bytes, 'mime': photo.mime,
                      'extmetadata': {'LicenseShortName': {'value': photo.credit['license']},
                                       'LicenseUrl': {'value': photo.credit['license_url'].replace('https:', 'http:')},
                                       'Restrictions': {'value': ''}}}]
    }]}}


def image_history(payload):
    payload.pop('batchcomplete')
    payload['continue'] = {'iistart': '2013-09-16T13:19:44Z', 'continue': '||info'}
    return payload


def notices_body(photo):
    return {'parse': {
        'pageid': int(photo.id.removeprefix('commons-')),
        'title': 'File:' + opt.commons_file(photo.credit['source']), 'revid': photo.lastrevid,
        'categories': [{'category': 'Example', 'sortkey': ''}],
        'templates': [{'ns': 10, 'title': 'Template:Information', 'exists': True}], 'parsewarnings': [],
    }}


class Response(BytesIO):
    def __init__(self, value, *, status=200, headers=None, returned_url=None):
        super().__init__(value)
        self.status = status
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = str(v)
        self.returned_url = returned_url

    def geturl(self):
        return self.returned_url


class Opener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        response = next(self.responses)
        if response.returned_url is None:
            response.returned_url = request.full_url
        return response


class Clock:
    def __init__(self):
        self.value = 0
        self.sleeps = []

    def __call__(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


class TestOptional(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out, self.tmp, self.manifest = (self.root / key for key in ('local outputs', 'temp', 'sources.jsonl'))
        self.tmp.mkdir()
        self.row, self.photo, self.raw = sample_photo()

    def allowlist(self, *rows):
        raw = ''.join(json.dumps(row) + '\n' for row in rows).encode()
        self.manifest.write_bytes(raw)
        return patch.object(opt, 'REVIEWED_ALLOWLIST_SHA256', digest(raw))

    def api(self, payload=None, **extra):
        return Response(json.dumps(api_body(self.photo) if payload is None else payload).encode(),
                        headers={'Content-Type': 'application/json'}, **extra)

    def notices(self, payload=None):
        return self.api(notices_body(self.photo) if payload is None else payload)

    def client(self, *responses):
        opener, clock = Opener(*responses), Clock()
        return opener, clock, opt.OptionalClient(opener, clock=clock, sleep=clock.sleep)

    def retrieve(self, client, photos=None, *, manifest=None):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = opt.fetch_selected(photos or [self.photo], self.out, temp_parent=self.tmp, client=client, manifest=manifest)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_explicit_intent_and_offline_manifest_check(self):
        with self.allowlist(self.row), patch.object(opt, 'OptionalClient') as client, redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
            self.assertEqual(opt.main(['--manifest', str(self.manifest), '--check-manifest']), 0)
            self.assertIn('no network used', out.getvalue())
            for opts in ([], ['--id', self.photo.id, '--output', str(self.out)], ['--acknowledge', '--output', str(self.out)],
                         ['--check-man'], ['--id', self.photo.id, '--out', str(self.out), '--acknowledge'],
                         ['--id', self.photo.id, '--output', str(self.out), '--ack']):
                with self.assertRaises(SystemExit) as exc:
                    opt.main(['--manifest', str(self.manifest), *opts])
                self.assertEqual(exc.exception.code, 2)
            with self.assertRaises(SystemExit) as exc:
                opt.main(['--mani', str(self.manifest), '--check-manifest'])
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(opt.main(['--manifest', str(self.manifest), '--id', 'commons-300000002', '--output', str(self.out), '--acknowledge']), 1)
            client.assert_not_called()
            self.assertFalse(self.out.exists())

    def test_tampered_manifest_is_rejected_before_parsing_rows(self):
        with self.allowlist(self.row):
            self.assertEqual(opt.load_allowlist(self.manifest), {self.photo.id: self.photo})
            self.manifest.write_bytes(b'changed\n')
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                opt.load_allowlist(self.manifest)

    def test_rejects_mismatched_metadata_unverified_rows_and_reconstructive_fields(self):
        for candidate in (dict(self.row, review='hold'), dict(self.row, transcript='unapproved'), dict(self.row, sha256='0'*63),
                          dict(self.row, bytes=True), dict(self.row, credit=dict(self.photo.credit, license='CC BY-NC 4.0')),
                          dict(self.row, credit=dict(self.photo.credit, source='https://commons.wikimedia.org/wiki/File:Wrong.jpg')),
                          dict(self.row, credit=dict(self.photo.credit, license_url='https://evil.example/')), dict(self.row, width=16384),
                          dict(self.row, url=self.photo.url+'?utm_source=arbitrary')):
            with self.subTest(record=candidate), self.allowlist(candidate), self.assertRaises(ValueError):
                opt.load_allowlist(self.manifest)
        with self.allowlist(self.row, self.row), self.assertRaisesRegex(ValueError, 'duplicate'):
            opt.load_allowlist(self.manifest)

    def test_valid_jpeg_requires_live_file_check_then_sanitizes_and_credits(self):
        opener, clock, client = self.client(self.api(), self.notices(), Response(self.raw, headers={'Content-Length':len(self.raw)}))
        code, stdout, stderr = self.retrieve(client)
        self.assertEqual((code, stderr), (0, ''))
        self.assertIn('saved for local review only', stdout)
        api, notices, original = [req for req, timeout in opener.requests]
        self.assertEqual(urlsplit(api.full_url).netloc, 'commons.wikimedia.org')
        self.assertEqual(urlsplit(api.full_url).path, '/w/api.php')
        query = parse_qs(urlsplit(api.full_url).query)
        self.assertEqual(query['action'], ['query'])
        self.assertEqual(query['iilimit'], ['1'])
        self.assertIn('timestamp', query['iiprop'][0].split('|'))
        self.assertEqual(parse_qs(urlsplit(notices.full_url).query), {
            'action': ['parse'], 'format': ['json'], 'formatversion': ['2'], 'pageid': ['300000001'],
            'prop': ['revid|categories|templates|parsewarnings'], 'maxlag': ['5']})
        self.assertEqual(original.full_url, self.photo.url)
        self.assertEqual([req.get_header('User-agent') for req in (api, notices, original)], [opt.base.USER_AGENT] * 3)
        self.assertEqual(clock.sleeps, [opt.base.MIN_START_INTERVAL] * 2)
        record = self.out / self.photo.id
        photo = record / f'{self.photo.id}.webp'
        receipt = record / f'{self.photo.id}.credit.json'
        self.assertEqual(list(self.out.iterdir()), [record])
        self.assertEqual(record.stat().st_mode & 0o777, 0o700)
        self.assertEqual(sorted(p.name for p in record.iterdir()), sorted((photo.name, receipt.name)))
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertFalse(b'Synthetic private camera marker' in photo.read_bytes())
        with Image.open(photo) as im:
            self.assertEqual((im.size, im.mode, dict(im.getexif())), ((8, 12), 'RGB', {}))
        notice = json.loads(receipt.read_text())
        self.assertEqual(notice['credit'], self.photo.credit)
        self.assertEqual(notice['local_webp_sha256'], digest(photo.read_bytes()))
        self.assertEqual(notice['commons_page_revision_checked'], 400000002)
        self.assertNotIn('transcript', notice)
        self.assertNotIn('cells', notice)
        self.assertEqual(notice['scope'], opt.LIMITATION)

    def test_accepts_pinned_png_without_broadening_default(self):
        row, photo, raw = sample_photo('image/png')
        with self.allowlist(row):
            self.assertEqual(opt.load_allowlist(self.manifest), {photo.id: photo})
        with self.assertRaises(ValueError):
            opt.base.original_url(photo.url)
        opener, _, client = self.client(self.api(api_body(photo)), self.notices(notices_body(photo)), Response(raw))
        result, _, err = self.retrieve(client, [photo])
        self.assertEqual((result, err), (0, ''))
        self.assertEqual(len(opener.requests), 3)
        with Image.open(self.out / photo.id / f'{photo.id}.webp') as im:
            self.assertEqual(im.size, (8, 12))
            self.assertFalse(im.info.get('Comment'))
            self.assertFalse(im.getexif())

    def test_changed_deleted_or_unverifiable_live_page_prevents_original_request(self):
        def page(payload): return payload['query']['pages'][0]
        mutations = [
            lambda p: page(p).update(missing=True), lambda p: page(p).update(redirect=True),
            lambda p: page(p).update(pageid=300000002), lambda p: page(p).update(ns=0),
            lambda p: page(p).update(title='File:Something Else.jpg'), lambda p: page(p).update(lastrevid=400000003),
            lambda p: p.update(warnings={'query': 'unexpected warning'}), lambda p: p.update({'continue': {'clcontinue': 'abc'}}),
            lambda p: page(p)['imageinfo'][0]['extmetadata'].update(Restrictions={'value':'additional restrictions'}),
            lambda p: page(p)['imageinfo'][0].update(sha1='0'*40),
            lambda p: page(p)['imageinfo'][0].pop('timestamp'),
            lambda p: page(p)['imageinfo'][0].update(url=self.photo.url+'?unknown=1'),
            lambda p: page(p)['imageinfo'][0].update(size=self.photo.bytes+1),
            lambda p: page(p)['imageinfo'][0]['extmetadata'].update(LicenseUrl={'value':'https://creativecommons.org/licenses/by/4.0/'}),
        ]
        for n, mutate in enumerate(mutations):
            with self.subTest(case=n):
                self.out = self.root / str(n)
                payload = api_body(self.photo)
                mutate(payload)
                opener, _, client = self.client(self.api(payload))
                self.assertEqual(self.retrieve(client)[0], 1)
                self.assertEqual(len(opener.requests), 1)
                self.assertEqual(list(self.out.iterdir()), [])

    def test_official_localized_license_keeps_exact_kind_version_and_jurisdiction(self):
        cases = (
            ('CC0', 'https://creativecommons.org/publicdomain/zero/1.0/', 'http://creativecommons.org/publicdomain/zero/1.0/deed.en'),
            ('CC BY-SA 3.0 de', 'https://creativecommons.org/licenses/by-sa/3.0/de/',
             'https://creativecommons.org/licenses/by-sa/3.0/de/deed.en'),
        )
        for label, frozen_url, observed_url in cases:
            with self.subTest(label=label):
                photo = replace(self.photo, credit=dict(self.photo.credit, license=label, license_url=frozen_url))
                payload = api_body(photo)
                if label.endswith(' de'):
                    image_history(payload)
                current_metadata = payload['query']['pages'][0]['imageinfo'][0]['extmetadata']
                current_metadata['LicenseUrl']['value'] = observed_url
                self.assertEqual(opt.current_version(payload, photo), photo.lastrevid)

        label = 'CC BY-SA 3.0 de'
        canonical = 'https://creativecommons.org/licenses/by-sa/3.0/de/'
        with self.subTest(locale_variant='underscore_with_region'):
            self.assertEqual(opt.cc_license(label, canonical + 'deed.pt_BR'), '/licenses/by-sa/3.0/de')
        invalid = (
            'https://creativecommons.org/licenses/by-sa/3.0/deed.en',
            'https://creativecommons.org/licenses/by-sa/4.0/de/deed.en',
            'https://creativecommons.org/licenses/by/3.0/de/deed.en',
            'https://creativecommons.org/licenses/by-sa/3.0/fr/deed.en',
            'https://creativecommons.org.evil.example/licenses/by-sa/3.0/de/deed.en',
            'https://creativecommons.org@evil.example/licenses/by-sa/3.0/de/deed.en',
            'https://creativecommons.org:443/licenses/by-sa/3.0/de/deed.en',
            *(canonical + suffix for suffix in ('deed.en?alias=by', 'deed.en?', 'deed.en#de', 'deed.en#',
                                               '%64eed.en', 'deed.en%23bad', '../de/deed.en', '/deed.en',
                                               'deed.en/../foo', 'deed.en/path', 'deed.en/','deed.en.html',
                                               'deed', 'deed.', 'deed.1', 'deed.xxxxxxxxx', 'legalcode.en')),
        )
        for url in invalid:
            with self.subTest(link=url), self.assertRaises(ValueError):
                opt.cc_license(label, url)

    def test_older_upload_cursor_is_not_followed_and_does_not_skip_notices(self):
        payload = image_history(api_body(self.photo))
        opener, _, client = self.client(self.api(payload), self.notices(), Response(self.raw))
        code, _, error = self.retrieve(client)
        self.assertEqual((code, error), (0, ''))
        self.assertEqual(len(opener.requests), 3)
        requests = [req.full_url for req, _ in opener.requests]
        self.assertTrue(all('iistart=' not in url and 'continue=' not in url for url in requests))
        self.assertEqual(requests[-1], self.photo.url)

    def test_only_exact_older_imageinfo_continuation_can_pass(self):
        def page(payload): return payload['query']['pages'][0]
        def image(payload): return page(payload)['imageinfo'][0]
        mutations = (
            lambda p: p.update({'batchcomplete': True}),
            lambda p: p.update({'continue': []}),
            lambda p: p['continue'].pop('continue'),
            lambda p: p['continue'].update(continue_key='||info'),
            lambda p: p['continue'].update({'continue': '||'}),
            lambda p: p['continue'].update(clcontinue='other module'),
            lambda p: p.update({'query-continue': {'imageinfo': {'iistart': 'legacy'}}}),
            lambda p: p['continue'].update(iistart='2013-09-31T13:19:44Z'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:19:44+00:00'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:21:46Z'),
            lambda p: p['continue'].update(iistart='2013-09-16T13:21:47Z'),
            lambda p: p['continue'].update(iistart=1234),
            lambda p: p.pop('query'),
            lambda p: page(p).pop('imageinfo'),
            lambda p: image(p).pop('timestamp'),
            lambda p: image(p).update(timestamp='not UTC'),
            lambda p: page(p)['imageinfo'].append(dict(image(p))),
            lambda p: page(p).update(lastrevid=400000003),
            lambda p: image(p).update(sha1='0'*40),
            lambda p: image(p).update(url=self.photo.url+'?unknown=true'),
        )
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                self.out = self.root / str(i)
                payload = image_history(api_body(self.photo))
                mutate(payload)
                opener, _, client = self.client(self.api(payload))
                code, _, error = self.retrieve(client)
                self.assertEqual((code, len(opener.requests), list(self.out.iterdir())), (1, 1, []), error)

    def test_strict_notice_arrays_and_fresh_dispute_markers_block_original_request(self):
        mutations = [
            lambda p: p['parse'].pop('categories'), lambda p: p['parse'].pop('templates'),
            lambda p: p['parse'].update(categories=None), lambda p: p['parse'].update(templates={}),
            lambda p: p['parse'].update(categories=[{}]), lambda p: p['parse'].update(templates=[{'title': True}]),
            lambda p: p['parse'].update(pageid=300000002), lambda p: p['parse'].update(revid=400000003),
            lambda p: p['parse'].update(title='File:Something Else.jpg'),
            lambda p: p['parse'].update(parsewarnings=['warning']),
            lambda p: p['parse'].pop('parsewarnings'),
            lambda p: p.update(warnings={'parse': 'warning'}),
            lambda p: p.update({'continue': {'token': 'abc'}}),
            lambda p: p.update({'continue': {'iistart': '2013-09-16T13:19:44Z', 'continue': '||info'}}),
        ]
        for title in ('Template:No permission since', 'Template:Disputed copyright status',
                      'Template:Copyright claims disputed', 'Template:Delete2', 'Template:SpeedyDelete',
                      'Template:Deletion nomination', 'Template:Copyvionote'):
            mutations.append(lambda p, title=title: p['parse']['templates'].append({'title': title}))
        for label in ('Files with no machine-readable license', 'Personality rights warning',
                      'Copyright status disputed', 'Files nominated for deletion'):
            mutations.append(lambda p, label=label: p['parse']['categories'].append({'category': label}))
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                self.out = self.root / str(i)
                payload = notices_body(self.photo)
                mutate(payload)
                opener, _, client = self.client(self.api(), self.notices(payload))
                code, _, error = self.retrieve(client)
                self.assertEqual((code, len(opener.requests), list(self.out.iterdir())), (1, 2, []), error)

    def test_explicitly_empty_notice_lists_are_valid(self):
        payload = notices_body(self.photo)
        payload['parse'].update(categories=[], templates=[])
        opener, _, client = self.client(self.api(), self.notices(payload), Response(self.raw))
        self.assertEqual(self.retrieve(client)[0], 0)
        self.assertEqual(len(opener.requests), 3)

    def test_revised_or_redirected_original_and_oversized_api_never_install(self):
        attempts = [
            (self.api(), self.notices(), Response(self.raw[:-1]+bytes([self.raw[-1]^1]))),
            (self.api(), self.notices(), Response(self.raw+b'overbound')),
            (self.api(), self.notices(), Response(b'', status=302)),
            (self.api(), self.notices(), Response(b'', status=410)),
            (Response(b'{'+b' '*opt.MAX_API, headers={'Content-Type':'application/json'}),),
            (Response(b'{}', headers={'Content-Type':'text/html'}),),
            (Response(b'{}', headers={'Content-Type':'application/json'}, returned_url='https://mirrored.example/api'),),
        ]
        for idx, fixtures in enumerate(attempts):
            with self.subTest(idx=idx):
                self.out = self.root / str(idx)
                opener, _, client = self.client(*fixtures)
                self.assertEqual(self.retrieve(client)[0], 1)
                self.assertEqual(len(opener.requests), len(fixtures))
                self.assertEqual(list(self.out.iterdir()), [])

    def test_bounded_backoff_covers_both_apis_and_file(self):
        busy = self.api({'error': {'code':'maxlag'}})
        opener, clock, client = self.client(busy, self.api(), self.notices(), Response(b'', status=429, headers={'Retry-After': 3}), Response(self.raw))
        self.assertEqual(self.retrieve(client)[0], 0)
        self.assertEqual(len(opener.requests), 5)
        self.assertEqual(clock.sleeps, [2, opt.base.MIN_START_INTERVAL, opt.base.MIN_START_INTERVAL, 3])
        self.out = self.root / 'busy'
        opener, clock, client = self.client(Response(b'', status=429, headers={'Retry-After': '1800'}))
        case = self.retrieve(client)
        self.assertEqual(case[0], 1)
        self.assertIn('stopped the batch', case[2])
        self.assertEqual(len(opener.requests), 1)
        self.assertFalse(clock.sleeps)

    def test_protects_existing_directory_symlinks_and_git_worktrees(self):
        opener, _, client = self.client()
        outside = self.root / 'outside'
        outside.mkdir()
        external = outside / 'unchanged'
        external.write_bytes(b'do not change')
        self.out.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'output already exists'):
            self.retrieve(client)
        self.out = outside
        with self.assertRaisesRegex(ValueError, 'output already exists'):
            self.retrieve(client)
        git = self.root / 'git tree'
        git.mkdir()
        (git / '.git').mkdir()
        self.out = git / 'some output'
        with self.assertRaisesRegex(ValueError, 'outside any Git checkout'):
            self.retrieve(client)
        self.out = self.root / 'parent symlink' / 'some output'
        self.out.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.retrieve(client)
        self.assertEqual(external.read_bytes(), b'do not change')
        self.assertEqual(list(outside.iterdir()), [external])
        self.assertFalse(opener.requests)

    def test_never_selects_one_frame_of_a_multi_frame_container(self):
        with BytesIO() as raw:
            first = Image.new('RGB', (12, 8), '#eeaa11')
            first.save(raw, 'MPO', save_all=True, append_images=[Image.new('RGB', first.size, '#00ff88')])
            data = raw.getvalue()
        photo = replace(self.photo, sha1=hashlib.sha1(data).hexdigest(), sha256=digest(data), bytes=len(data))
        opener, _, client = self.client(self.api(api_body(photo)), self.notices(notices_body(photo)), Response(data))
        result, _, err = self.retrieve(client, [photo])
        self.assertEqual(result, 1)
        self.assertIn('multi-frame containers', err)
        self.assertEqual(len(opener.requests), 3)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_derivative_dimensions_and_batch_output_limit_fail_without_partial_files(self):
        for idx, (photo, ceiling) in enumerate(((self.photo, 1), (replace(self.photo, size=(1, 1)), opt.MAX_BATCH_DERIVATIVE))):
            self.out = self.root / str(idx)
            _, _, client = self.client(self.api(), self.notices(), Response(self.raw))
            with patch.object(opt, 'MAX_BATCH_DERIVATIVE', ceiling):
                self.assertEqual(self.retrieve(client, [photo])[0], 1)
            self.assertEqual(list(self.out.iterdir()), [])
            self.assertEqual(list(self.tmp.iterdir()), [])

    def test_protects_extracted_default_bundle_and_optional_manifest_tree(self):
        bundle = self.root / 'default extracted'
        bundle.mkdir()
        for name in opt.base.BROWSER_FILES:
            (bundle / name).write_bytes(b'synthetic bundle marker')
        labels_only = self.root / 'default manifest only'
        labels_only.mkdir()
        for name in ('sources.jsonl', 'metadata.jsonl'):
            (labels_only / name).write_bytes(b'synthetic bundle marker')
        source = self.root / 'review input'
        source.mkdir()
        renamed = source / 'renamed manifest.jsonl'
        renamed.write_bytes(b'synthetic optional manifest marker')
        (bundle / 'existing').mkdir()
        alias = self.root / 'link to extracted'
        alias.symlink_to(bundle, target_is_directory=True)
        opener, _, client = self.client()
        for out, manifest in ((bundle / 'new', None), (bundle / 'existing' / 'new', None),
                              (bundle / 'missing parent' / 'deep' / 'new', None),
                              (labels_only / 'missing parent' / 'deep' / 'new', None),
                              (alias / 'missing parent' / 'new', None),
                              (source / 'new', renamed), (source / 'missing' / 'new', renamed)):
            with self.subTest(path=out):
                self.out = out
                with self.assertRaisesRegex(ValueError, 'outside the default labels/browser bundle and optional source directory'):
                    self.retrieve(client, manifest=manifest)
                self.assertFalse(out.exists())
        named = source / opt.OPTIONAL_MANIFEST_NAME
        renamed.rename(named)
        self.out = source / 'new'
        with self.assertRaisesRegex(ValueError, 'optional source directory'):
            self.retrieve(client)
        self.assertFalse(opener.requests)
        self.assertFalse((bundle / 'missing parent').exists())
        self.assertFalse((source / 'missing').exists())

    def test_error_staging_second_file_leaves_neither_visible_member(self):
        _, _, client = self.client(self.api(), self.notices(), Response(self.raw))
        install = opt.base.install

        def fail_credit(path, fd, name, pin):
            if name.endswith('.credit.json'):
                [staged] = self.out.iterdir()
                self.assertTrue(staged.is_dir() and staged.name.startswith('.pending-'))
                self.assertFalse((self.out / self.photo.id).exists())
                raise OSError('synthetic credit write failed')
            return install(path, fd, name, pin)

        with patch.object(opt.base, 'install', side_effect=fail_credit):
            code, _, failure = self.retrieve(client)
        self.assertEqual(code, 1)
        self.assertIn('synthetic credit write failed', failure)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_atomic_commit_refuses_even_an_empty_concurrent_destination(self):
        publish = opt.exclusive_directory_rename()
        for populated in (False, True):
            with self.subTest(populated=populated):
                self.out = self.root / f'concurrent-{populated}'
                identities = []
                _, _, client = self.client(self.api(), self.notices(), Response(self.raw))

                def race(fd, staged, rid):
                    ready = self.out / staged
                    self.assertEqual(len(list(ready.iterdir())), 2)
                    os.mkdir(rid, mode=0o700, dir_fd=fd)
                    competing = self.out / rid
                    if populated:
                        (competing / 'untouched').write_bytes(b'other writer')
                    identities.append(competing.stat().st_ino)
                    publish(fd, staged, rid)

                with patch.object(opt, 'exclusive_directory_rename', return_value=race):
                    self.assertEqual(self.retrieve(client)[0], 1)
                competing = self.out / self.photo.id
                self.assertEqual(list(self.out.iterdir()), [competing])
                self.assertEqual(competing.stat().st_ino, identities[0])
                self.assertEqual([f.name for f in competing.iterdir()], ['untouched'] if populated else [])

    def test_frozen_public_domain_requires_current_explicit_affirmation(self):
        public = replace(self.photo, credit=dict(self.photo.credit, license='Public domain', license_url=self.photo.credit['source']))
        payload = api_body(public)
        ext = payload['query']['pages'][0]['imageinfo'][0]['extmetadata']
        ext['LicenseUrl'] = {'value': ''}
        with self.assertRaisesRegex(opt.base.SourceFailure, 'public-domain status'):
            opt.current_version(payload, public)
        ext['Copyrighted'] = {'value': 'False'}
        self.assertEqual(opt.current_version(payload, public), 400000002)


if __name__ == '__main__':
    unittest.main()
