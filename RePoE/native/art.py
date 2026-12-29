"""Offline visual metadata decoding, DDS/UI-image decoding, and WebP sprite atlas packing.

Pure native module (no HTTP or ``RePoE.release`` imports). Turns client DAT visual
tables, ``Art/UIImages1.txt``, raw PoE2 ``.dds`` payloads, and GGG official
``poe2-skilltree-export`` WebP sheets into compact, deterministic WebP sprite
atlases and a single ``repoe-art-manifest/v1`` JSON index.
"""

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import struct

import brotli
from PIL import Image, UnidentifiedImageError

from . import envelope, facts, schema_candidate

MANIFEST_SCHEMA = "repoe-art-manifest/v1"
ROOT = Path(__file__).resolve().parents[2]

# Item classes that are NOT build equipment, flasks, charms, jewels, runes, limbs, or coins.
NON_BUILD_ITEM_CLASSES = frozenset(
    {
        "Active Skill Gem",
        "ArchnemesisMod",
        "AtlasCurrency",
        "AtlasUpgradeItem",
        "Breachstone",
        "BrequelFruit",
        "ConventionTreasure",
        "Currency",
        "DelveSocketableCurrency",
        "DelveStackableSocketableCurrency",
        "DivinationCard",
        "Expedition2Logbooks",
        "ExpeditionArtifact",
        "ExpeditionLogbook",
        "GiftBox",
        "Gold",
        "HeistBlueprint",
        "HeistContract",
        "HeistEquipmentReward",
        "HeistEquipmentTool",
        "HeistEquipmentUtility",
        "HeistEquipmentWeapon",
        "HeistObjective",
        "HiddenItem",
        "HideoutDoodad",
        "Incubator",
        "IncubatorStackable",
        "IncursionItem",
        "InstanceLocalItem",
        "ItemisedSanctum",
        "LabyrinthItem",
        "LabyrinthMapItem",
        "LabyrinthTrinket",
        "Leaguestone",
        "Map",
        "MapFragment",
        "MemoryLine",
        "Meta Skill Gem",
        "MetamorphosisDNA",
        "Microtransaction",
        "MiscMapItem",
        "NecropolisPack",
        "Omen",
        "PantheonSoul",
        "PinnacleKey",
        "PinnacleKeyStackable",
        "PinnacleKey_OLD",
        "QuestItem",
        "Relic",
        "SanctumSpecialRelic",
        "SentinelDrone",
        "StackableCurrency",
        "Support Skill Gem",
        "Tablet",
        "TowerAugment",
        "TowerAugmentation",
        "TrialCoin",
        "UltimatumKey",
        "UncutReservationGem",
        "UncutReservationGemStackable",
        "UncutReservationGem_OLD",
        "UncutSkillGem",
        "UncutSkillGemStackable",
        "UncutSkillGem_OLD",
        "UncutSupportGem",
        "UncutSupportGemStackable",
        "UncutSupportGem_OLD",
        "UniqueFragment",
        "VaultKey",
        "Waystone",
    }
)

# PoE2 in-game tooltip/item-frame UI textures resolved via Art/UIImages1.txt.
# Each entry maps output UI key -> candidate virtual UIImage paths (4K preferred, 1080p fallback).
UI_FRAME_SPECS: dict[str, tuple[str, ...]] = {
    # Single-line headers (Normal / Magic / Gem)
    "header_normal_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderWhiteLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderWhiteLeft",
    ),
    "header_normal_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderWhiteMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderWhiteMiddle",
    ),
    "header_normal_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderWhiteRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderWhiteRight",
    ),
    "header_magic_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderMagicLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderMagicLeft",
    ),
    "header_magic_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderMagicMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderMagicMiddle",
    ),
    "header_magic_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderMagicRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderMagicRight",
    ),
    "header_gem_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderGemLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderGemLeft",
    ),
    "header_gem_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderGemMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderGemMiddle",
    ),
    "header_gem_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderGemRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderGemRight",
    ),
    # Double-line ornate headers (Rare / Unique / Relic-Foil / Double Normal / Double Magic)
    "header_normal_double_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleNormalLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleNormalLeft",
    ),
    "header_normal_double_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleNormalMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleNormalMiddle",
    ),
    "header_normal_double_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleNormalRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleNormalRight",
    ),
    "header_magic_double_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleMagicLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleMagicLeft",
    ),
    "header_magic_double_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleMagicMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleMagicMiddle",
    ),
    "header_magic_double_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderDoubleMagicRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderDoubleMagicRight",
    ),
    "header_rare_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderRareLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderRareLeft",
    ),
    "header_rare_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderRareMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderRareMiddle",
    ),
    "header_rare_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderRareRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderRareRight",
    ),
    "header_unique_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderUniqueLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderUniqueLeft",
    ),
    "header_unique_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderUniqueMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderUniqueMiddle",
    ),
    "header_unique_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderUniqueRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderUniqueRight",
    ),
    "header_relic_left": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderFoilLeft",
        "Art/2DArt/UIImages/InGame/ItemsHeaderFoilLeft",
    ),
    "header_relic_middle": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderFoilMiddle",
        "Art/2DArt/UIImages/InGame/ItemsHeaderFoilMiddle",
    ),
    "header_relic_right": (
        "Art/2DArt/UIImages/InGame/4K/ItemsHeaderFoilRight",
        "Art/2DArt/UIImages/InGame/ItemsHeaderFoilRight",
    ),
    # Separators
    "sep_normal": ("Art/2DArt/UIImages/InGame/4K/ItemsSeparatorWhite", "Art/2DArt/UIImages/InGame/ItemsSeparatorWhite"),
    "sep_magic": ("Art/2DArt/UIImages/InGame/4K/ItemsSeparatorMagic", "Art/2DArt/UIImages/InGame/ItemsSeparatorMagic"),
    "sep_rare": ("Art/2DArt/UIImages/InGame/4K/ItemsSeparatorRare", "Art/2DArt/UIImages/InGame/ItemsSeparatorRare"),
    "sep_unique": (
        "Art/2DArt/UIImages/InGame/4K/ItemsSeparatorUnique",
        "Art/2DArt/UIImages/InGame/ItemsSeparatorUnique",
    ),
    "sep_relic": ("Art/2DArt/UIImages/InGame/4K/ItemsSeparatorFoil", "Art/2DArt/UIImages/InGame/ItemsSeparatorFoil"),
    "sep_gem": ("Art/2DArt/UIImages/InGame/4K/ItemsSeparatorGem", "Art/2DArt/UIImages/InGame/ItemsSeparatorGem"),
    # Influence / special emblems
    "emblem_desecrated": (
        "Art/2DArt/UIImages/InGame/4K/VeiledItemSymbol",
        "Art/2DArt/UIImages/InGame/VeiledItemSymbol",
    ),
    "emblem_vaal": ("Art/2DArt/UIImages/InGame/4K/VaalItemIcon", "Art/2DArt/UIImages/InGame/VaalItemIcon"),
    "emblem_fractured": (
        "Art/2DArt/UIImages/InGame/4K/FracturedItemSymbol",
        "Art/2DArt/UIImages/InGame/FracturedItemSymbol",
    ),
    # Special mod row background
    "mod_bg_abyss": ("Art/2DArt/UIImages/InGame/SmartHover/HoverModBgAbyss",),
    # Rune sockets
    "rune_socket_filled": (
        "Art/2DArt/UIImages/InGame/4K/RuneSocketFilled",
        "Art/2DArt/UIImages/InGame/RuneSocketFilled",
    ),
    "rune_socket_special": (
        "Art/2DArt/UIImages/InGame/4K/RuneSocketFilledSpecial",
        "Art/2DArt/UIImages/InGame/RuneSocketFilledSpecial",
    ),
    "rune_socket_corrupted": (
        "Art/2DArt/UIImages/InGame/4K/CorruptedRuneSocketFilledSpecial",
        "Art/2DArt/UIImages/InGame/CorruptedRuneSocketFilledSpecial",
    ),
}

_UI_LINE_RE = re.compile(r'^"([^"]+)"\s+"([^"]+)"\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$')


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_icon_key(path: str) -> str:
    """Normalize a passive/skill icon path into a stable lowercase extensionless key."""
    text = path.strip()
    if ":" in text:
        text = text.split(":", 1)[1]
    text = text.replace("\\", "/").lower()
    for ext in (".dds", ".png", ".webp"):
        if text.endswith(ext):
            text = text[: -len(ext)]
            break
    return text


def parse_ui_images(raw_bytes: bytes) -> dict[str, tuple[str, int, int, int, int]]:
    """Parse PoE2 ``Art/UIImages1.txt`` (UTF-16LE) into ``{virtual_lower: (dds_path, x1, y1, x2, y2)}``."""
    text = raw_bytes.decode("utf-16-le", errors="replace").lstrip("\ufeff")
    entries: dict[str, tuple[str, int, int, int, int]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _UI_LINE_RE.match(line)
        if not match:
            continue
        virtual, source, x1, y1, x2, y2 = match.groups()
        key = virtual.replace("\\", "/").lower()
        entries.setdefault(key, (source.replace("\\", "/"), int(x1), int(y1), int(x2), int(y2)))
    return entries


def extract_dds_bytes(
    raw: bytes,
    fetch_redirect: Callable[[str], bytes | None] | None = None,
    *,
    max_hops: int = 4,
) -> bytes:
    """Unwrap a PoE2 ``.dds`` payload (raw ``DDS ``, ``*`` redirect, or 4B-LE-length + brotli)."""
    data = raw
    for _ in range(max_hops):
        if data[:4] == b"DDS ":
            return data
        if data[:1] == b"*":
            if fetch_redirect is None:
                raise ValueError("DDS payload is a redirect but no redirect resolver was provided")
            target = data[1:].split(b"\x00", 1)[0].decode("utf-8").strip().replace("\\", "/")
            next_data = fetch_redirect(target)
            if next_data is None:
                raise ValueError(f"DDS redirect target not found: {target}")
            data = next_data
            continue
        if len(data) < 5:
            raise ValueError("Truncated compressed DDS payload")
        expected_size = struct.unpack_from("<I", data, 0)[0]
        uncompressed = brotli.decompress(data[4:])
        if len(uncompressed) != expected_size:
            raise ValueError(f"DDS brotli size mismatch: got {len(uncompressed)}, expected {expected_size}")
        data = uncompressed
    raise ValueError("DDS redirect chain exceeded maximum hops")


def compose_flask(img: Image.Image) -> Image.Image:
    """Composite a PoE2 3-panel flask texture (empty / fill / overlay) into one RGBA image."""
    rgba = img.convert("RGBA")
    width, height = rgba.size
    third = width // 3
    if third <= 0 or width < 3:
        return rgba
    left = rgba.crop((0, 0, third, height))
    middle = rgba.crop((third, 0, third * 2, height))
    right = rgba.crop((third * 2, 0, third * 3, height))
    return Image.alpha_composite(middle, Image.alpha_composite(right, left))


def decode_dds_image(
    dds_bytes: bytes,
    *,
    composition: int = 0,
    crop_box: tuple[int, int, int, int] | None = None,
    max_size: tuple[int, int] | None = None,
) -> Image.Image:
    """Decode unwrapped DDS bytes into an RGBA PIL image with optional flask compose, crop, and downscale."""
    with Image.open(BytesIO(dds_bytes)) as opened:
        img = opened.convert("RGBA")
    return _render_sprite(img, composition, crop_box, max_size)


def _render_sprite(
    img: Image.Image,
    composition: int,
    crop_box: tuple[int, int, int, int] | None,
    max_size: tuple[int, int] | None,
    *,
    shared: bool = False,
) -> Image.Image:
    original = img
    if composition == 1:
        img = compose_flask(img)
    if crop_box is not None:
        x1, y1, x2, y2 = crop_box
        # UIImages1.txt stores inclusive end pixels; clamp defensively to image bounds.
        box = (
            max(0, min(x1, img.width)),
            max(0, min(y1, img.height)),
            max(0, min(x2 + 1, img.width)),
            max(0, min(y2 + 1, img.height)),
        )
        if box[2] > box[0] and box[3] > box[1]:
            img = img.crop(box)

    if max_size is not None and (img.width > max_size[0] or img.height > max_size[1]):
        # thumbnail mutates its input, including when an invalid crop falls back to the full texture.
        if shared and img is original:
            img = img.copy()
        img.thumbnail(max_size, Image.Resampling.LANCZOS)
    return img


@dataclass(frozen=True)
class SpriteSource:
    path: str
    composition: int = 0
    crop_box: tuple[int, int, int, int] | None = None
    max_size: tuple[int, int] | None = None


def decode_sprites(
    pool: ThreadPoolExecutor,
    raw_dds: Mapping[str, bytes],
    targets: Mapping[str, SpriteSource],
    errors: list[str],
    *,
    prefix: str = "",
) -> dict[str, Image.Image]:
    """Decode each texture once per batch and report failures in the caller's target order."""
    # Load Pillow's shared plugin registry before any workers open images.
    Image.init()
    by_path: dict[str, list[str]] = {}
    for key, source in targets.items():
        if source.path in raw_dds:
            by_path.setdefault(source.path, []).append(key)

    def decode(path):
        keys = by_path[path]
        try:
            dds = extract_dds_bytes(raw_dds[path], raw_dds.get)
            img = decode_dds_image(dds)
        except UnidentifiedImageError:
            # Pillow's message includes the process-specific BytesIO address.
            return dict.fromkeys(keys, "cannot identify DDS image")
        except Exception as exc:
            return dict.fromkeys(keys, str(exc))

        sprites = {}
        for key in keys:
            source = targets[key]
            try:
                sprites[key] = _render_sprite(
                    img, source.composition, source.crop_box, source.max_size, shared=len(keys) > 1
                )
            except Exception as exc:
                sprites[key] = str(exc)
        return sprites

    results = {}
    for sprites in pool.map(decode, by_path):
        results.update(sprites)
    images = {}
    for key in targets:
        result = results.get(key)
        if isinstance(result, str):
            errors.append(f"{prefix}{key}: {result}")
        elif result is not None:
            images[key] = result
    return images


def _decode_passive_jewel_art_1_0_1(raw: bytes, schema_doc: dict, base_table: dict) -> dict:
    """Decode PoE2 1.0.1+ PassiveJewelArt.datc64, which appended a 5th string column (56B rows).

    Keeps frozen upstream ``schema/poe2.json`` untouched while still running full
    ``validate_dat`` row-width, framing, and UTF-16 string pointer verification.
    """
    augmented_table = {
        **base_table,
        "columns": [
            *base_table["columns"],
            {
                "name": "SocketedImageFilled",
                "description": None,
                "array": False,
                "type": "string",
                "unique": False,
                "localized": False,
                "references": None,
                "until": None,
                "file": None,
                "files": None,
                "interval": False,
            },
        ],
    }
    augmented_doc = {
        **schema_doc,
        "tables": [augmented_table if t["name"] == "PassiveJewelArt" else t for t in schema_doc["tables"]],
    }
    _, aug_spec = schema_candidate._native_specification(json.dumps(augmented_doc).encode("utf-8"))
    return facts._decode_dat("PassiveJewelArt", raw, aug_spec, augmented_table)


def decode_visual_tables(raw_tables: Mapping[str, bytes], *, schema_root: Path = ROOT) -> dict[str, list[dict]]:
    """Decode ``ItemVisualIdentity``, ``PassiveJewelArt``, and ``PassiveJewelUniqueArt`` via native schema."""
    _, schema = schema_candidate._inputs(schema_root)
    _, spec = schema_candidate._native_specification(schema)
    schema_doc = envelope._decode(schema)
    schemas = {table["name"]: table for table in schema_doc["tables"]}
    decoded: dict[str, list[dict]] = {}
    for table_name in ("ItemVisualIdentity", "PassiveJewelArt", "PassiveJewelUniqueArt"):
        if table_name not in raw_tables:
            continue
        raw = raw_tables[table_name]
        try:
            result = facts._decode_dat(table_name, raw, spec, schemas[table_name])
        except ValueError as error:
            if (
                table_name == "PassiveJewelArt"
                and "exact physical row width/framing mismatch" in str(error)
                and len(schemas[table_name]["columns"]) == 4
            ):
                result = _decode_passive_jewel_art_1_0_1(raw, schema_doc, schemas[table_name])
            else:
                raise
        decoded[table_name] = result["rows"]
    return decoded


def encode_webp(img: Image.Image, *, quality: int = 86, lossless: bool = False, method: int = 4) -> bytes:
    """Encode an RGBA image to deterministic WebP bytes."""
    buf = BytesIO()
    img.save(buf, format="WEBP", quality=quality, lossless=lossless, method=method)
    return buf.getvalue()


def pack_sprite_sheets(
    named_images: Mapping[str, Image.Image],
    *,
    sheet_prefix: str,
    max_dim: int = 2048,
    padding: int = 2,
    quality: int = 86,
    lossless: bool = False,
    pool: ThreadPoolExecutor | None = None,
) -> tuple[dict[str, tuple[bytes, int, int]], dict[str, dict[str, int | str]]]:
    """Deterministically shelf-pack RGBA images into bounded WebP sprite sheets.

    Returns ``(sheets, frames)`` where:
    - ``sheets[sheet_id] = (webp_bytes, width, height)``
    - ``frames[key] = {"sheet": sheet_id, "x": x, "y": y, "w": w, "h": h}``
    """
    if not named_images:
        return {}, {}

    ordered = sorted(
        named_images.items(),
        key=lambda item: (-item[1].height, -item[1].width, item[0]),
    )
    pages: list[tuple[list[tuple[str, Image.Image, int, int]], int, int]] = []
    placements: list[tuple[str, Image.Image, int, int]] = []
    cur_x = padding
    cur_y = padding
    shelf_h = 0
    used_w = 0

    def flush_page():
        nonlocal placements, cur_x, cur_y, shelf_h, used_w
        if not placements:
            return
        page_w = max(used_w, 1)
        page_h = max(cur_y + shelf_h + padding, 1)
        pages.append((placements, page_w, page_h))
        placements = []
        cur_x = padding
        cur_y = padding
        shelf_h = 0
        used_w = 0

    for key, img in ordered:
        w, h = img.size
        if w + padding * 2 > max_dim or h + padding * 2 > max_dim:
            scaled = img.copy()
            scaled.thumbnail((max_dim - padding * 2, max_dim - padding * 2), Image.Resampling.LANCZOS)
            img = scaled
            w, h = img.size
        if cur_x + w + padding > max_dim:
            cur_y += shelf_h + padding
            cur_x = padding
            shelf_h = 0
        if cur_y + h + padding > max_dim:
            flush_page()
        placements.append((key, img, cur_x, cur_y))
        cur_x += w + padding
        shelf_h = max(shelf_h, h)
        used_w = max(used_w, cur_x)

    flush_page()

    def encode_page(indexed_page):
        idx, (page_items, page_w, page_h) = indexed_page
        sheet_id = sheet_prefix if len(pages) == 1 else f"{sheet_prefix}-{idx}"
        page_frames = {}
        canvas = Image.new("RGBA", (page_w, page_h), (0, 0, 0, 0))
        for key, img, x, y in page_items:
            canvas.paste(img, (x, y))
            page_frames[key] = {"sheet": sheet_id, "x": x, "y": y, "w": img.width, "h": img.height}
        webp = encode_webp(canvas, quality=quality, lossless=lossless)
        return sheet_id, (webp, page_w, page_h), page_frames

    sheets: dict[str, tuple[bytes, int, int]] = {}
    frames: dict[str, dict[str, int | str]] = {}
    Image.init()
    map_pages = pool.map if pool is not None else map
    for sheet_id, sheet, page_frames in map_pages(encode_page, enumerate(pages)):
        sheets[sheet_id] = sheet
        frames.update(page_frames)
    return sheets, frames


def parse_official_tree_atlas(
    sheet_id: str,
    atlas_json: Mapping,
    *,
    key_transform: Callable[[str], str] | None = None,
) -> dict[str, dict[str, int | str]]:
    """Convert a GGG TexturePacker-style ``assets/*.json`` into ``{key: {sheet, x, y, w, h}}``."""
    out: dict[str, dict[str, int | str]] = {}
    frames = atlas_json.get("frames", {})
    for raw_key in sorted(frames):
        frame = frames[raw_key]["frame"]
        key = key_transform(raw_key) if key_transform is not None else raw_key
        out.setdefault(
            key,
            {
                "sheet": sheet_id,
                "x": int(frame["x"]),
                "y": int(frame["y"]),
                "w": int(frame["w"]),
                "h": int(frame["h"]),
            },
        )
    return out


def encode_manifest(manifest: Mapping) -> bytes:
    """Serialize ``art-manifest.json`` deterministically."""
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
