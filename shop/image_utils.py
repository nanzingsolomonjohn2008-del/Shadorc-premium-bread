import io
import os
import warnings

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError


MAX_IMAGE_DIMENSION = 1000
MAX_IMAGE_PIXELS = 40_000_000
WEBP_QUALITY = 75


def optimize_uploaded_image(uploaded_file):
    source_file = uploaded_file.file
    source_file.seek(0)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source_file) as source:
                width, height = source.size
                if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                    raise ValidationError(
                        "Image dimensions are too large. Upload an image under 40 megapixels."
                    )
                source.load()
                image = ImageOps.exif_transpose(source)
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")
                image.thumbnail(
                    (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
                    Image.Resampling.LANCZOS,
                )
                output = io.BytesIO()
                image.save(
                    output,
                    format="WEBP",
                    quality=WEBP_QUALITY,
                    method=4,
                )
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        UnidentifiedImageError,
    ) as error:
        raise ValidationError(
            "Upload a valid image with dimensions under 40 megapixels."
        ) from error
    finally:
        source_file.seek(0)

    stem = os.path.splitext(os.path.basename(uploaded_file.name))[0]
    return ContentFile(output.getvalue(), name=f"{stem}.webp")


def optimize_image_field(instance, field_name, save_kwargs):
    image = getattr(instance, field_name)
    if not image or image._committed:
        return

    setattr(instance, field_name, optimize_uploaded_image(image))
    update_fields = save_kwargs.get("update_fields")
    if update_fields is not None:
        save_kwargs["update_fields"] = set(update_fields) | {field_name}
