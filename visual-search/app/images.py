import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Settings


class InvalidImage(ValueError):
    pass


@dataclass(frozen=True)
class PreparedImage:
    data: bytes
    mime: str
    width: int
    height: int


def prepare_image(data: bytes, declared_type: str, settings: Settings) -> PreparedImage:
    allowed = {'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WEBP'}
    if declared_type not in allowed:
        raise InvalidImage('Поддерживаются только JPEG, PNG и WEBP.')
    if not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        raise InvalidImage('Файл пуст или превышает допустимый размер.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format != allowed[declared_type]:
                    raise InvalidImage('Содержимое файла не соответствует указанному формату.')
                if original.width * original.height > settings.max_image_pixels:
                    raise InvalidImage('Слишком большое разрешение изображения.')
                if getattr(original, 'n_frames', 1) != 1:
                    raise InvalidImage('Загрузите неподвижное изображение, а не анимацию.')
                original.verify()
            with Image.open(io.BytesIO(data)) as original:
                image = ImageOps.exif_transpose(original)
                image.thumbnail((settings.max_image_edge, settings.max_image_edge))
                if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                    rgba = image.convert('RGBA')
                    background = Image.new('RGBA', rgba.size, 'white')
                    image = Image.alpha_composite(background, rgba).convert('RGB')
                else:
                    image = image.convert('RGB')
                # Re-encode without EXIF/GPS, and stay below reverse search base64 limit.
                output = io.BytesIO()
                image.save(output, format='JPEG', quality=90, optimize=True)
                while len(output.getvalue()) > 2_250_000:
                    image.thumbnail((int(image.width * .8), int(image.height * .8)))
                    output = io.BytesIO()
                    image.save(output, format='JPEG', quality=85, optimize=True)
                return PreparedImage(output.getvalue(), 'image/jpeg', image.width, image.height)
    except InvalidImage:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise InvalidImage('Не удалось прочитать изображение. Проверьте файл.') from exc
