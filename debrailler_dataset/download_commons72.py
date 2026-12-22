"""Opt-in Commons 72 local review. Offline checks and previews never contact Wikimedia."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from unicodedata import category
from urllib.error import HTTPError, URLError

from . import commons, download as base
from . import commons72_image as frames

# Independent trust anchors. Refresh only after a new review. A manifest, hash
# sidecar, or data supplied by the caller cannot authorize any additional ID.
CATALOG_SHA256 = 'a3aa03987fd46a7666c28073edde8b0968d1bda61a9d4c1764c0b511fff6513b'
SCOPE_SHA256 = '6b0ff677026324ae98a0b61546c469f603f051e665e8d9ade40dd6159c916aab'
VISIBLE_IDS_SHA256 = '249226a1bfb30eaf57babe1f89b2b90abbca392ebac2310f6bf300ec3101e111'
HOLD = 'privacy_hold'
PENDING = 'matched_pending_review'
ALLOWED = 'available_with_warning'
LOCAL = ('For local review only. Downloading grants no permission to redistribute, train on, '
         'or otherwise reuse the photo, depicted work, wording, marks or likenesses.')
MPO = ('The complete original enters private temporary storage, including every embedded frame '
       'in an MPO and any source metadata. Only the reviewed frame is saved as a sanitized image.')
SPACE = 3.0
# Explicitly reviewed File ID -> SHA-256 for the standalone stale-index recipe.
STALE_ORIGINALS = {
    'commons-37200591': 'd421215757376b0aac54600c25859ef3fcf8eb6a75493261308aa4be9de9d0e5',
    'commons-45612282': '843e22ff12adcdc0ef2caca8c6838cbc33ebb0e7659f98d812da9e0c2cbb8455',
    'commons-168677254': '8dba6234da7c0bc7bc64afc74e79d085d01ceb1fe4413ec8dddb0df85b19db87',
    'commons-168677357': 'd1d24186e5690af7d41186a3b692925dbab31150bb4cb389dfd4e3124248e8c2',
}
FOLLOWUP_REVIEW = '1c71fcead413e54da3a84f891a66041d5c52102d34c00273567ef8706d9affaf'
READABLE = {'commons-9068420', 'commons-127028801'}
STATIONS = {'commons-143894240', 'commons-160111547', 'commons-165331703'}
CONTEXT = READABLE | STATIONS | {'commons-69406388'}
FRAME_AUDIT = '12e96e9fa58d54b8d08c5b01bdb4aa39654b6917f1cdb4bb2f316ea96afc1ee9'
NATIVE_REVIEW = '0d24325486824a172f73f03805f167b2041d4ac260b0e6fad96034819a75f113'
MAX_MANIFEST = 512 << 10
MAX_API = 512 << 10
MAX_BATCH = 16
MAX_BATCH_SOURCE = 256 << 20
MAX_BATCH_DERIVATIVE = 512 << 20


def require(ok, message='invalid or incomplete catalog record'):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def text(value):
    commons.clean_text(value, 'review text')
    require(not any(category(c).startswith('C') for c in value))
    require(not re.search(r'@|(?:https?|file|data|javascript):|www\.', value, re.I))
    return value


def validate_record(row):
    require(set(row) == {'id', 'status', 'source', 'reference', 'label_scope', 'rights', 'review'})
    rid, source, rights, ref = (row[k] for k in ('id', 'source', 'rights', 'reference'))
    require(base.PUBLIC_ID.fullmatch(rid) and row['label_scope'] in ('full', 'region_only', 'negative', 'link_only'))
    require(set(source) == {'page_title', 'file_page', 'uploaded_at', 'sha1', 'mime', 'width', 'height', 'bytes'})
    require(source['page_title'].startswith('File:') and source['file_page'].isascii())
    name = commons.commons_file(source['file_page'])
    require(commons.title_key(source['page_title'][5:]) == name and not set(name) & set('/\\%#?@'))
    require(not re.search(r'%(?![a-fA-F0-9]{2})|[?#]', source['file_page']))
    require(source['mime'] in ('image/jpeg', 'image/png'))
    commons.upload_time(source['uploaded_at'])
    base.pinned(source['sha1'], 40)
    base.integer(source['bytes'], minimum=1, maximum=base.MAX_SOURCE)
    require(set(ref) == {'width', 'height', 'manual_rotation_ccw', 'sha256'})
    base.pinned(ref['sha256'], 64)
    require(type(ref['manual_rotation_ccw']) is int and ref['manual_rotation_ccw'] in (0, 90, 180, 270))
    for raster in (source, ref):
        for k in ('width', 'height'):
            base.integer(raster[k], minimum=1, maximum=16383)
        require(raster['width'] * raster['height'] <= commons.MAX_PIXELS)
    require(set(rights) == {'handling', 'photo_license', 'photo_license_url', 'public_warning', 'warning_codes',
                            'label_scope_warning', 'credit_provenance', 'credit_required', 'fop_or_permission_notice'})
    require(rights['handling'] == 'opt_in_with_scope_warning', 'privacy hold')
    codes = rights['warning_codes']
    require(type(codes) is list and codes and len(set(codes)) == len(codes) and
            set(codes) <= {'depicted_work', 'copyrighted_text', 'trademark', 'credit_check',
                           'license_alt', 'copyrighted_component', 'label_mismatch', 'contextual_privacy',
                           'readable_details', 'public_bystanders'}, 'unapproved warning')
    require(('contextual_privacy' in codes) == (rid in CONTEXT)
            and ('readable_details' in codes) == (rid in READABLE)
            and ('public_bystanders' in codes) == (rid in STATIONS), 'missing or misplaced privacy warning')
    if rid in READABLE:
        require(row['label_scope'] == 'region_only' and rights['label_scope_warning'] == 'geometry_only_no_text')
    if rid in STATIONS or rid == 'commons-69406388':
        require(row['label_scope'] == 'negative')
    if rid == 'commons-172988815':
        require(row['label_scope'] == 'region_only' and 'label_mismatch' in codes
                and rights['label_scope_warning'] == 'corrected_geometry_only')
    for key in ('public_warning', 'label_scope_warning', 'credit_provenance'):
        text(rights[key])
    for key in ('credit_required', 'fop_or_permission_notice'):
        require(type(rights[key]) is bool)
    if rights['photo_license'] == 'Public domain':
        require(rights['photo_license_url'] is None)
    else:
        commons.cc_license(rights['photo_license'], rights['photo_license_url'])
    if row['status'] == PENDING:
        proof = row['review']
        if proof is not None:
            require(set(proof) == {'original_sha256', 'url', 'lastrevid', 'frame', 'pending'})
            base.pinned(proof['original_sha256'], 64)
            base.integer(proof['lastrevid'], minimum=1, maximum=2**63 - 1)
            require(commons.upload(proof['url']) == (name, source['mime']) and proof['pending'])
            for reason in proof['pending']:
                text(reason)
        return
    require(row['status'] == ALLOWED, 'record is on hold')
    review = row['review']
    require(type(review) is dict and set(review) == {
        'original_sha256', 'url', 'lastrevid', 'credit', 'notices', 'frame', 'credit_review_sha256'})
    base.pinned(review['original_sha256'], 64)
    base.pinned(review['credit_review_sha256'], 64)
    base.integer(review['lastrevid'], minimum=1, maximum=2**63 - 1)
    require(not set('?#') & set(review['url']) and commons.upload(review['url']) == (name, source['mime']))
    credit = commons.photo_credit(review['credit'], name)
    if rid == 'commons-175359330':
        # The exact displayed Commons User title is a repeated public account name.
        require(digest(credit['display'].encode()) == '8c54cace32e1681ec588205d790bb44c11b8312c81255dda3155ead4a65a8e1a')
    else:
        text(credit['display'])
    require(credit['title'] == source['page_title'] and credit['source'] == source['file_page'])
    if rid == 'commons-53119307':
        require(rights['photo_license'] == 'Public domain' and 'license_alt' in codes
                and credit['license'] == 'CC0'
                and credit['license_url'] == 'https://creativecommons.org/publicdomain/zero/1.0/')
    else:
        require(credit['license'] == rights['photo_license'] and
                credit['license_url'] == (rights['photo_license_url'] or source['file_page']))
    if credit['original_source'] is not None:
        require(rid == 'commons-115923353' and credit['original_source'] == 'https://szarada.net/')
    notes = review['notices']
    require(type(notes) is list and len(notes) <= 24)
    if rights['fop_or_permission_notice'] or set(codes) & {'credit_check', 'license_alt'}:
        require(notes, 'required notice absent')
    for note in notes:
        text(note)
    frames.check_frame(review['frame'], ref, source['mime'])
    frame = review['frame']
    if rid in READABLE | STATIONS or rid in STALE_ORIGINALS:
        require(frame['binding_review_sha256'] == FOLLOWUP_REVIEW and frame['frame_index'] == 0
                and frame['frame_count'] == 1 and 'rgb_sha256' in frame and frame['orientation'] == 1)
        require(frame['container'] == ('JPEG_STALE_MPF' if rid in STALE_ORIGINALS else 'JPEG'))
    if 'binding' in frame:
        require(frame['binding_review_sha256'] == (NATIVE_REVIEW if rid == 'commons-69406388' else FRAME_AUDIT))
        if frame['binding'] == 'exact_historical_mpo_primary':
            require(frame['reference_sha256'] == review['original_sha256'])
        else:
            require((frame['width'], frame['height']) == (source['width'], source['height']))
    if review['frame']['container'] == 'JPEG_STALE_MPF':
        require(STALE_ORIGINALS.get(rid) == review['original_sha256']
                and review['frame']['primary_end'] == source['bytes'], 'unreviewed stale MPF')


def scope_bytes(rows):
    # Reconstruct the frozen source + rights projection, omitting new review decisions.
    immutable = [r if r['status'] == HOLD else dict(r, status=PENDING, review=None) for r in rows]
    return b''.join((json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode()
                    for r in immutable)


def load_catalog(path):
    with base.regular_input(path) as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    require(len(raw) <= MAX_MANIFEST and digest(raw) == CATALOG_SHA256, 'catalog SHA-256 mismatch')
    rows = [json.loads(line, object_pairs_hook=base._unique_dict, parse_constant=base._forbid_constant)
            for line in raw.decode('utf-8').removesuffix('\n').split('\n')]
    require(len(rows) == 72 and all(type(r) is dict for r in rows))
    require(digest(scope_bytes(rows)) == SCOPE_SHA256, 'source, privacy or warning scope changed')
    visible, held, links, urls = {}, set(), set(), set()
    for r in rows:
        rid = r['id']
        if r['status'] == HOLD:
            require(set(r) == {'id', 'reason', 'status'} and r['reason'] in ('personal_details', 'bystander'))
            held.add(rid)
            continue
        validate_record(r)
        require(rid not in visible and r['source']['file_page'] not in links)
        visible[rid] = r
        links.add(r['source']['file_page'])
        if r['status'] == ALLOWED:
            require(r['review']['url'] not in urls)
            urls.add(r['review']['url'])
    require(not held and len(visible) == 72, 'catalog roster or privacy scope changed')
    require(digest(''.join(i + '\n' for i in sorted(visible)).encode()) == VISIBLE_IDS_SHA256)
    return rows, visible


def as_photo(row):
    require(row['status'] == ALLOWED, 'source is still held')
    validate_record(row)
    src, review = row['source'], row['review']
    return commons.Source(row['id'], review['url'], src['sha1'], review['original_sha256'],
                          src['bytes'], review['lastrevid'], src['mime'], review['credit'])


# Only these literal diagnostics can reach the console during a transfer.
# Never echo transport, decoder or filesystem exception text.
DIAGNOSTICS = {
    'page': 'File page check failed. Verify the revision, current upload and photo license.',
    'notices': 'Notice check failed. Review the current warnings and page identity.',
    'source': 'Original transfer failed. Verify the response, MIME, byte count and source digests.',
    'layout': 'Container check failed. Review the frame index, JPEG boundaries or PNG structure.',
    'render': 'Rendering failed. Check the decoder, orientation, pixel binding and clean WebP.',
    'receipt': 'Receipt check failed. Check the reviewed credit and output size limits.',
    'install': 'Installation failed. Check the destination, available space and exclusive rename support.',
    'local': 'Local preparation or cleanup failed. Check the private temporary storage.',
}


class StepFailure(Exception):
    def __init__(self, step):
        self.step = step


@contextmanager
def step(name):
    try:
        yield
    except (base.DeferDownloads, StepFailure):
        raise
    except frames.ContainerMismatch as exc:
        raise StepFailure('layout') from exc
    except Exception as exc:
        raise StepFailure(name) from exc


class CheckedTransport:
    """Restrict the existing non-redirecting opener to the exact three requests for this ID."""
    def __init__(self, opener, photo):
        self.opener = opener
        self.targets = {commons.api_request(photo, notices=n).full_url: 'application/json' for n in (False, True)}
        self.targets[photo.url] = photo.mime
        self.photo = photo

    def open(self, request, timeout):
        expected = self.targets.get(request.full_url)
        require(expected and request.get_method() == 'GET' and request.data is None, 'refused request target')
        response = self.opener.open(request, timeout=timeout)
        try:
            if response.status == 200:
                h = response.headers
                for key in ('Content-Type', 'Content-Length', 'Content-Encoding', 'Transfer-Encoding'):
                    require(len(h.get_all(key, [])) <= 1, 'ambiguous response headers')
                require('Content-Range' not in h and not ('Transfer-Encoding' in h and 'Content-Length' in h)
                        and h.get('Transfer-Encoding', 'chunked').lower() == 'chunked', 'ambiguous payload')
                require(h.get('Content-Type', '').split(';', 1)[0].strip().lower() == expected,
                        'response MIME mismatch')
                if expected != 'application/json':
                    require(h.get('Content-Length') == str(self.photo.bytes), 'missing or incorrect original length')
            return response
        except BaseException:
            response.close()
            raise


class Client(base.CommonsDownloader):
    def _api_once(self, req, deadline):
        try:
            response = self.opener.open(req, timeout=base.SOCKET_TIMEOUT)
        except HTTPError as exc:
            try:
                self._status(exc.code, exc.headers)
            finally:
                exc.close()
            raise base.SourceFailure('Commons API HTTP error') from exc
        except (OSError, URLError, HTTPException) as exc:
            raise base.Retryable('Commons API connection failed or timed out') from exc
        with response:
            self._status(response.status, response.headers)
            if (response.geturl() != req.full_url or
                    response.headers.get('Content-Encoding', 'identity').strip().lower() != 'identity' or
                    response.headers.get('Content-Type', '').partition(';')[0].strip().lower() != 'application/json'):
                raise base.SourceFailure('unexpected Commons API response URL or container')
            length = response.headers.get('Content-Length')
            if length is not None and (not re.fullmatch(r'[0-9]{1,10}', length) or int(length) > MAX_API):
                raise base.SourceFailure('Commons API response exceeds the permitted bytes')
            data = bytearray()
            while True:
                try:
                    if self.clock() >= deadline:
                        raise TimeoutError('Commons API attempt deadline')
                    block = response.read1(min(base.CHUNK, MAX_API - len(data) + 1))
                    if self.clock() >= deadline:
                        raise TimeoutError('Commons API attempt deadline')
                except (OSError, HTTPException) as exc:
                    raise base.Retryable('Commons API response interrupted or timed out') from exc
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_API:
                    raise base.SourceFailure('Commons API response exceeds the permitted bytes')
            if length is not None and len(data) != int(length):
                raise base.SourceFailure('truncated Commons API response')
            try:
                payload = json.loads(data.decode('utf-8'), object_pairs_hook=base._unique_dict, parse_constant=base._forbid_constant)
                if not isinstance(payload, dict):
                    raise ValueError('expected object')
            except (ValueError, RecursionError) as exc:
                raise base.SourceFailure('unexpected Commons API response; no fetch attempted') from exc
            return payload

    def _request(self, action):
        # Serial requests. Stop the batch at the first backoff response, even
        # on a single busy API reply. Never queue older uploads or try mirrors.
        wait = self.last_start + SPACE - self.clock()
        if wait > 0:
            self.sleep(wait)
        self.last_start = self.clock()
        try:
            return action(self.last_start + base.ATTEMPT_SECONDS)
        except base.Retryable as exc:
            raise base.DeferDownloads('busy, rate limited or interrupted, stop and retry later') from exc

    def fetch(self, row, raw):
        photo = as_photo(row)
        src = row['source']
        previous = self.opener
        self.opener = CheckedTransport(previous, photo)
        try:
            def check_live(deadline):
                page = self._api_once(commons.api_request(photo), deadline)
                revision = commons.current_version(page, photo)
                entry = page['query']['pages'][0]
                current = entry['imageinfo'][0]
                require(entry['title'] == src['page_title'] and current['timestamp'] == src['uploaded_at']
                        and current['url'] in (photo.url, photo.url + '?' + commons.TRACKING)
                        and all(type(current[k]) is int and current[k] == src[k] for k in ('width', 'height')),
                        'current upload changed')
                return revision

            with step('page'):
                revision = self._request(check_live)
            with step('notices'):
                notices = commons.api_request(photo, notices=True)
                self._request(lambda until: commons.check_notices(self._api_once(notices, until), photo, revision))
            with step('source'):
                self._request(lambda until: self._fetch_once(photo, raw, until))
            return revision
        finally:
            self.opener = previous


def receipt(row, revision, derived, orientation):
    review, src, ref = row['review'], row['source'], row['reference']
    frame = review['frame']
    require(revision == review['lastrevid'])
    changes = [f"Selected frame {frame['frame_index']} (zero-based) of {frame['frame_count']} from {frame['container']}.",
               f"Applied orientation {orientation} and {ref['manual_rotation_ccw']} degrees counterclockwise.",
               "Converted to RGB with sRGB conversion for embedded color profiles.",
               "Saved one lossless WebP without source comments, EXIF, GPS, XMP, IPTC, MPF, thumbnails or other metadata."]
    if frame['container'] == 'PNG':
        changes.append('Composited transparency against white.')
    return {
        'id': row['id'], 'local_review': LOCAL, 'transfer': MPO, 'rights': row['rights'],
        'file_page_revision': revision, 'source': src, 'credit': review['credit'], 'notices': review['notices'],
        'original_url': review['url'], 'original_sha256': review['original_sha256'],
        'credit_review_sha256': review['credit_review_sha256'], 'catalog_sha256': CATALOG_SHA256,
        'selected_frame': frame, 'observed_orientation': orientation, 'changes': changes, 'width': ref['width'], 'height': ref['height'],
        'photo': row['id'] + '.webp', 'local_webp_sha256': derived,
        'checked_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }


def save_one(row, temp, client, fd, publish, remaining):
    with tempfile.TemporaryDirectory(dir=temp) as record:
        raw, image, note = (Path(record) / name for name in ('original', 'photo.webp', 'credit.json'))
        try:
            revision = client.fetch(row, raw)
            with step('render'):
                derived, orientation = frames.render(row, raw, image)
        finally:
            raw.unlink(missing_ok=True)
        with step('receipt'):
            size = image.stat().st_size
            require(size <= remaining, 'derivative batch too large')
            body = (json.dumps(receipt(row, revision, derived, orientation), sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode()
            note.write_bytes(body)
            rid = row['id']
        with step('install'):
            commons.install_pair(fd, rid, ((image, rid + '.webp', derived), (note, rid + '.credit.json', digest(body))), publish)
        return size


def _download(chosen, manifest, output):
    # Revalidate the exact record set at the transfer boundary as well.
    _, visible = load_catalog(manifest)
    require(all(r['status'] == ALLOWED and visible.get(r['id']) == r for r in chosen),
            'selection no longer matches the catalog')
    scratch = Path('/tmp').resolve(strict=True)
    require(not scratch.is_relative_to(output.resolve(strict=False)), 'choose a separate output')
    require(frames.__version__ == '13.0.0', 'use the pinned Pillow release')
    publish = commons.exclusive_directory_rename()
    client = Client()
    remaining, saved = MAX_BATCH_DERIVATIVE, 0
    with commons.private_output(output, manifest=manifest) as fd, tempfile.TemporaryDirectory(
            prefix='debrailler-commons72-', dir=scratch) as temp:
        for row in chosen:
            try:
                remaining -= save_one(row, temp, client, fd, publish, remaining)
            except base.DeferDownloads:
                print('Request interrupted or rate limited. Batch stopped. Respect Retry-After before a new run.',
                      file=sys.stderr)
                break
            except Exception as exc:
                stage = exc.step if isinstance(exc, StepFailure) else 'local'
                print(row['id'], DIAGNOSTICS.get(stage, DIAGNOSTICS['local']), 'Batch stopped.', file=sys.stderr)
                break
            saved += 1
            print(row['id'], 'saved for local review')
    print(f'{saved} saved, {len(chosen) - saved} unsaved')
    return int(saved != len(chosen))


def describe(row):
    print(row['id'], row['status'])
    if row['status'] == HOLD:
        print('  Targeted privacy review required before raw transfer.', row['reason'])
        return
    rights = row['rights']
    print(' ', row['source']['file_page'])
    if row['status'] == ALLOWED:
        credit = row['review']['credit']
        print('  Photo notice to verify', credit['license'], credit['license_url'])
    else:
        print('  Photo license on record', rights['photo_license'], rights['photo_license_url'] or '(see File page)')
    scope = 'source link only, no label' if row['label_scope'] == 'link_only' else row['label_scope'].replace('_', ' ')
    print('  Separate label review', scope, '/', rights['label_scope_warning'].replace('_', ' '))
    print('  Warning', rights['public_warning'])
    if row['id'] in CONTEXT:
        print('  Removing metadata leaves details visible in the photo. Keep the result private.')
    if row['status'] == PENDING:
        pending = row['review']['pending'] if row['review'] else ['original, revision, frame and credit checks']
        print('  Held for review.', ', '.join(
            'Stale MPF index requires an independent decoded pixel hash.' if reason == 'stale_index_needs_decoded_rgb_pin'
            else reason.replace('_', ' ') for reason in pending))
        return
    review = row['review']
    frame = review['frame']
    print('  Original transfer', row['source']['bytes'], 'bytes,', frame['container'], frame['frame_count'],
          'frame(s), saving index', frame['frame_index'], '(zero-based)')
    if frame['container'] == 'JPEG_STALE_MPF':
        print('  The embedded MP index points outside the file. Only the exact verified primary is usable.')
    print('  Credit', review['credit']['display'], review['credit']['original_source'] or '')
    print('  Commons File-page revision', review['lastrevid'])
    for note in review['notices']:
        print('  Notice', note)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--manifest', required=True, type=Path)
    modes = cli.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check-manifest', action='store_true', help='validate the pinned catalog offline')
    modes.add_argument('--list', action='store_true', help='show all dispositions and warnings offline')
    modes.add_argument('--preview', action='store_true', help='review selected warnings and get confirmation offline')
    modes.add_argument('--fetch', action='store_true', help='fetch reviewed selections for private local inspection')
    cli.add_argument('--id', action='append', help='repeat for up to 16 distinct visible IDs')
    cli.add_argument('--output', type=Path, help='fresh, standalone private destination')
    cli.add_argument('--confirm', help='exact preview digest for these IDs, order, warnings and catalog')
    cli.add_argument('--acknowledge-scope', action='store_true', help='acknowledge every selected reuse warning')
    cli.add_argument('--acknowledge-original', action='store_true', help='accept transfer of the entire original including all frames')
    args = cli.parse_args(argv)
    controls = (args.output, args.confirm, args.acknowledge_scope, args.acknowledge_original)
    if args.fetch and not all(controls):
        cli.error('fetch requires output, exact preview confirmation and both acknowledgements')
    if not args.fetch and any(c is not None and c is not False for c in controls):
        cli.error('fetch options require --fetch')
    if bool(args.id) != bool(args.preview or args.fetch):
        cli.error('supply explicit --id selections only with --preview or --fetch')
    try:
        rows, visible = load_catalog(args.manifest)
        if args.check_manifest or args.list:
            if args.list:
                print(LOCAL, MPO)
                for row in rows:
                    describe(row)
            print(f'{len(rows)} catalog entries, {len(visible)} File pages, {len(rows)-len(visible)} privacy holds, '
                  f'{sum(r["status"] == ALLOWED for r in rows)} eligible for opt-in. No network used.')
            return 0
        require(1 <= len(args.id) <= MAX_BATCH and len(set(args.id)) == len(args.id)
                and all(i in visible for i in args.id), 'select 1 to 16 unique visible IDs')
        chosen = [visible[i] for i in args.id]
        print(LOCAL, MPO)
        for row in chosen:
            describe(row)
        require(all(r['status'] == ALLOWED for r in chosen), 'selection includes a hold, no network used')
        require(sum(r['source']['bytes'] for r in chosen) <= MAX_BATCH_SOURCE, 'source batch exceeds 256 MiB')
        confirm = digest('\n'.join([CATALOG_SHA256, LOCAL, MPO, *args.id]).encode())
        if args.preview:
            print('To accept these warnings and the original transfer, use --confirm', confirm,
                  '--acknowledge-scope --acknowledge-original')
            return 0
        require(confirm == args.confirm, 'confirmation differs from selection or review')
        sys.stdout.flush()
        previous = os.umask(0o077)
        try:
            return _download(chosen, args.manifest, args.output)
        finally:
            os.umask(previous)
    except (ValueError, KeyError, TypeError, RecursionError, OSError, AttributeError) as exc:
        # Never echo third party payloads or unrecognized IDs.
        print(str(exc) if type(exc) is ValueError else 'Invalid catalog or destination.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
