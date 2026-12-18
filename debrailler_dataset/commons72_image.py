"""Verify the independently selected source frame and emit one pristine lossless WebP."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
import warnings

from PIL import Image, ImageCms, ImageOps, JpegImagePlugin, MpoImagePlugin, __version__
from . import download as base
from .materialize_photo import ROTATE
from .download_optional import MAX_PIXELS

FRAME_KEYS = {
    'container', 'frame_count', 'frame_index', 'width', 'height', 'orientation',
    'rgb_sha256', 'reference_sha256', 'binding_review_sha256',
}
MAX_FRAMES = 16

# Exact original digest -> primary EOI, MP-indexed thumbnail start, EOF,
# SHA-256 of the intervening bytes, and decoded primary RGB SHA-256.
# Keep this exception out of the generic JPEG/MPF parsing rules.
REVIEWED_LAYOUTS = {
    '80bc941927109ed83f30e43554240dad6e696ba1e92659c4d72df1c15ba32275': (
        2420277, 2420736, 3317229,
        '1ca82b8acf1ec6e3c4694b9a943eaee3bb8f2f89fa84ea5d2f6d76d52c32007b',
        '6d5e3031a30f36b3a83e13178235ffed50452d334a4e2d7ea2486a5a7d8c7ee7',
    ),
}


class ContainerMismatch(ValueError):
    pass


def valid(condition):
    if not condition:
        raise ValueError('invalid or unreviewed frame binding')


def check_frame(frame, reference, mime):
    """The editor pins the exact review receipt separately from both raster and raw hashes."""
    valid(type(frame) is dict)
    stale = frame.get('container') == 'JPEG_STALE_MPF'
    binding = frame.get('binding')
    if binding == 'sole_original_still':
        keys = FRAME_KEYS - {'rgb_sha256'} | {'binding'}
        valid(frame['container'] in ('JPEG', 'PNG'))
    elif binding == 'exact_historical_mpo_primary':
        keys = FRAME_KEYS - {'rgb_sha256'} | {'binding', 'auxiliary_size'}
        valid(frame['container'] == 'MPO' and frame['frame_count'] == 2 and frame['frame_index'] == 0)
    else:
        keys = FRAME_KEYS | {'declared_frames', 'primary_end'} if stale else FRAME_KEYS
    valid(set(frame) == keys)
    count = base.integer(frame['frame_count'], minimum=1, maximum=MAX_FRAMES)
    base.integer(frame['frame_index'], minimum=0, maximum=count - 1)
    if stale:
        valid(count == 1 and mime == 'image/jpeg')
        base.integer(frame['declared_frames'], minimum=2, maximum=MAX_FRAMES)
        base.integer(frame['primary_end'], minimum=1, maximum=base.MAX_SOURCE)
    expected = 'MPO' if count > 1 else ('JPEG_STALE_MPF' if stale else 'JPEG')
    valid((mime == 'image/jpeg' and frame['container'] == expected) or
          (mime == 'image/png' and frame['container'] == 'PNG' and count == 1))
    for k in ('reference_sha256', 'binding_review_sha256'):
        base.pinned(frame[k], 64)
    valid(frame['reference_sha256'] == reference['sha256'])
    if binding is None:
        base.pinned(frame['rgb_sha256'], 64)
    valid(frame['binding_review_sha256'] not in (frame['reference_sha256'], frame.get('rgb_sha256')))
    orientation = frame['orientation']
    if binding != 'sole_original_still' or orientation != 'source_exif':
        base.integer(orientation, minimum=1, maximum=8)
    if binding == 'exact_historical_mpo_primary':
        aux = frame['auxiliary_size']
        valid(type(aux) is list and len(aux) == 2)
        for key, dim in zip(('width', 'height'), aux):
            base.integer(dim, minimum=1, maximum=frame[key] - 1)
    width, height = (base.integer(frame[k], minimum=1, maximum=16383) for k in ('width', 'height'))
    valid(width * height <= MAX_PIXELS)
    # MediaWiki reports display dimensions for a single still.
    if (binding != 'sole_original_still' and orientation >= 5) != (reference['manual_rotation_ccw'] in (90, 270)):
        width, height = height, width
    valid((width, height) == (reference['width'], reference['height']))


def jpeg_end(data, start):
    """Find the true EOI, skipping length-delimited sections including EXIF thumbnails."""
    valid(data.startswith(b'\xff\xd8', start))
    pos, scans, mpf, entropy = start + 2, 0, None, False
    while pos < len(data):
        if entropy:
            pos = data.find(b'\xff', pos)
            valid(pos >= 0)
        valid(data[pos] == 255)
        while pos < len(data) and data[pos] == 255:
            pos += 1
        valid(pos < len(data))
        marker = data[pos]
        pos += 1
        if entropy and (marker == 0 or 0xd0 <= marker <= 0xd7):
            continue
        if marker == 0xd9:
            valid(scans > 0)
            return pos, mpf
        valid(marker not in (0x00, 0x01, 0xd8) and not 0xd0 <= marker <= 0xd7)
        size = int.from_bytes(data[pos:pos + 2], 'big')
        valid(2 <= size <= len(data) - pos)
        if marker == 0xe2 and data.startswith(b'MPF\x00', pos + 2):
            valid(mpf is None and size >= 10)
            mpf = pos + 6
        entropy = marker == 0xda
        scans += int(entropy)
        pos += size
    raise ValueError('incomplete JPEG')


def jpeg_frame(data, frame):
    end, mpf = jpeg_end(data, 0)
    if frame['container'] == 'JPEG':
        valid(mpf is None and end == len(data))
        return data
    valid(mpf is not None and frame['container'] in ('MPO', 'JPEG_STALE_MPF'))
    # Pillow's generic JPEG opener may flatten an MPF with an HDR gain map.
    # Require the explicit MP index, exact physical extents and pinned frame count.
    with MpoImagePlugin.MpoImageFile(BytesIO(data)) as container:
        entries = container.mpinfo[0xb002]
        if frame['container'] == 'JPEG_STALE_MPF':
            # A separate, source-pinned exception for a standalone JPEG with a
            # stale camera index. No trailing bytes and no readable auxiliary range.
            valid(end == len(data) == frame['primary_end'] and frame['frame_index'] == 0)
            valid(container.n_frames == len(entries) == frame['declared_frames'])
            valid(entries[0]['DataOffset'] == 0)
            for entry in entries[1:]:
                valid(entry['DataOffset'] > 0 and entry['Size'] > 0 and
                      mpf + entry['DataOffset'] + entry['Size'] > end)
            return data
        valid(container.n_frames == len(entries) == frame['frame_count'])
        layout = REVIEWED_LAYOUTS.get(frame['reference_sha256'])
        if layout:
            primary_end, thumbnail_start, total, gap_pin, _ = layout
            valid(frame.get('binding') == 'exact_historical_mpo_primary'
                  and frame['frame_index'] == 0 and len(entries) == 2
                  and hashlib.sha256(data).hexdigest() == frame['reference_sha256'])
            valid(end == primary_end < thumbnail_start < total == len(data))
            valid(mpf + entries[1]['DataOffset'] == thumbnail_start)
            valid(hashlib.sha256(data[primary_end:thumbnail_start]).hexdigest() == gap_pin)
        position, selected = 0, None
        for index, entry in enumerate(entries):
            if index == 1 and layout:
                # The exact approved gap belongs to neither frame. Never decode it.
                position = thumbnail_start
            offset = entry['DataOffset']
            valid(type(offset) is int and (offset == 0 if index == 0 else mpf + offset == position))
            if index:
                end, _ = jpeg_end(data, position)
            valid(end - position == entry['Size'])
            if frame.get('binding') == 'exact_historical_mpo_primary':
                if index == 0:
                    valid(entry['Attribute']['MPType'] == 'Baseline MP Primary Image')
                else:
                    valid(entry['Attribute']['MPType'].startswith('Large Thumbnail'))
                    with JpegImagePlugin.JpegImageFile(BytesIO(data[position:end])) as aux:
                        valid(list(aux.size) == frame['auxiliary_size'])
            if index == frame['frame_index']:
                selected = data[position:end]
            position = end
        valid(position == len(data) and selected is not None)
        return selected


def png_frame(data):
    valid(data.startswith(b'\x89PNG\r\n\x1a\n'))
    pos = 8
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos:pos + 4], 'big')
        kind = data[pos + 4:pos + 8]
        valid(kind not in (b'acTL', b'fcTL', b'fdAT'))
        pos += 12 + size
        if kind == b'IEND':
            valid(size == 0 and pos == len(data))
            with Image.open(BytesIO(data), formats=('PNG',)) as image:
                image.verify()
            return Image.open(BytesIO(data), formats=('PNG',))
    raise ValueError('incomplete PNG')


def rgb_pin(image):
    digest = hashlib.sha256()
    for top in range(0, image.height, 128):
        digest.update(image.crop((0, top, image.width, min(image.height, top + 128))).tobytes())
    return digest.hexdigest()


def render(row, raw: Path, output: Path):
    if __version__ != '13.0.0':
        raise ValueError('use the reviewed Pillow build')
    frame = row['review']['frame']
    source, ref = row['source'], row['reference']
    check_frame(frame, ref, source['mime'])
    with base.regular_input(raw) as stream:
        data = stream.read(source['bytes'] + 1)
    valid(len(data) == source['bytes'] and
          hashlib.sha1(data, usedforsecurity=False).hexdigest() == source['sha1'] and
          hashlib.sha256(data).hexdigest() == row['review']['original_sha256'])
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        # Open the selected JPEG in isolation. No inherited EXIF, ICC or other state
        # from a different MP frame and no frame-selection fallback.
        try:
            opened = (png_frame(data) if frame['container'] == 'PNG' else
                      JpegImagePlugin.JpegImageFile(BytesIO(jpeg_frame(data, frame))))
        except Exception as exc:
            raise ContainerMismatch('unrecognized or changed frame boundaries') from exc
        with opened as image:
            valid(getattr(image, 'n_frames', 1) == 1 and image.width * image.height <= MAX_PIXELS)
            if frame.get('binding') != 'sole_original_still':
                valid(image.size == (frame['width'], frame['height']))
            valid(image.mode in ('RGB', 'L', 'RGBA', 'P', 'LA', '1'))
            image.load()
            orientation = image.getexif().get(274, 1)
            valid(type(orientation) is int and orientation in range(1, 9)
                  and frame['orientation'] in (orientation, 'source_exif'))
            if 'rgb_sha256' in frame:
                valid(rgb_pin(image.convert('RGB')) == frame['rgb_sha256'])
            elif frame['binding'] == 'exact_historical_mpo_primary':
                valid(frame['reference_sha256'] == row['review']['original_sha256'])
                layout = REVIEWED_LAYOUTS.get(frame['reference_sha256'])
                if layout:
                    valid(rgb_pin(image.convert('RGB')) == layout[4])
            upright = ImageOps.exif_transpose(image)
            if frame.get('binding') == 'sole_original_still':
                valid(upright.size == (frame['width'], frame['height']))
            if ref['manual_rotation_ccw']:
                upright = upright.transpose(ROTATE[ref['manual_rotation_ccw']])
            valid(upright.size == (ref['width'], ref['height']))
            rgb = upright.convert('RGB')
            profile = image.info.get('icc_profile')
            if profile:
                rgb = ImageCms.profileToProfile(rgb, ImageCms.ImageCmsProfile(BytesIO(profile)),
                                                ImageCms.createProfile('sRGB'), outputMode='RGB')
            if frame['container'] == 'PNG':
                clean = Image.new('RGB', upright.size, '#ffffff')
                clean.paste(rgb, mask=upright.convert('RGBA').getchannel('A'))
            else:
                clean = Image.frombytes('RGB', rgb.size, rgb.tobytes())
    # The source bitstream and image info never reach the encoder.
    clean.save(output, 'WEBP', lossless=True, method=2, exact=True)
    with base.regular_input(output) as stream:
        head = stream.read(20)
        payload = int.from_bytes(head[16:20], 'little')
        valid(head[12:16] == b'VP8L' and output.stat().st_size == 20 + payload + payload % 2)
        stream.seek(0)
        pin = base.file_sha(stream)
    base.check_webp(output, pin, clean.size)
    with Image.open(output, formats=('WEBP',)) as saved:
        valid(saved.mode == 'RGB' and saved.n_frames == 1 and saved.size == clean.size
              and rgb_pin(saved) == rgb_pin(clean))
    return pin, orientation
