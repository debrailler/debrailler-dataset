"""Opt-in fetch of separately reviewed Commons originals for local inspection."""
from __future__ import annotations

import argparse
import ctypes
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
from unicodedata import normalize
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request

from . import download as base

# A single trust pin, not a row list. Refresh only from a new independent review.
REVIEWED_ALLOWLIST_SHA256 = 'd88ed012b84bce56eec941c36f751d7b6e46f918b003146b9ef2ab4f2a335093'
REVIEW = 'source-verified; optional local review only'
LIMITATION = 'Optional local review only. The photo license is not clearance of depicted material or a license to publish a dataset.'
FILE_HOST = 'commons.wikimedia.org'
API = f'https://{FILE_HOST}/w/api.php'
TRACKING = 'utm_source=commons.wikimedia.org&utm_campaign=imageinfo&utm_content=original'
CC_DEED_LOCALE = re.compile(r'deed\.[a-z]{2,3}(?:[-_][a-zA-Z0-9]{2,8}){0,2}')
UTC_UPLOAD_TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
ROW_FIELDS = {'id', 'url', 'sha1', 'sha256', 'bytes', 'orientation', 'manual_rotation_ccw', 'width', 'height', 'credit', 'review', 'lastrevid'}
CREDIT_FIELDS = {'title', 'display', 'source', 'original_source', 'license', 'license_url'}
MAX_MANIFEST = 512 << 10
MAX_API = 512 << 10
MAX_ROWS = 1000
MAX_BATCH = 16
MAX_BATCH_SOURCE = 256 << 20
MAX_BATCH_DERIVATIVE = 512 << 20
MAX_PIXELS = 65_000_000
# Recognize both a source/labels bundle and its materialized offline viewer.
DEFAULT_BUNDLE_SIGNATURES = (('sources.jsonl', 'metadata.jsonl'), base.BROWSER_FILES)
OPTIONAL_MANIFEST_NAME = 'candidate-sources.jsonl'
WARNINGS = re.compile(
    r'\b(?:delete[0-9]*|deleted|deletion requests?|deletion discussion|nominated for deletion|deletion nominations?|'
    r'pending deletion|speedy\s*delet(?:e|ion)|copyvio(?:note)?|copyright violations?|copyright disputes?|'
    r'disputed copyright(?: status| claims?)?|copyright (?:status |claims? )?(?:disputed|questioned)|possibly unfree|'
    r'no permission|permission pending|permission missing|no source|missing source|no licen[cs]e|missing licen[cs]e|'
    r'incorrect licen[cs]e|disputed licen[cs]e|licen[cs]e dispute|licen[cs]e revoked|licen[cs]e review (?:failed|needed|pending)|'
    r'no machine readable licen[cs]e|non free content|permission problem|licen[cs]ing problem|'
    r'unreviewed flickr|flickrreviewfailed|flickr review failed|flickr images not reviewed|privacy|personality rights|'
    r'lack of consent|no consent|freedom of panorama dispute|fop disputed|fop issue|fop violation)\b', re.I)


@dataclass(frozen=True)
class OptionalSource:
    id: str
    url: str
    sha1: str
    sha256: str
    bytes: int
    orientation: int
    rotation: int
    size: tuple[int, int]
    lastrevid: int
    mime: str
    credit: dict


def clean_text(value, what, cap=1500):
    if (not isinstance(value, str) or not value.strip() or len(value) > cap or
            '<' in value or '>' in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError(f'invalid {what}')
    return value


def clean_url(value, *, https=True):
    value = clean_text(value, 'public URL', 4096)
    if any(ord(c) <= 32 or ord(c) == 127 or c == '\\' for c in value):
        raise ValueError('invalid public URL')
    u = urlsplit(value)
    if (u.scheme not in ({'https'} if https else {'https', 'http'}) or not u.hostname or
            u.netloc.lower() != u.hostname or u.username or u.password or u.port):
        raise ValueError('invalid public URL')
    return u


def title_key(value):
    normalized = normalize('NFC', value.replace('_', ' '))
    return clean_text(normalized, 'Commons filename', 600)


def commons_file(value):
    u = clean_url(value)
    if u.netloc != FILE_HOST or u.query or u.fragment or not u.path.startswith('/wiki/'):
        raise ValueError('expected a canonical HTTPS Commons File page')
    decoded = unquote(u.path[len('/wiki/'):], errors='strict')
    if not decoded.startswith('File:'):
        raise ValueError('expected a Commons File page')
    return title_key(decoded[len('File:'):])


def upload(value):
    u = clean_url(value)
    if u.netloc != base.HOST or u.query or u.fragment or not value.isascii():
        raise ValueError('expected a direct query-free HTTPS Wikimedia original')
    match = base.ORIGINAL_PATH.fullmatch(u.path)
    if not match or re.search(r'%(?![0-9A-Fa-f]{2})', match[3]):
        raise ValueError('expected a canonical Commons original upload path')
    name = unquote(match[3], errors='strict')
    if any(c in name for c in '/\\%'):
        raise ValueError('invalid Commons original filename')
    file_title = title_key(name)
    suffix = Path(name).suffix.lower()
    mimes = {'.png': 'image/png', '.jpeg': 'image/jpeg', '.jpg': 'image/jpeg'}
    prefix = hashlib.md5(name.encode('utf-8'), usedforsecurity=False).hexdigest()[:2]
    if suffix not in mimes or match[1] != prefix[0] or match[2] != prefix:
        raise ValueError('unexpected original file type or Commons filename shard')
    return file_title, mimes[suffix]


def cc_license(label, link):
    label = clean_text(label, 'photo license', 100)
    u = clean_url(link, https=False)
    if u.netloc != 'creativecommons.org' or '?' in link or '#' in link:
        raise ValueError('invalid Creative Commons license link')
    if label.casefold() == 'cc0':
        expected = '/publicdomain/zero/1.0'
    else:
        m = re.fullmatch(r'CC (BY|BY-SA) (2\.0|2\.5|3\.0|4\.0)(?: (de))?', label, flags=re.I)
        if not m or (m[3] and (m[1].casefold(), m[2]) != ('by-sa', '3.0')):
            raise ValueError('unexpected or restricted Creative Commons photo license')
        expected = f'/licenses/{m[1].casefold()}/{m[2]}' + (f'/{m[3].casefold()}' if m[3] else '')
    # A translated deed describes the same grant, not a different version or
    # jurisdiction. Match its complete canonical path before considering the
    # one terminal language suffix; never fetch or follow the metadata link.
    if u.path not in (expected, f'{expected}/'):
        prefix = f'{expected}/'
        if not u.path.startswith(prefix) or not CC_DEED_LOCALE.fullmatch(u.path[len(prefix):]):
            raise ValueError('photo license name and link disagree')
    return expected


def photo_credit(value, upload_title):
    if not isinstance(value, dict) or set(value) != CREDIT_FIELDS:
        raise ValueError('missing or unexpected photo attribution fields')
    clean_text(value['title'], 'photo title')
    clean_text(value['display'], 'credited photographer or source')
    if commons_file(value['source']) != upload_title:
        raise ValueError('File page and exact upload filename disagree')
    if value['original_source'] is not None:
        clean_url(value['original_source'], https=False)
    if value['license'] == 'Public domain':
        if value['license_url'] != value['source']:
            raise ValueError('public-domain basis must link to the exact Commons File page')
    else:
        cc_license(value['license'], value['license_url'])
    return value


def load_allowlist(path: Path) -> dict[str, OptionalSource]:
    if not REVIEWED_ALLOWLIST_SHA256:
        raise ValueError('no independently reviewed opt-in manifest is pinned')
    with base.regular_input(path) as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST or hashlib.sha256(raw).hexdigest() != REVIEWED_ALLOWLIST_SHA256:
        raise ValueError('not the independently reviewed opt-in manifest (SHA-256 mismatch)')
    lines = raw.decode('utf-8').removesuffix('\n').split('\n')
    if not 0 < len(lines) <= MAX_ROWS:
        raise ValueError('empty or oversized opt-in manifest')
    rows = {}
    urls = set()
    for index, line in enumerate(lines, start=1):
        try:
            row = json.loads(line, object_pairs_hook=base._unique_dict, parse_constant=base._forbid_constant)
            if not isinstance(row, dict) or set(row) != ROW_FIELDS or row['review'] != REVIEW:
                raise ValueError('unexpected fields or not explicitly eligible as an optional source')
            rid = row['id']
            if not isinstance(rid, str) or not base.PUBLIC_ID.fullmatch(rid) or rid in rows or row['url'] in urls:
                raise ValueError('invalid or duplicate ID or URL')
            file_title, mime = upload(row['url'])
            credit = photo_credit(row['credit'], file_title)
            rotation = row['manual_rotation_ccw']
            if type(rotation) is not int or rotation not in (0, 90, 180, 270):
                raise ValueError('invalid reviewed CCW rotation')
            size = tuple(base.integer(row[k], minimum=1, maximum=16383) for k in ('width', 'height'))
            if size[0] * size[1] > MAX_PIXELS:
                raise ValueError('source raster exceeds the permitted pixel count')
            rows[rid] = OptionalSource(
                rid, row['url'], base.pinned(row['sha1'], 40), base.pinned(row['sha256'], 64),
                base.integer(row['bytes'], minimum=1, maximum=base.MAX_SOURCE),
                base.integer(row['orientation'], minimum=0, maximum=8), rotation, size,
                base.integer(row['lastrevid'], minimum=1, maximum=2**63 - 1), mime, credit,
            )
            urls.add(row['url'])
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f'opt-in manifest row {index}: {exc}') from exc
    return rows


def selected_sources(rows, ids) -> list[OptionalSource]:
    if not ids or len(ids) > MAX_BATCH or len(set(ids)) != len(ids):
        raise ValueError(f'explicitly select 1 to {MAX_BATCH} unique IDs')
    if not all(rid in rows for rid in ids):
        raise ValueError('an ID is not in this independently reviewed opt-in manifest')
    chosen = [rows[rid] for rid in ids]
    if sum(photo.bytes for photo in chosen) > MAX_BATCH_SOURCE:
        raise ValueError('selected source batch exceeds the permitted total bytes')
    return chosen


def api_request(photo, *, notices=False):
    query = {'action': 'parse' if notices else 'query', 'format': 'json', 'formatversion': '2', 'maxlag': '5'}
    pageid = photo.id.removeprefix('commons-')
    if notices:
        # Unlike query prop=categories/templates, parse explicitly emits arrays
        # even when empty. Ask for the current parse, not an archived revision.
        query.update(pageid=pageid, prop='revid|categories|templates|parsewarnings')
    else:
        query.update(pageids=pageid, prop='info|imageinfo', inprop='url', iilimit='1',
                     iiprop='timestamp|url|sha1|size|mime|extmetadata',
                     iiextmetadatafilter='LicenseShortName|LicenseUrl|Copyrighted|Restrictions')
    return Request(API + '?' + urlencode(query), headers={
        'User-Agent': base.USER_AGENT, 'Accept-Encoding': 'identity', 'Accept': 'application/json'})


def marker(text):
    return WARNINGS.search(text.replace('_', ' ').replace('-', ' ')) is not None


def api_problem(payload, *, current_image_only=False):
    if 'error' in payload:
        if payload['error'].get('code') in {'maxlag', 'ratelimited', 'readonly'}:
            raise base.Retryable('Commons API is busy or rate-limiting', stop=True)
        raise base.SourceFailure('Commons API refused verification')
    if 'warnings' in payload or 'query-continue' in payload or ('continue' in payload and not current_image_only):
        raise base.SourceFailure('incomplete Commons File page checks; no fetch attempted')


def upload_time(value):
    if not isinstance(value, str) or not UTC_UPLOAD_TIME.fullmatch(value):
        raise ValueError('expected an exact UTC Commons upload timestamp')
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


def older_upload_cursor(payload):
    if 'continue' not in payload and payload.get('batchcomplete') is True:
        return None
    cursor = payload.get('continue')
    # Our one-page query asks only for info and the latest upload. MediaWiki
    # emits this exact continuation when more (older) imageinfo is available.
    # Do not request it. Other modules or variants mean uncertain completeness.
    if ('batchcomplete' in payload or type(cursor) is not dict or set(cursor) != {'iistart', 'continue'} or
            cursor['continue'] != '||info'):
        raise base.SourceFailure('incomplete Commons File page checks; no fetch attempted')
    return upload_time(cursor['iistart'])


def check_notices(payload, photo, revision):
    try:
        api_problem(payload)
        parsed = payload['parse']
        rid = int(photo.id.removeprefix('commons-'))
        title = parsed['title']
        if (type(parsed['pageid']) is not int or parsed['pageid'] != rid or
                not title.startswith('File:') or title_key(title[5:]) != commons_file(photo.credit['source']) or
                type(parsed['revid']) is not int or parsed['revid'] != revision or revision != photo.lastrevid):
            raise base.SourceFailure('Commons notice check is not for the same current reviewed File page revision')
        if type(parsed['parsewarnings']) is not list:
            raise ValueError('invalid parsewarnings')
        if parsed['parsewarnings']:
            raise base.SourceFailure('Commons reported a page parsing warning; no fetch attempted')
        for field, key in (('categories', 'category'), ('templates', 'title')):
            entries = parsed[field]
            if type(entries) is not list:
                raise ValueError('invalid notice list')
            for entry in entries:
                name = clean_text(entry[key], 'Commons notice title')
                if marker(name):
                    raise base.SourceFailure('current Commons File page has a deletion, license, copyright or privacy warning')
    except base.SourceFailure:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, UnicodeError, ValueError) as exc:
        raise base.SourceFailure('incomplete or unexpected Commons notice lists; no fetch attempted') from exc


def current_version(payload, photo) -> int:
    try:
        api_problem(payload, current_image_only=True)
        older = older_upload_cursor(payload)
        pages = payload['query']['pages']
        if len(pages) != 1:
            raise base.SourceFailure('Commons File page has no unambiguous exact match')
        page = pages[0]
        if any(key in page for key in ('missing', 'invalid', 'redirect', 'known')):
            raise base.SourceFailure('Commons File page is missing, removed, invalid or redirected')
        rid = int(photo.id.removeprefix('commons-'))
        title = commons_file(photo.credit['source'])
        if (type(page['pageid']) is not int or page['pageid'] != rid or page['ns'] != 6 or
                not page['title'].startswith('File:') or title_key(page['title'][5:]) != title or
                commons_file(page['canonicalurl']) != title):
            raise base.SourceFailure('Commons File page identity changed; no substitute used')
        imgs = page['imageinfo']
        if len(imgs) != 1:
            raise base.SourceFailure('Commons File page has no single current original')
        img = imgs[0]
        current = upload_time(img['timestamp'])
        if older is not None and older >= current:
            raise base.SourceFailure('Commons continuation does not refer to an older upload')
        u = urlsplit(img['url'])
        if u.query not in ('', TRACKING) or u.fragment or u._replace(query='').geturl() != photo.url:
            raise base.SourceFailure('Commons API current original URL changed; no substitute used')
        if (commons_file(img['descriptionurl']) != title or img['sha1'] != photo.sha1 or
                type(img['size']) is not int or img['size'] != photo.bytes or img['mime'] != photo.mime):
            raise base.SourceFailure('Commons API current original revision differs from the reviewed source')
        metadata = img['extmetadata']
        def field(name):
            result = metadata.get(name, {}).get('value', '')
            if not isinstance(result, str):
                raise ValueError('unexpected Commons API metadata field')
            return result.strip()
        if field('Restrictions'):
            raise base.SourceFailure('current Commons photo has unapproved additional restrictions')
        if photo.credit['license'] == 'Public domain':
            domain = field('LicenseShortName').casefold()
            link = field('LicenseUrl')
            if (domain not in {'public domain', 'pdm'} or field('Copyrighted').casefold() != 'false' or
                    (link and not re.fullmatch(r'https?://creativecommons\.org/publicdomain/mark/1\.0/?', link))):
                raise base.SourceFailure('Commons API public-domain status differs from the reviewed photo')
        else:
            try:
                observed = cc_license(field('LicenseShortName'), field('LicenseUrl'))
            except ValueError as exc:
                raise base.SourceFailure('Commons API current photo license cannot be verified') from exc
            if observed != cc_license(photo.credit['license'], photo.credit['license_url']):
                raise base.SourceFailure('Commons API current photo license differs from the reviewed photo')
        revision = base.integer(page['lastrevid'], minimum=1, maximum=2**63 - 1)
        if revision != photo.lastrevid:
            raise base.SourceFailure('Commons File page changed since review; re-review is required before fetching')
        return revision
    except base.SourceFailure:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, UnicodeError, ValueError) as exc:
        raise base.SourceFailure('unexpected Commons API response; no fetch attempted') from exc


class OptionalClient(base.CommonsDownloader):
    """Share the default direct byte verifier, isolating the optional page preflight and encodings."""
    def _retry(self, action):
        for attempt in range(base.ATTEMPTS):
            wait = self.last_start + base.MIN_START_INTERVAL - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.last_start = self.clock()
            try:
                return action(self.last_start + base.ATTEMPT_SECONDS)
            except base.Retryable as exc:
                if exc.delay > base.MAX_RETRY_AFTER or (exc.stop and attempt + 1 == base.ATTEMPTS):
                    raise base.DeferDownloads(f'{exc}; stopped the batch, retry later') from exc
                if attempt + 1 == base.ATTEMPTS:
                    raise base.SourceFailure(f'{exc}; {base.ATTEMPTS} attempts made') from exc
                self.sleep(max(exc.delay, 2 ** (attempt + 1)))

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

    def fetch(self, photo, path):
        upload(photo.url)
        current_req = api_request(photo)
        notices_req = api_request(photo, notices=True)
        version = self._retry(lambda deadline: current_version(self._api_once(current_req, deadline), photo))
        self._retry(lambda deadline: check_notices(self._api_once(notices_req, deadline), photo, version))
        self._retry(lambda deadline: self._fetch_once(photo, path, deadline))
        return version


def sanitized(photo, raw, output):
    if photo.mime == 'image/jpeg':
        from PIL import Image
        from .materialize_photo import materialize_photo
        with Image.open(raw, formats=('JPEG',)) as original:
            if original.format != 'JPEG' or getattr(original, 'n_frames', 1) != 1:
                raise ValueError('expected one reviewed JPEG frame; multi-frame containers are not supported')
        materialize_photo(raw, output, orientation=photo.orientation, manual_rotation_ccw=photo.rotation)
        return
    from io import BytesIO
    from PIL import Image, ImageCms, ImageOps
    from .materialize_photo import ROTATE

    with Image.open(raw, formats=('PNG',)) as original:
        if original.width * original.height > MAX_PIXELS or getattr(original, 'n_frames', 1) != 1:
            raise ValueError('source is oversized or animated; expected a still PNG')
        actual = original.getexif().get(274, 1)
        if type(actual) is not int or actual != photo.orientation:
            raise ValueError('PNG camera orientation differs from the verified original')
        icc = original.info.get('icc_profile')
        upright = ImageOps.exif_transpose(original)
        if photo.rotation:
            upright = upright.transpose(ROTATE[photo.rotation])
        rgba = upright.convert('RGBA')
        rgb = upright.convert('RGB')
        if icc:
            rgb = ImageCms.profileToProfile(rgb, ImageCms.ImageCmsProfile(BytesIO(icc)),
                                            ImageCms.createProfile('sRGB'), outputMode='RGB')
        white = Image.new('RGB', upright.size, '#ffffff')
        white.paste(rgb, mask=rgba.getchannel('A'))
        clean = Image.frombytes('RGB', white.size, white.tobytes())
    clean.save(output, 'WEBP', lossless=True, method=2, exact=True)


@contextmanager
def private_output(path, *, manifest=None):
    if '..' in path.parts:
        raise ValueError('output may not contain parent traversals')
    path = path.absolute()
    # Resolve before testing parent existence, including missing nested subdirs.
    # Actual creation still walks the lexical path using O_NOFOLLOW.
    canonical = path.resolve(strict=False)
    ancestors = (canonical, *canonical.parents)
    if (any(os.path.lexists(p / '.git') for p in ancestors) or
            canonical.is_relative_to(Path(__file__).resolve().parents[1])):
        raise ValueError('use a fresh standalone output directory outside any Git checkout or tools release')
    manifest_dir = manifest.resolve(strict=True).parent if manifest is not None else None
    if any(p == manifest_dir or os.path.lexists(p / OPTIONAL_MANIFEST_NAME) or
           any(all(os.path.lexists(p / name) for name in signature) for signature in DEFAULT_BUNDLE_SIGNATURES)
           for p in ancestors):
        raise ValueError('choose an output outside the default labels/browser bundle and optional source directory')
    if path.anchor != '/' or not path.name or not path.parent.is_dir():
        raise ValueError('use a fresh standalone output directory whose parent exists')
    with base.directory(path.parent) as parent:
        # Atomic exclusive creation; parent and target are not followed through symlinks.
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent)
        except FileExistsError as exc:
            raise ValueError('output already exists; choose a fresh directory, even for retries') from exc
        fd = os.open(path.name, base.DIR_FLAGS, dir_fd=parent)
        try:
            if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
                raise ValueError('output directory is not private')
            yield fd
        finally:
            os.close(fd)


def exclusive_directory_rename():
    # POSIX rename can silently replace an existing empty directory. Use the
    # native no-replace operations; never fall back to check-then-rename.
    native = {'linux': ('renameat2', 1), 'darwin': ('renameatx_np', 4)}
    try:
        symbol, flag = native[sys.platform]  # RENAME_NOREPLACE / RENAME_EXCL
        rename = getattr(ctypes.CDLL(None, use_errno=True), symbol)
    except (KeyError, AttributeError, OSError) as exc:
        raise ValueError('platform does not expose atomic exclusive folder publishing') from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int

    def publish(fd, temporary, name):
        if rename(fd, os.fsencode(temporary), fd, os.fsencode(name), flag) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), name)
    return publish


def install_pair(fd, rid, files, publish):
    # Stage sanitized files on the destination filesystem, not the raw input.
    # The final record directory appears in a single no-replace operation.
    staging = '.pending-' + secrets.token_hex(16)
    os.mkdir(staging, mode=0o700, dir_fd=fd)
    stage_fd = None
    committed = False
    try:
        stage_fd = os.open(staging, base.DIR_FLAGS, dir_fd=fd)
        for source, name, pin in files:
            base.install(source, stage_fd, name, pin)
        publish(fd, staging, rid)
        committed = True
    finally:
        if stage_fd is not None:
            try:
                if not committed:
                    for _, name, _ in files:
                        try:
                            os.unlink(name, dir_fd=stage_fd)
                        except FileNotFoundError:
                            pass
            finally:
                os.close(stage_fd)
        if not committed:
            # Never reap the destination or another writer's output.
            os.rmdir(staging, dir_fd=fd)


def fetch_selected(photos, output, *, temp_parent, client=None, manifest=None):
    client = OptionalClient() if client is None else client
    publish = exclusive_directory_rename()
    installed, failed, output_bytes = 0, 0, 0
    with private_output(output, manifest=manifest) as fd, tempfile.TemporaryDirectory(prefix='debrailler-opt-in-', dir=temp_parent) as tmp:
        for photo in photos:
            try:
                with tempfile.TemporaryDirectory(dir=tmp) as record_dir:
                    local = Path(record_dir)
                    raw, image, notice = (local / key for key in ('original', 'photo.webp', 'credit.json'))
                    version = client.fetch(photo, raw)
                    try:
                        sanitized(photo, raw, image)
                    finally:
                        raw.unlink(missing_ok=True)
                    with base.regular_input(image) as stream:
                        derivative_size = os.fstat(stream.fileno()).st_size
                        if output_bytes + derivative_size > MAX_BATCH_DERIVATIVE:
                            raise ValueError('local derivative batch byte ceiling reached; choose a smaller batch')
                        derived = base.file_sha(stream)
                    base.check_webp(image, derived, photo.size)
                    photo_name = f'{photo.id}.webp'
                    credit = {'id': photo.id, 'scope': LIMITATION, 'credit': photo.credit,
                              'photo': photo_name, 'original_upload': photo.url, 'original_sha1': photo.sha1,
                              'original_sha256': photo.sha256, 'local_webp_sha256': derived,
                              'commons_page_revision_checked': version,
                              'checked_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                              'changes': ['Orientation normalized; camera EXIF/GPS and other source metadata omitted.',
                                          'Converted to upright RGB and saved as lossless WebP.'],
                              'width': photo.size[0], 'height': photo.size[1]}
                    if photo.rotation:
                        credit['changes'].append(f'Reviewed {photo.rotation}° counterclockwise rotation applied.')
                    if photo.mime == 'image/png':
                        credit['changes'].append('Transparency, if present, composited against white.')
                    body = (json.dumps(credit, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
                    notice.write_bytes(body)
                    install_pair(fd, photo.id, ((image, photo_name, derived),
                                              (notice, f'{photo.id}.credit.json', hashlib.sha256(body).hexdigest())), publish)
                    output_bytes += derivative_size
                print(f'{photo.id}: verified, sanitized and saved for local review only')
                installed += 1
            except (OSError, ValueError, RuntimeError) as exc:
                failed += 1
                print(f'{photo.id}: {exc}', file=sys.stderr)
                if isinstance(exc, base.DeferDownloads):
                    break
    print(f'{installed} saved locally, {failed} failed, {len(photos) - installed - failed} not attempted')
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--manifest', type=Path, required=True, help='separately reviewed opt-in sources JSONL')
    parser.add_argument('--check-manifest', action='store_true', help='check the fixed manifest offline; no fetch')
    parser.add_argument('--id', action='append', help='select an eligible Commons ID; repeat for more than one')
    parser.add_argument('--output', type=Path, help='new private directory outside the tools and any Git checkout')
    parser.add_argument('--acknowledge', action='store_true', help='acknowledge local review is not redistribution clearance')
    args = parser.parse_args(argv)
    if args.check_manifest and (args.id or args.output or args.acknowledge):
        parser.error('--check-manifest cannot be combined with fetch options')
    if not args.check_manifest and not (args.id and args.output and args.acknowledge):
        parser.error('fetch requires at least one --id, --output and --acknowledge')
    try:
        sources = load_allowlist(args.manifest)
        if args.check_manifest:
            print(f'Validated {len(sources)} optional local-review sources; no network used')
            return 0
        chosen = selected_sources(sources, args.id)
        temp_parent = Path('/tmp').resolve(strict=True)
        if temp_parent.is_relative_to(args.output.absolute()):
            raise ValueError('choose an output separate from raw temporary storage')
        print(LIMITATION)
        return fetch_selected(chosen, args.output, temp_parent=temp_parent, manifest=args.manifest)
    except (ValueError, OSError, ImportError) as exc:
        print(f'Optional fetch not completed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
