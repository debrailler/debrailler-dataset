"""Rebuild reviewed Commons rasters from verified original JPEG files."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageCms, ImageOps

TRANSFORM = "commons-exif-rgb-webp-v1"
MAX_PIXELS = 65_000_000
ROTATE = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
          270: Image.Transpose.ROTATE_270}


def materialize_photo(source_path: Path, dest_path: Path, *, orientation: int,
                      manual_rotation_ccw: int, thumbnail_path: Path | None = None) -> None:
    """Apply pinned source EXIF then a reviewed counterclockwise quarter-turn.

    This reads only. The caller verifies the exact source SHA-1/SHA-256 and,
    after returning, the output hashes. No intermediate or copied metadata is
    written. The caller owns temporary output paths and atomic publication.
    """
    if type(orientation) is not int or orientation not in range(9):
        raise ValueError("unsupported source EXIF orientation")
    if type(manual_rotation_ccw) is not int or manual_rotation_ccw not in {0, *ROTATE}:
        raise ValueError("rotation must be 0, 90, 180, or 270 degrees CCW")
    with Image.open(source_path, formats=("JPEG",)) as original:
        if original.width * original.height > MAX_PIXELS or original.mode not in {"RGB", "L"}:
            raise ValueError("source image is too large or not a supported JPEG color mode")
        actual = original.getexif().get(274, 1)
        if type(actual) is not int or actual != orientation:
            raise ValueError("EXIF orientation differs from the verified original")
        icc = original.info.get("icc_profile")
        oriented = ImageOps.exif_transpose(original)
        if manual_rotation_ccw:
            oriented = oriented.transpose(ROTATE[manual_rotation_ccw])
        if icc:
            oriented = ImageCms.profileToProfile(oriented, ImageCms.ImageCmsProfile(BytesIO(icc)),
                                                  ImageCms.createProfile("sRGB"), outputMode="RGB")
        else:
            oriented = oriented.convert("RGB")
        clean = Image.frombytes("RGB", oriented.size, oriented.tobytes())
    clean.save(dest_path, "WEBP", lossless=True, method=2, exact=True)
    if thumbnail_path is not None:
        clean.thumbnail((320, 256), Image.Resampling.LANCZOS)
        clean.save(thumbnail_path, "WEBP", lossless=True, method=2, exact=True)
