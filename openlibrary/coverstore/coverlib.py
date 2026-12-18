"""Cover management."""

import datetime as dt
import os
import re
from io import BytesIO
from logging import getLogger
from typing import TYPE_CHECKING

import web
from PIL import Image, ImageOps

from openlibrary.coverstore import config, db
from openlibrary.coverstore.utils import random_string, rm_f

if TYPE_CHECKING:
    from openlibrary.coverstore.code import PartialCoverDetails

logger = getLogger("openlibrary.coverstore.coverlib")

__all__ = ["read_file", "read_image", "save_image"]

# An olid becomes part of an on-disk file path (see make_path_prefix), so it must
# be a bare identifier. Anything containing a path separator, "..", ":" or other
# non-identifier character could escape the covers directory and write arbitrary
# files; reject it before it reaches the filesystem.
_SAFE_OLID_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")


def _check_olid(olid):
    if not isinstance(olid, str) or not _SAFE_OLID_RE.match(olid):
        raise ValueError(f"Invalid olid: {olid!r}")


def save_image(data, category, olid, author=None, ip=None, source_url=None):
    """Save the provided image data, creates thumbnails and adds an entry in the database.

    ValueError is raised if the provided data is not a valid image or if olid is
    not a safe identifier.
    """
    _check_olid(olid)
    prefix = make_path_prefix(olid)

    img = write_image(data, prefix)
    if img is None:
        raise ValueError("Bad Image")

    d = web.storage(
        {
            "category": category,
            "olid": olid,
            "author": author,
            "source_url": source_url,
        }
    )
    d["width"], d["height"] = img.size

    filename = prefix + ".jpg"
    d["ip"] = ip
    d["filename"] = filename
    d["filename_s"] = prefix + "-S.jpg"
    d["filename_m"] = prefix + "-M.jpg"
    d["filename_l"] = prefix + "-L.jpg"
    d.id = db.new(**d)
    return d


def make_path_prefix(olid, date=None):
    """Makes a file prefix for storing an image."""
    date = date or dt.datetime.now(dt.UTC).date()
    return "%04d/%02d/%02d/%s-%s" % (
        date.year,
        date.month,
        date.day,
        olid,
        random_string(5),
    )


def write_image(data: bytes, prefix: str) -> Image.Image | None:
    path_prefix = find_image_path(prefix)
    dirname = os.path.dirname(path_prefix)
    if not os.path.exists(dirname):
        os.makedirs(dirname)
    try:
        # save original image
        with open(path_prefix + ".jpg", "wb") as f:
            f.write(data)

        img = Image.open(BytesIO(data))
        # Pillow only warns up to twice its pixel limit, and a tiny file that size still takes hundreds of megabytes to decode.
        if img.width * img.height > Image.MAX_IMAGE_PIXELS:
            raise Image.DecompressionBombError("Image has too many pixels")

        try:
            # If the image EXIF contains a rotation, apply it so we get the correctly
            # oriented image
            ImageOps.exif_transpose(img, in_place=True)
        except (AttributeError, KeyError, OSError, ValueError) as e:
            logger.warning(f"Failed to apply EXIF orientation: {e}")

        if img.mode != "RGB":
            img = img.convert("RGB")  # type: ignore[assignment]

        for name, size in config.image_sizes.items():
            path = f"{path_prefix}-{name}.jpg"
            resize_image(img, size).save(path, quality=90)
        return img
    except OSError, Image.DecompressionBombError:
        logger.exception("write_image() failed")

        # cleanup
        rm_f(path_prefix + ".jpg")
        rm_f(path_prefix + "-S.jpg")
        rm_f(path_prefix + "-M.jpg")
        rm_f(path_prefix + "-L.jpg")

        return None


def resize_image(image, size):
    """Resizes image to specified size while making sure that aspect ratio is maintained."""
    # from PIL
    x, y = image.size
    if x > size[0]:
        y = max(y * size[0] // x, 1)
        x = size[0]
    if y > size[1]:
        x = max(x * size[1] // y, 1)
        y = size[1]
    size = x, y

    return image.resize(size, Image.LANCZOS)


def find_image_path(filename):
    if ":" in filename:
        return os.path.join(config.data_root, "items", filename.rsplit("_", 1)[0], filename)
    else:
        return os.path.join(config.data_root, "localdisk", filename)


def read_file(path):
    if ":" in path:
        path, offset, size = path.rsplit(":", 2)
        with open(path, "rb") as f:
            f.seek(int(offset))
            return f.read(int(size))
    with open(path, "rb") as f:
        return f.read()


def read_image(d: PartialCoverDetails | db.CoverDbDetails, size):
    if size:
        filename = d["filename_" + size.lower()] or d.filename + f"-{size.upper()}.jpg"
    else:
        filename = d.filename
    path = find_image_path(filename)
    return read_file(path)
