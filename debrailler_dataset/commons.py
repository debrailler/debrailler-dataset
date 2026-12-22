"""Wikimedia Commons source, license and notice checks and private output helpers."""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from unicodedata import normalize
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request

from . import download as base

FILE_HOST = 'commons.wikimedia.org'
API = f'https://{FILE_HOST}/w/api.php'
TRACKING = 'utm_source=commons.wikimedia.org&utm_campaign=imageinfo&utm_content=original'
CC_DEED_LOCALE = re.compile(r'deed\.[a-z]{2,3}(?:[-_][a-zA-Z0-9]{2,8}){0,2}')
UTC_UPLOAD_TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
CREDIT_FIELDS = {'title', 'display', 'source', 'original_source', 'license', 'license_url'}
MAX_PIXELS = 65_000_000
PROTECTED = ('.git', 'sources.jsonl', 'labels.jsonl', 'metadata.jsonl', 'index.html',
             'candidate-sources.jsonl', 'commons72.jsonl', 'DATASET.md', 'CREDITS.md', 'SOURCES.md')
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
class Source:
    id: str
    url: str
    sha1: str
    sha256: str
    bytes: int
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


@contextmanager
def private_output(path, *, manifest):
    if '..' in path.parts:
        raise ValueError('output may not contain parent traversals')
    path = path.absolute()
    # Resolve before testing parent existence, including missing nested subdirs.
    # Actual creation still walks the lexical path using O_NOFOLLOW.
    canonical = path.resolve(strict=False)
    ancestors = (canonical, *canonical.parents)
    # Reject even partial browser, label, and catalog trees, including renamed manifests.
    if (canonical.is_relative_to(Path(__file__).resolve().parents[1]) or
            manifest.resolve(strict=True).parent in ancestors or
            any(os.path.lexists(p / name) for p in ancestors for name in PROTECTED)):
        raise ValueError('choose an output outside Git checkouts, tools, catalogs, labels and browsers')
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
