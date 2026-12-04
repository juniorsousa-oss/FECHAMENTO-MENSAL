"""Renderização da exportação Valor em Estoque no padrão visual SETTA."""
import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from setta_excel import CHARCOAL, YELLOW

_LOGO = Path(__file__).resolve().parent / "assets" / "setta-logo-oficial.png"
_BORDER = "#DDE1E5"
_DARK = "#" + CHARCOAL
_YELLOW = "#" + YELLOW


def _font(size, bold):
    for name in (
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "LiberationSans-Bold.ttf" if bold else "LiberationSans-Regular.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _logo(config):
    raw = config.get("logo_data")
    if raw and "svg" not in str(config.get("logo_mime") or "").lower():
        try:
            with Image.open(io.BytesIO(base64.b64decode(raw, validate=True))) as asset:
                if asset.width * asset.height <= 16_000_000:
                    logo = asset.convert("RGBA")
                    if logo.getbbox():
                        return logo
        except (ValueError, OSError, Image.DecompressionBombError):
            pass
    with Image.open(_LOGO) as asset:
        return asset.convert("RGBA")


def render(previous_label, selected_label, rows, totals, config):
    """Renderiza textos já formatados; não recalcula nem reordena dados."""
    rows = list(rows)
    total_y = 171 + 54 * len(rows)
    height = total_y + 91
    last_y = height - 23
    im = Image.new("RGB", (1200, height), "#F4F5F7")
    draw = ImageDraw.Draw(im)

    def put(x, y, value, size, bold=False, color=_DARK, anchor="lm", width=None):
        font = _font(size, bold)
        while width and size > 12 and draw.textlength(value, font=font) > width:
            size -= 1
            font = _font(size, bold)
        draw.text((x, y), value, font=font, fill=color, anchor=anchor)

    draw.rounded_rectangle((24, 22, 1176, last_y), radius=18, fill="white", outline=_BORDER)
    logo = _logo(config)
    logo.thumbnail((130, 48), Image.Resampling.LANCZOS)
    im.paste(logo, (50, 69 - logo.height // 2), logo)
    put(600, 69, "VALOR EM ESTOQUE", 33, True, anchor="mm")
    draw.rectangle((25, 109, 1175, 113), fill=_YELLOW)
    draw.rectangle((25, 114, 1175, 170), fill=_DARK)
    for x, text in ((128, "TIPO"), (438, previous_label), (915, selected_label)):
        put(x, 142, text, 20, True, "white", "mm", 360)

    for i, (code, initial, final) in enumerate(rows):
        y = 171 + i * 54
        if i % 2:
            draw.rectangle((25, y, 1175, y + 53), fill="#F5F6F7")
        draw.line((25, y + 53, 1175, y + 53), fill=_BORDER)
        put(128, y + 27, code, 22, True, anchor="mm", width=185)
        put(662, y + 27, initial, 23, color="#4D5259", anchor="rm", width=410)
        put(1142, y + 27, final, 23, anchor="rm", width=410)

    draw.rectangle((25, total_y, 1175, total_y + 3), fill=_YELLOW)
    draw.rounded_rectangle((25, total_y + 4, 1175, last_y - 1), radius=17, fill="#FFE7A0")
    draw.rectangle((25, total_y + 4, 1175, total_y + 22), fill="#FFE7A0")
    put(128, total_y + 35, "TOTAL", 23, True, anchor="mm")
    put(662, total_y + 35, totals[0], 25, True, anchor="rm", width=410)
    put(1142, total_y + 35, totals[1], 25, True, anchor="rm", width=410)

    result = io.BytesIO()
    im.save(result, format="PNG", optimize=True)
    return result.getvalue()
