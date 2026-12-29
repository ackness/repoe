"""Offline unit tests for RePoE.native.art (DDS unwrap, flask compose, UIImages1, WebP atlas packing)."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import struct
import unittest

import brotli
from PIL import Image

from RePoE.native import art


def _make_uncompressed_dds(rgba_img: Image.Image) -> bytes:
    """Create a valid minimal uncompressed 32-bit RGBA DDS buffer that Pillow decodes."""
    w, h = rgba_img.size
    pixels = rgba_img.convert("RGBA").tobytes("raw", "BGRA")
    # DDS header: 4-byte magic + 124-byte DDS_HEADER
    # flags: CAPS | HEIGHT | WIDTH | PIXELFORMAT (0x1 | 0x2 | 0x4 | 0x1000 = 0x1007)
    header = bytearray(128)
    header[0:4] = b"DDS "
    struct.pack_into("<IIIIIII", header, 4, 124, 0x1007, h, w, w * 4, 0, 1)
    # DDS_PIXELFORMAT at offset 76: size=32, flags=DDPF_RGB|DDPF_ALPHAPIXELS (0x41), fourCC=0, bitcount=32, masks BGRA
    struct.pack_into(
        "<IIIIIIII",
        header,
        76,
        32,
        0x41,
        0,
        32,
        0x00FF0000,
        0x0000FF00,
        0x000000FF,
        0xFF000000,
    )
    # caps = DDSCAPS_TEXTURE (0x1000) at offset 108
    struct.pack_into("<I", header, 108, 0x1000)
    return bytes(header) + pixels


class NativeArtTests(unittest.TestCase):
    def test_normalize_icon_key_strips_prefix_and_extension(self):
        self.assertEqual(
            art.normalize_icon_key("normalActive:Art\\2DArt\\SkillIcons\\Passives\\Damage.PNG"),
            "art/2dart/skillicons/passives/damage",
        )
        self.assertEqual(
            art.normalize_icon_key("Art/2DArt/SkillIcons/passives/plusattribute.dds"),
            "art/2dart/skillicons/passives/plusattribute",
        )

    def test_parse_ui_images_utf16(self):
        text = (
            '\ufeff"Art/2DArt/UIImages/InGame/4K/ItemsHeaderRareLeft" '
            '"Art/Textures/Interface/2D/Header.dds" 0 0 95 118\r\n'
            '"Art/2DArt/UIImages/InGame/ItemsSeparatorRare" '
            '"Art/Textures/Interface/2D/Sep.dds" 2 4 100 16\r\n'
        )
        parsed = art.parse_ui_images(text.encode("utf-16-le"))
        self.assertEqual(
            parsed["art/2dart/uiimages/ingame/4k/itemsheaderrareleft"],
            ("Art/Textures/Interface/2D/Header.dds", 0, 0, 95, 118),
        )
        self.assertEqual(
            parsed["art/2dart/uiimages/ingame/itemsseparatorrare"],
            ("Art/Textures/Interface/2D/Sep.dds", 2, 4, 100, 16),
        )

    def test_extract_dds_raw_brotli_and_redirect(self):
        img = Image.new("RGBA", (4, 4), (200, 100, 50, 255))
        dds = _make_uncompressed_dds(img)

        self.assertEqual(art.extract_dds_bytes(dds), dds)

        compressed = struct.pack("<I", len(dds)) + brotli.compress(dds)
        self.assertEqual(art.extract_dds_bytes(compressed), dds)

        redirect = b"*Art/2DItems/Target.dds\x00"
        resolved = art.extract_dds_bytes(redirect, lambda p: compressed if p == "Art/2DItems/Target.dds" else None)
        self.assertEqual(resolved, dds)

    def test_compose_flask_three_panel(self):
        canvas = Image.new("RGBA", (12, 4), (0, 0, 0, 0))
        # Left (top overlay): semi-transparent red; middle (base): opaque green; right: opaque blue on row 0
        for y in range(4):
            for x in range(4):
                canvas.putpixel((x, y), (200, 0, 0, 128))
                canvas.putpixel((x + 4, y), (0, 255, 0, 255))
                if y == 0:
                    canvas.putpixel((x + 8, y), (0, 0, 255, 255))
        out = art.compose_flask(canvas)
        self.assertEqual(out.size, (4, 4))
        # Row 0: left (50% red) over right (100% blue) over middle (100% green) -> blended red+blue, green=0
        r, g, b, a = out.getpixel((0, 0))
        self.assertGreater(r, 80)
        self.assertEqual(g, 0)
        self.assertGreater(b, 80)
        self.assertEqual(a, 255)
        # Row 1: right is transparent -> left (50% red) over middle (100% green) -> blended red+green, blue=0
        r1, g1, b1, a1 = out.getpixel((0, 1))
        self.assertGreater(r1, 80)
        self.assertGreater(g1, 80)
        self.assertEqual(b1, 0)
        self.assertEqual(a1, 255)

    def test_decode_dds_crop_and_thumbnail(self):
        img = Image.new("RGBA", (16, 16), (10, 20, 30, 255))
        dds = _make_uncompressed_dds(img)
        decoded = art.decode_dds_image(dds, crop_box=(2, 2, 11, 11), max_size=(5, 5))
        self.assertEqual(decoded.size, (5, 5))

    def test_decode_sprites_preserves_shared_textures_and_error_order(self):
        dds = _make_uncompressed_dds(Image.new("RGBA", (16, 16), (40, 60, 90, 255)))
        raw = {
            "atlas": struct.pack("<I", len(dds)) + brotli.compress(dds),
            "redirect": b"*atlas",
            "bad": b"DDS ",
            "short": b"x",
        }
        targets = {
            "a": art.SpriteSource("bad"),
            "b": art.SpriteSource("atlas", crop_box=(20, 20, 25, 25), max_size=(4, 4)),
            "c": art.SpriteSource("short"),
            "d": art.SpriteSource("redirect", max_size=(8, 8)),
            "e": art.SpriteSource("bad"),
            "f": art.SpriteSource("atlas", crop_box=(8, 8, 15, 15)),
            "g": art.SpriteSource("missing"),
        }
        for workers in (1, 4):
            errors = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                images = art.decode_sprites(pool, raw, targets, errors, prefix="ui:")
            self.assertEqual([(k, v.size) for k, v in images.items()], [("b", (4, 4)), ("d", (8, 8)), ("f", (8, 8))])
            self.assertEqual(images["d"].tobytes(), images["f"].tobytes())
            self.assertEqual(
                errors,
                [
                    "ui:a: cannot identify DDS image",
                    "ui:c: Truncated compressed DDS payload",
                    "ui:e: cannot identify DDS image",
                ],
            )

    def test_pack_sprite_sheets_deterministic_and_non_overlapping(self):
        images = {
            "a": Image.new("RGBA", (64, 96), (255, 0, 0, 255)),
            "b": Image.new("RGBA", (64, 64), (0, 255, 0, 255)),
            "c": Image.new("RGBA", (128, 64), (0, 0, 255, 255)),
        }
        sheets1, frames1 = art.pack_sprite_sheets(images, sheet_prefix="items", max_dim=160, padding=2)
        with ThreadPoolExecutor(max_workers=4) as pool:
            sheets2, frames2 = art.pack_sprite_sheets(
                dict(reversed(images.items())), sheet_prefix="items", max_dim=160, padding=2, pool=pool
            )
        self.assertEqual(list(frames1.items()), list(frames2.items()))
        self.assertEqual(list(sheets1.items()), list(sheets2.items()))
        self.assertGreaterEqual(len(sheets1), 2)
        for sheet_id, (webp_bytes, w, h) in sheets1.items():
            with Image.open(BytesIO(webp_bytes)) as opened:
                self.assertEqual(opened.size, (w, h))
        # Verify frames sit inside their declared sheet bounds
        for key, f in frames1.items():
            _, sw, sh = sheets1[f["sheet"]]
            self.assertGreaterEqual(f["x"], 0)
            self.assertGreaterEqual(f["y"], 0)
            self.assertLessEqual(f["x"] + f["w"], sw)
            self.assertLessEqual(f["y"] + f["h"], sh)

    def test_parse_official_tree_atlas(self):
        sample = {
            "frames": {
                "frame:KeystoneFrameAllocated": {"frame": {"x": 10, "y": 20, "w": 80, "h": 80}},
                "frame:NotableFrameAllocated": {"frame": {"x": 100, "y": 20, "w": 60, "h": 60}},
            }
        }
        parsed = art.parse_official_tree_atlas("tree-frames", sample, key_transform=lambda k: k.split(":", 1)[1])
        self.assertEqual(
            parsed["KeystoneFrameAllocated"],
            {"sheet": "tree-frames", "x": 10, "y": 20, "w": 80, "h": 80},
        )

    def test_decode_visual_tables_supports_1_0_1_passive_jewel_art_56b_layout(self):
        magic = b"\xbb" * 8
        null_ref = (0xFEFEFEFEFEFEFEFE, 0xFEFEFEFEFEFEFEFE)

        def build_dat(strings_per_row: list[tuple[int, tuple[str, ...]]]) -> bytes:
            data = bytearray(magic)
            rows_buf = bytearray()
            for base_row, strings in strings_per_row:
                offsets = []
                for s in strings:
                    offsets.append(len(data))
                    data.extend(s.encode("utf-16-le") + b"\x00\x00\x00\x00")
                rows_buf.extend(struct.pack("<QQ", base_row, 0))
                rows_buf.extend(struct.pack("<QQ", offsets[0], offsets[1]))
                rows_buf.extend(struct.pack("<QQ", *null_ref))
                if len(offsets) > 2:
                    rows_buf.extend(struct.pack("<Q", offsets[2]))
            return struct.pack("<I", len(strings_per_row)) + bytes(rows_buf) + bytes(data)

        raw_48 = build_dat([(626, ("Art/Ruby", "Art/RubyLarge"))])
        rows_48 = art.decode_visual_tables({"PassiveJewelArt": raw_48})["PassiveJewelArt"]
        self.assertEqual(len(rows_48), 1)
        self.assertEqual(rows_48[0]["values"]["BaseItemTypesKey"], 626)
        self.assertEqual(rows_48[0]["values"]["SocketedImage"], "Art/Ruby")

        raw_56 = build_dat([(626, ("Art/Ruby", "Art/RubyLarge", "Art/JewelSocketFilledRed"))])
        rows_56 = art.decode_visual_tables({"PassiveJewelArt": raw_56})["PassiveJewelArt"]
        self.assertEqual(len(rows_56), 1)
        self.assertEqual(rows_56[0]["values"]["BaseItemTypesKey"], 626)
        self.assertEqual(rows_56[0]["values"]["SocketedImage"], "Art/Ruby")
        self.assertEqual(rows_56[0]["values"]["SocketedImageFilled"], "Art/JewelSocketFilledRed")

        # Unexpected 64-byte row width must still fail strictly.
        raw_64 = struct.pack("<I", 1) + (b"\x00" * 64) + magic
        with self.assertRaisesRegex(ValueError, "exact physical row width/framing mismatch"):
            art.decode_visual_tables({"PassiveJewelArt": raw_64})


if __name__ == "__main__":
    unittest.main()
