import io
import unittest

from PIL import Image
from PIL.ImageDraw import ImageDraw
from unittest.mock import patch

from stock_value_png import _logo, render


class StockValuePngTests(unittest.TestCase):
    def test_official_logo_fallback_is_transparent(self):
        for config in ({}, {"logo_data": "not base64"}, {"logo_data": "svg", "logo_mime": "image/svg+xml"}):
            logo = _logo(config)
            self.assertEqual(logo.mode, "RGBA")
            self.assertEqual(logo.getextrema()[-1], (0, 255))

    def test_preview_geometry_and_values_are_preserved(self):
        rows = [("EP", "R$ 236.458,88", "R$ 320.921,31")] * 7
        totals = ("R$ 36.841.077,90", "R$ 31.302.730,54")
        drawn = []
        original = ImageDraw.text

        def record(self, xy, text, *args, **kwargs):
            drawn.append((text, xy, kwargs.get("anchor")))
            return original(self, xy, text, *args, **kwargs)

        with patch.object(ImageDraw, "text", record):
            data = render("OUTUBRO 2026", "NOVEMBRO 2026", rows, totals, {})
        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual((img.format, img.size), ("PNG", (1200, 640)))
            self.assertEqual(img.getpixel((196, 69)), (255, 255, 255))
            self.assertEqual(img.getpixel((1000, 584)), (255, 231, 160))
        self.assertIn(("VALOR EM ESTOQUE", (600, 69), "mm"), drawn)
        self.assertIn(("OUTUBRO 2026", (438, 142), "mm"), drawn)
        self.assertIn((totals[0], (662, 584), "rm"), drawn)
        self.assertIn((totals[1], (1142, 584), "rm"), drawn)

    def test_no_previous_month_keeps_missing_amount(self):
        data = render("ESTOQUE INICIAL", "JANEIRO 2027", [("MP", "—", "R$ 12,00")], ("—", "R$ 12,00"), {})
        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual(img.size, (1200, 316))
