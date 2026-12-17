"""Fetch only pinned Wikimedia Commons JPEGs; install only verified, sanitized WebP."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

USER_AGENT = 'DebraillerDataset/0.1 (https://github.com/debrailler)'
HOST = 'upload.wikimedia.org'
PUBLIC_ID = re.compile(r'commons-[1-9][0-9]{0,15}\Z')
ORIGINAL_PATH = re.compile(r'/wikipedia/commons/([0-9a-f])/([0-9a-f]{2})/([A-Za-z0-9_.!$&\x27()+,;=@~%\-]+)\Z')
MIN_START_INTERVAL, SOCKET_TIMEOUT, ATTEMPT_SECONDS = 1.0, 20.0, 120.0
MAX_RETRY_AFTER, ATTEMPTS = 30.0, 3
MAX_SOURCE, MAX_DERIVATIVE, CHUNK = 64 << 20, 256 << 20, 64 << 10
MAX_LINE, MAX_ROWS = 1 << 20, 10000
TRANSIENT = {408, 429, 500, 502, 503, 504}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
BROWSER_FILES = ("index.html", "metadata.jsonl", "DATASET.md", "CREDITS.md")
# v0.1 Commons-only reviewed membership, independent of the extracted files.
ROSTER_SIZE = 84
ROSTER_SHA256 = "237676ebad947c9c73291f95ce9e31d4b227cd0229b58c37b0428d5b449c5b47"
MAX_CATALOG = 16 << 20


@dataclass(frozen=True)
class Photo:
    id: str
    url: str
    bytes: int
    sha1: str
    sha256: str | None
    orientation: int
    rotation: int
    image: str
    thumbnail: str
    image_sha: str
    thumb_sha: str
    size: tuple[int, int]


class SourceFailure(ValueError):
    """The pinned input could not be fetched or verified."""


class Retryable(SourceFailure):
    def __init__(self, message, *, delay=0, stop=False):
        super().__init__(message)
        self.delay = delay
        self.stop = stop


class DeferDownloads(SourceFailure):
    """The host is rate-limiting; stop the batch and retry later."""


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def original_url(url: object) -> str:
    if not isinstance(url, str) or not url.startswith(f'https://{HOST}/') or not url.isascii():
        raise ValueError(f'not a direct HTTPS {HOST} URL')
    if any(ord(c) <= 32 or ord(c) == 127 for c in url) or '?' in url or '#' in url:
        raise ValueError('query, fragment and raw whitespace are not allowed')
    u = urlsplit(url)
    m = ORIGINAL_PATH.fullmatch(u.path)
    if u.netloc != HOST or not m or re.search(r'%(?![0-9A-Fa-f]{2})', m[3]):
        raise ValueError('not a canonical Commons original upload path')
    name = unquote(m[3], errors='strict')
    if (not name.lower().endswith(('.jpg', '.jpeg')) or any(c in name for c in '/\\%')
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ValueError('not a canonical original Commons JPEG filename')
    route = hashlib.md5(name.encode('utf-8'), usedforsecurity=False).hexdigest()
    if (m[1], m[2]) != (route[:1], route[:2]):
        raise ValueError('Commons original path does not match the filename directory')
    return url


def _unique_dict(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f'duplicate JSON key {key!r}')
        out[key] = value
    return out


def _forbid_constant(name):
    raise ValueError(f'invalid JSON constant {name!r}')


@contextmanager
def regular_input(path: Path):
    with os.fdopen(os.open(path, FILE_FLAGS), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f'{path.name}: expected a regular file, not a symlink or device')
        yield stream


def records(path: Path):
    with regular_input(path) as src:
        for n in range(1, MAX_ROWS + 2):
            line = src.readline(MAX_LINE + 1)
            if not line:
                break
            if len(line) > MAX_LINE or n > MAX_ROWS:
                raise ValueError(f'{path.name}:{n}: manifest bound exceeded')
            try:
                row = json.loads(line.decode('utf-8'), object_pairs_hook=_unique_dict,
                                 parse_constant=_forbid_constant)
                if not isinstance(row, dict):
                    raise ValueError('expected a JSON object')
                yield row
            except (ValueError, RecursionError) as exc:
                raise ValueError(f'{path.name}:{n}: {exc}') from exc


def pinned(value, count):
    if not isinstance(value, str) or not re.fullmatch(rf'[0-9a-f]{{{count}}}', value):
        raise ValueError(f'expected a {count}-digit lowercase hexadecimal pin')
    return value


def integer(value, *, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'expected an integer between {minimum} and {maximum}')
    return value


def load_manifest(bundle: Path, label_rows=None) -> list[Photo]:
    labels = {}
    for label in records(bundle / 'metadata.jsonl') if label_rows is None else label_rows:
        rid = label.get('id')
        if not isinstance(rid, str) or rid in labels:
            raise ValueError('missing or duplicate metadata ID')
        labels[rid] = label
    expected = {rid for rid, label in labels.items() if label.get('collection') == 'commons'}
    source_fields = {'id', 'url', 'sha1', 'bytes', 'image', 'orientation', 'manual_rotation_ccw', 'output_sha256'}
    ids, urls, photos = set(), set(), []
    for row in records(bundle / 'sources.jsonl'):
        rid = row.get('id')
        if not isinstance(rid, str) or not PUBLIC_ID.fullmatch(rid) or rid in ids or rid not in expected:
            raise ValueError('sources.jsonl: missing, repeated or unpaired Commons ID')
        ids.add(rid)
        label = labels[rid]
        try:
            if set(row) not in (source_fields, source_fields | {'sha256'}):
                raise ValueError('unexpected or missing source fields')
            image, thumb = f'images/{rid}.webp', f'thumbs/{rid}.webp'
            if row['image'] != image or label.get('image') != image or label.get('thumbnail') != thumb:
                raise ValueError('noncanonical or mismatched output path')
            image_sha = pinned(row['output_sha256'], 64)
            if label.get('sha256') != image_sha:
                raise ValueError('source and label output SHA-256 do not match')
            url = original_url(row['url'])
            if url in urls:
                raise ValueError('duplicate original URL')
            urls.add(url)
            rotation = row['manual_rotation_ccw']
            if type(rotation) is not int or rotation not in (0, 90, 180, 270):
                raise ValueError('invalid manual CCW quarter-turn')
            photo = Photo(
                rid, url, integer(row['bytes'], minimum=1, maximum=MAX_SOURCE),
                pinned(row['sha1'], 40), pinned(row['sha256'], 64) if 'sha256' in row else None,
                integer(row['orientation'], minimum=0, maximum=8), rotation, image, thumb,
                image_sha, pinned(label.get('thumbnail_sha256'), 64),
                tuple(integer(label.get(axis), minimum=1, maximum=16383) for axis in ('width', 'height')),
            )
            photos.append(photo)
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f'{rid}: {exc}') from exc
    if not expected or ids != expected:
        raise ValueError('sources.jsonl must have exactly one original for every Commons label')
    return photos


def roster_pin(ids) -> str:
    return hashlib.sha256(('\n'.join(sorted(ids)) + '\n').encode('ascii')).hexdigest()


class EmbeddedCatalog(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts, self.found, self.inside = [], False, False

    def handle_starttag(self, tag, attrs):
        if ('id', 'catalog') not in attrs:
            return
        if (self.found or tag != 'script' or len(attrs) != 2
                or dict(attrs) != {'id': 'catalog', 'type': 'application/json'}):
            raise ValueError('expected one embedded JSON catalog in index.html')
        self.found = self.inside = True

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == 'script':
            self.inside = False


def checked_catalog(bundle: Path) -> list[dict]:
    labels = list(records(bundle / 'metadata.jsonl'))
    ids = [row.get('id') for row in labels]
    if (len(ids) != ROSTER_SIZE or any(not isinstance(rid, str) or not PUBLIC_ID.fullmatch(rid) for rid in ids)
            or len(set(ids)) != len(ids) or roster_pin(ids) != ROSTER_SHA256
            or any(row.get('collection') != 'commons' for row in labels)):
        raise ValueError('metadata does not match the complete reviewed Commons v0.1 roster')
    with regular_input(bundle / 'index.html') as stream:
        raw = stream.read(MAX_CATALOG + 1)
    if len(raw) > MAX_CATALOG:
        raise ValueError('offline browser exceeds catalog size limit')
    parser = EmbeddedCatalog()
    parser.feed(raw.decode('utf-8'))
    parser.close()
    if not parser.found or parser.inside:
        raise ValueError('missing or unterminated embedded catalog in index.html')
    embedded = json.loads(''.join(parser.parts), object_pairs_hook=_unique_dict, parse_constant=_forbid_constant)
    # Compare normalized JSON rather than Python equality (True equals 1 there).
    def normalize(obj):
        return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    if normalize(embedded) != normalize(labels):
        raise ValueError('embedded catalog differs from metadata.jsonl')
    return labels


class CommonsDownloader:
    def __init__(self, opener=None, *, clock=time.monotonic, sleep=time.sleep):
        # Do not use environment proxy configuration or any account, auth, cookie or Referer.
        self.opener = opener if opener is not None else build_opener(ProxyHandler({}), RefuseRedirects())
        self.clock, self.sleep = clock, sleep
        self.last_start = float('-inf')

    def fetch(self, photo: Photo, path: Path) -> None:
        original_url(photo.url)
        for attempt in range(ATTEMPTS):
            wait = self.last_start + MIN_START_INTERVAL - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.last_start = self.clock()
            try:
                self._fetch_once(photo, path, self.last_start + ATTEMPT_SECONDS)
                return
            except Retryable as exc:
                if exc.delay > MAX_RETRY_AFTER or (exc.stop and attempt + 1 == ATTEMPTS):
                    raise DeferDownloads(f'{exc}; stopped the batch, retry later') from exc
                if attempt + 1 == ATTEMPTS:
                    raise SourceFailure(f'{exc}; {ATTEMPTS} attempts made') from exc
                self.sleep(max(exc.delay, 2 ** (attempt + 1)))

    def _fetch_once(self, photo: Photo, path: Path, deadline: float) -> None:
        request = Request(photo.url, headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'identity'})
        try:
            response = self.opener.open(request, timeout=SOCKET_TIMEOUT)
        except HTTPError as exc:
            try:
                self._status(exc.code, exc.headers)
            finally:
                exc.close()
            raise SourceFailure(f'unexpected HTTP error {exc.code}') from exc
        except (URLError, OSError, HTTPException) as exc:
            raise Retryable('connection failed or timed out') from exc
        with response:
            self._status(response.status, response.headers)
            if response.geturl() != photo.url:
                raise SourceFailure('unexpected response URL; no substitute used')
            length = response.headers.get('Content-Length')
            if length is not None and (not re.fullmatch(r'[0-9]{1,10}', length) or int(length) != photo.bytes):
                raise SourceFailure('original byte count changed; no substitute used')
            if response.headers.get('Content-Encoding', 'identity').strip().lower() != 'identity':
                raise SourceFailure('server did not send identity-encoded original bytes')
            # The byte ceiling is the smaller, frozen per-JPEG size. read1() checks the
            # attempt wall clock after each bounded socket read, even for trickling bodies.
            sha1, sha256, total = hashlib.sha1(usedforsecurity=False), hashlib.sha256(), 0
            with path.open('wb') as out:
                while True:
                    try:
                        if self.clock() >= deadline:
                            raise TimeoutError('attempt time limit')
                        block = response.read1(min(CHUNK, photo.bytes - total + 1))
                        if self.clock() >= deadline:
                            raise TimeoutError('attempt time limit')
                    except (OSError, HTTPException) as exc:
                        raise Retryable('download interrupted or timed out') from exc
                    if not block:
                        break
                    total += len(block)
                    if total > photo.bytes:
                        raise SourceFailure('original is larger than its pinned size; no substitute used')
                    sha1.update(block)
                    sha256.update(block)
                    out.write(block)
            if total != photo.bytes:
                raise SourceFailure('truncated original; byte count disagrees with pin')
            if sha1.hexdigest() != photo.sha1 or (photo.sha256 and sha256.hexdigest() != photo.sha256):
                raise SourceFailure('original source digest changed; no substitute used')

    @staticmethod
    def _status(code, headers):
        if code == 200:
            return
        if code in TRANSIENT:
            delay = 0
            retry = (headers.get('Retry-After') or '').strip()
            try:
                if retry.isascii() and retry.isdecimal():
                    delay = MAX_RETRY_AFTER + 1 if len(retry) > 10 else int(retry)
                elif retry:
                    delay = max(0, parsedate_to_datetime(retry).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError, OSError):
                pass
            raise Retryable(f'HTTP {code}', delay=delay, stop=code in (429, 503))
        if 300 <= code <= 399:
            raise SourceFailure(f'HTTP {code}: redirects are never followed; review the original URL')
        if code in (404, 410):
            raise SourceFailure(f'HTTP {code}: pinned original is missing; no substitute used')
        raise SourceFailure(f'HTTP {code}: pinned original unavailable')


@contextmanager
def directory(path: Path):
    """Open every component without following symlinks; create only the output leaf."""
    if '..' in path.parts:
        raise ValueError('output path may not contain parent traversals')
    path = path.absolute()
    if path.anchor != '/' or path == Path('/'):
        raise ValueError('choose a dedicated output directory')
    fd = os.open('/', DIR_FLAGS)
    try:
        for i, part in enumerate(path.parts[1:], start=2):
            try:
                nxt = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if i != len(path.parts):
                    raise ValueError('create the output directory parent first') from None
                nxt = mkdir_child(fd, part)
            os.close(fd)
            fd = nxt
        yield fd
    finally:
        os.close(fd)


def mkdir_child(fd, name):
    try:
        os.mkdir(name, dir_fd=fd)
    except FileExistsError:
        pass
    return os.open(name, DIR_FLAGS, dir_fd=fd)


def file_sha(stream, *, out=None):
    digest, total = hashlib.sha256(), 0
    while block := stream.read(CHUNK):
        total += len(block)
        if total > MAX_DERIVATIVE:
            raise ValueError('file exceeds the maximum permitted derivative size')
        digest.update(block)
        if out is not None:
            out.write(block)
    return digest.hexdigest()


def existing(fd, name, pin):
    try:
        afile = os.open(name, FILE_FLAGS, dir_fd=fd)
    except FileNotFoundError:
        return False
    with os.fdopen(afile, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DERIVATIVE or file_sha(stream) != pin:
            raise ValueError(f'{name}: existing output is not the pinned regular file; not overwritten')
    return True


def check_webp(path: Path, pin: str, dimensions=None):
    """Verify a pristine lossless WebP (no camera metadata) and its pinned digest."""
    with path.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        tag = stream.read(12)
        if (len(tag) != 12 or tag[:4] != b'RIFF' or tag[8:] != b'WEBP'
                or int.from_bytes(tag[4:8], 'little') != size - 8 or size > MAX_DERIVATIVE):
            raise ValueError('unexpected reconstructed WebP container')
        actual_size = None
        seen = set()
        while stream.tell() < size:
            head = stream.read(8)
            chunk, length = head[:4], int.from_bytes(head[4:], 'little')
            end = stream.tell() + length + length % 2
            if len(head) != 8 or chunk not in (b'VP8L', b'VP8X') or chunk in seen or end > size:
                raise ValueError('reconstructed WebP contains unexpected chunks or metadata')
            seen.add(chunk)
            if chunk == b'VP8L':
                encoded = stream.read(5)
                if length < 5 or len(encoded) != 5 or encoded[0] != 0x2F:
                    raise ValueError('invalid lossless WebP header')
                bits = int.from_bytes(encoded[1:], 'little')
                actual_size = ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            stream.seek(end)
        if actual_size is None or (dimensions and actual_size != dimensions):
            raise ValueError('reconstructed WebP has unexpected dimensions')
        stream.seek(0)
        if file_sha(stream) != pin:
            raise ValueError('reconstructed WebP SHA-256 differs; check the pinned image toolchain')


def install(path: Path, fd, name, pin):
    """Atomically link a verified sibling temp file; never replace any name."""
    tmp = '.download-' + secrets.token_hex(16)
    new = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
    try:
        with os.fdopen(new, 'wb') as out, path.open('rb') as source:
            if file_sha(source, out=out) != pin:
                raise ValueError('temporary file changed before installation')
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            if not existing(fd, name, pin):
                raise ValueError(f'{name}: output appeared during install; not overwritten') from None
        os.fsync(fd)
    finally:
        os.unlink(tmp, dir_fd=fd)


def install_browser(bundle: Path, fd, tmp: Path) -> None:
    # Copy only the allowlisted offline view layer, never arbitrary bundle files.
    todo = []
    for name in BROWSER_FILES:
        with regular_input(bundle / name) as source, (tmp / name).open('xb') as out:
            pin = file_sha(source, out=out)
        if not existing(fd, name, pin):
            todo.append((name, pin))
    for name, pin in todo:
        install(tmp / name, fd, name, pin)


def retrieve(photos, output: Path, *, temp_parent: Path, downloader=None, materializer=None, browser=None):
    if materializer is None:
        from .materialize_photo import materialize_photo
        materializer = materialize_photo
    downloader = downloader if downloader is not None else CommonsDownloader()
    ok, skipped, failed, stopped = 0, 0, 0, False
    with directory(output) as out, tempfile.TemporaryDirectory(prefix='debrailler-fetch-', dir=temp_parent) as tmp:
        imgs = mkdir_child(out, 'images')
        try:
            thumbs = mkdir_child(out, 'thumbs')
            try:
                for photo in photos:
                    name = f'{photo.id}.webp'
                    try:
                        has_image = existing(imgs, name, photo.image_sha)
                        has_thumb = existing(thumbs, name, photo.thumb_sha)
                        if has_image and has_thumb:
                            skipped += 1
                            print(f'{photo.id}: already verified')
                            continue
                        with tempfile.TemporaryDirectory(dir=tmp) as record_tmp:
                            local = Path(record_tmp)
                            raw, image, thumb = (local / key for key in ('original.jpg', 'image.webp', 'thumb.webp'))
                            downloader.fetch(photo, raw)
                            try:
                                materializer(raw, image, orientation=photo.orientation, manual_rotation_ccw=photo.rotation,
                                             thumbnail_path=thumb)
                            finally:
                                raw.unlink(missing_ok=True)
                            check_webp(image, photo.image_sha, photo.size)
                            check_webp(thumb, photo.thumb_sha)
                            if not has_image:
                                install(image, imgs, name, photo.image_sha)
                            if not has_thumb:
                                install(thumb, thumbs, name, photo.thumb_sha)
                        ok += 1
                        print(f'{photo.id}: verified and installed')
                    except (ValueError, OSError, RuntimeError) as exc:
                        failed += 1
                        print(f'{photo.id}: {exc}', file=sys.stderr)
                        if isinstance(exc, DeferDownloads):
                            stopped = True
                            break
            finally:
                os.close(thumbs)
        finally:
            os.close(imgs)
        if not failed and browser is not None:
            install_browser(browser, out, Path(tmp))
            print('Offline browser installed: open index.html in the output directory')
    print(f'{ok} installed, {skipped} already verified, {failed} failed'
          + (f', {len(photos) - ok - skipped - failed} not attempted' if stopped else ''))
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', required=True, type=Path, help='directory containing sources.jsonl and metadata.jsonl')
    parser.add_argument('--output', type=Path, help='separate local destination for sanitized images/ and thumbs/')
    parser.add_argument('--id', action='append', help='fetch only this Commons ID; repeat for more than one')
    parser.add_argument('--check-manifest', action='store_true', help='validate manifests offline; no image dependencies')
    parser.add_argument('--with-browser', action='store_true', help='copy the offline view files after a full successful download')
    args = parser.parse_args(argv)
    if args.check_manifest and (args.output or args.id or args.with_browser):
        parser.error('--check-manifest cannot be combined with --output, --id or --with-browser')
    if args.with_browser and args.id:
        parser.error('--with-browser needs the complete manifest, without --id')
    if not args.check_manifest and args.output is None:
        parser.error('--output is required when fetching')
    try:
        bundle = args.bundle.resolve(strict=True)
        photos = load_manifest(bundle, checked_catalog(bundle))
        if args.check_manifest:
            print(f'Validated {len(photos)} Commons sources ({sum(photo.bytes for photo in photos):,} original bytes); no network used')
            return 0
        if args.with_browser:
            for name in BROWSER_FILES:
                with regular_input(bundle / name):
                    pass
        if args.id:
            selected = set(args.id)
            if len(selected) != len(args.id) or not selected <= {p.id for p in photos}:
                raise ValueError('only unique IDs in the checked Commons source manifest are accepted')
            photos = [p for p in photos if p.id in selected]
        output = args.output.absolute()
        temp_parent = Path('/tmp').resolve(strict=True)
        if output.is_relative_to(bundle) or temp_parent.is_relative_to(output) or temp_parent.is_relative_to(bundle):
            raise ValueError('choose separate metadata, image output and temporary roots')
        print(f'{len(photos)} pinned Commons originals (up to {sum(photo.bytes for photo in photos):,} bytes)')
        return retrieve(photos, output, temp_parent=temp_parent, browser=bundle if args.with_browser else None)
    except (ValueError, OSError, ImportError) as exc:
        print(f'Download not completed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
