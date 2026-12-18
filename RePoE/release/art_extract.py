"""Extract and pack derived PoE2 WebP sprite atlases for frontend consumption.

Produces ``repoe-art-<patch>.zip``, ``SHA256SUMS``, and ``art-summary.json``:
- Reuses GGG's pinned official ``poe2-skilltree-export`` WebP sprite sheets for
  passive tree icons, node frames, class/ascendancy backgrounds, and cluster
  patterns.
- Extracts and decodes client visual tables (``ItemVisualIdentity``,
  ``PassiveJewelArt``, ``PassiveJewelUniqueArt``), ``Art/UIImages1.txt``, and
  referenced ``.dds`` artwork via ``CdnFetcher`` or ``GgpkFetcher``, converting
  them into deduplicated WebP sprite atlases (never publishing raw client files).
"""

import argparse
from pathlib import Path
import sys
import urllib.request
import zipfile

from PIL import Image

from RePoE.client import sources as client_sources
from RePoE.client.facts_source import CdnFetcher, GgpkFetcher
from RePoE.client.limits import (
    MAX_ART_CACHE_BYTES,
    MAX_ART_NETWORK,
    MAX_ART_RECORDS,
    MAX_ART_SELECTED_RAW,
)
from RePoE.client.source_io import MIB
from RePoE.native import art as native_art
from RePoE.release import facts_extract
from RePoE.release.pins import (
    CACHE,
    ROOT,
    decode,
    encoded,
    regular,
    sha256,
    valid_patch,
)

SUMMARY_SCHEMA = "repoe-art-summary/v1"
TREE_CLASSES = (
    "druid",
    "duelist",
    "huntress",
    "mercenary",
    "monk",
    "ranger",
    "shadow",
    "sorceress",
    "warrior",
    "witch",
)
OFFICIAL_TREE_SHEETS = (
    ("tree-skills", "skills", "icons"),
    ("tree-skills-disabled", "skills-disabled", "icons_disabled"),
    ("tree-frames", "frame", "frames"),
    ("tree-group-bg", "group-background", "backgrounds"),
    ("tree-mastery-active", "mastery-effect-active", "masteries_active"),
    ("tree-mastery-disabled", "mastery-effect-disabled", "masteries_disabled"),
    ("tree-jewel-fallback", "jewel", "jewels_fallback"),
    ("tree-bg-tile", "background", "backgrounds"),
    *((f"tree-bg-{cls}", f"background-{cls}", "backgrounds") for cls in TREE_CLASSES),
)


def log(message):
    print(f"art:extract: {message}", file=sys.stderr, flush=True)


def asset_name(patch):
    return f"repoe-art-{patch}.zip"


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _fetch_official_file(url: str, cache_path: Path) -> bytes:
    if cache_path.is_file():
        return cache_path.read_bytes()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "RePoE-art-extract/1"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    tmp = cache_path.with_suffix(cache_path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(cache_path)
    return data


def _load_official_tree_sheets(patch: str, *, downloads_root: Path):
    spec = facts_extract.official_tree_spec(patch=patch)
    revision = spec["revision"]
    base_url = spec["url"].rsplit("/", 1)[0] + "/assets/"
    rev_dir = downloads_root / "tree-assets" / revision

    sheets: dict[str, tuple[bytes, int, int]] = {}
    tree_maps: dict[str, dict[str, dict]] = {
        "icons": {},
        "icons_disabled": {},
        "frames": {},
        "backgrounds": {},
        "masteries_active": {},
        "masteries_disabled": {},
        "jewels_fallback": {},
    }

    for sheet_id, stem, bucket in OFFICIAL_TREE_SHEETS:
        webp_bytes = _fetch_official_file(f"{base_url}{stem}.webp", rev_dir / f"{stem}.webp")
        json_bytes = _fetch_official_file(f"{base_url}{stem}.json", rev_dir / f"{stem}.json")
        atlas_json = decode(json_bytes)
        size = atlas_json.get("meta", {}).get("size", {})
        width = int(size.get("w", 0))
        height = int(size.get("h", 0))
        if width <= 0 or height <= 0:
            from io import BytesIO

            with Image.open(BytesIO(webp_bytes)) as img:
                width, height = img.size
        sheets[sheet_id] = (webp_bytes, width, height)

        if bucket in ("icons", "icons_disabled", "masteries_active", "masteries_disabled"):
            transform = native_art.normalize_icon_key
        elif bucket in ("frames", "jewels_fallback"):
            transform = lambda k: k.split(":", 1)[1] if ":" in k else k  # noqa: E731
        else:
            transform = lambda k: k.split(":", 1)[1] if k.startswith(("startNode:", "background:")) else k  # noqa: E731
        parsed = native_art.parse_official_tree_atlas(sheet_id, atlas_json, key_transform=transform)
        tree_maps[bucket].update(parsed)

    return revision, sheets, tree_maps


def _load_facts_inputs(facts_zip: Path):
    with zipfile.ZipFile(regular(facts_zip), "r") as zf:
        base_items = decode(zf.read("facts/tables/BaseItemTypes.json"))["rows"]
        item_classes = decode(zf.read("facts/tables/ItemClasses.json"))["rows"]
        skill_gems = decode(zf.read("facts/tables/SkillGems.json"))["rows"]
        gem_effects = decode(zf.read("facts/tables/GemEffects.json"))["rows"]
        granted_effects = decode(zf.read("facts/tables/GrantedEffects.json"))["rows"]
        active_skills = decode(zf.read("facts/tables/ActiveSkills.json"))["rows"]
        inherent_skills = decode(zf.read("facts/tables/ItemInherentSkills.json"))["rows"]
        supp = decode(zf.read("stat-descriptions/supplement/tables.json"))
        usl = supp["UniqueStashLayout"]["rows"]
        ust = supp["UniqueStashTypes"]["rows"]
        words = supp["Words"]["rows"]
        tree_ref_names = [
            n
            for n in zf.namelist()
            if n.startswith("passive-tree/tree-reference/official-tree-") and n.endswith(".json")
        ]
        official_tree = decode(zf.read(tree_ref_names[0])) if tree_ref_names else None
    return (
        base_items,
        item_classes,
        skill_gems,
        gem_effects,
        granted_effects,
        active_skills,
        inherent_skills,
        usl,
        ust,
        words,
        official_tree,
    )


def _resolve_dds_batch(fetcher, paths: set[str]):
    """Fetch a set of client DDS paths and follow PoE ``*`` redirect hops in batches."""
    raw_by_path: dict[str, bytes] = {}
    pending = sorted(paths)
    missing_total: list[str] = []
    for _ in range(5):
        to_fetch = [p for p in pending if p not in raw_by_path]
        if not to_fetch:
            break
        fetched, missing = fetcher.fetch_optional(to_fetch)
        missing_total.extend(missing)
        next_redirects: set[str] = set()
        for path, (raw, _) in fetched.items():
            raw_by_path[path] = raw
            if raw[:1] == b"*":
                target = raw[1:].split(b"\x00", 1)[0].decode("utf-8").strip().replace("\\", "/")
                if target and target not in raw_by_path:
                    next_redirects.add(target)
        pending = sorted(next_redirects)
    return raw_by_path, sorted(set(missing_total))


def _lookup_ui_entry(ui_index: dict[str, tuple[str, int, int, int, int]], virtual_path: str):
    key = virtual_path.replace("\\", "/").strip().lower()
    # Prefer /4k/ variant when available for crisp Retina rendering.
    if "/ingame/" in key and "/ingame/4k/" not in key:
        key_4k = key.replace("/ingame/", "/ingame/4k/", 1)
        if key_4k in ui_index:
            return ui_index[key_4k]
    return ui_index.get(key)


JEWELRY_CLASSES = frozenset({"Ring", "Amulet", "Belt", "AssassinCoin"})
FLASK_CLASSES = frozenset({"LifeFlask", "ManaFlask", "UtilityFlask"})
JEWEL_CLASSES = frozenset({"Jewel"})
RUNE_CLASSES = frozenset({"SoulCore"})
HELMET_CLASSES = frozenset({"Helmet"})
BODY_CLASSES = frozenset({"Body Armour"})
GLOVE_CLASSES = frozenset({"Gloves", "IncursionArm"})
BOOT_CLASSES = frozenset({"Boots", "IncursionLeg"})
OFFHAND_CLASSES = frozenset({"Quiver", "TowerShield", "CrestShield", "Buckler", "Targe", "Focus"})
BOW_CLASSES = frozenset({"Bow", "Crossbow"})
CASTER_CLASSES = frozenset({"Wand", "Staff", "Sceptre", "Talisman"})


def _item_bucket(item_class: str) -> str:
    if item_class in JEWELRY_CLASSES:
        return "items-jewelry"
    if item_class in FLASK_CLASSES:
        return "items-flasks"
    if item_class in JEWEL_CLASSES:
        return "items-jewels"
    if item_class in RUNE_CLASSES:
        return "items-runes"
    if item_class in HELMET_CLASSES:
        return "items-helmets"
    if item_class in BODY_CLASSES:
        return "items-body"
    if item_class in GLOVE_CLASSES:
        return "items-gloves"
    if item_class in BOOT_CLASSES:
        return "items-boots"
    if item_class in OFFHAND_CLASSES:
        return "items-offhands"
    if item_class in BOW_CLASSES:
        return "items-bows"
    if item_class in CASTER_CLASSES:
        return "items-casters"
    return "items-melee"


def extract_art(
    *,
    patch: str,
    facts_zip: Path,
    out_dir: Path,
    client_ggpk: Path | None = None,
    cdn_cache: Path | None = None,
    downloads_root: Path = CACHE / "downloads",
    max_cell_px: int = 64,
    item_quality: int = 74,
    ui_quality: int = 86,
):
    valid_patch(patch)
    (
        base_items,
        item_classes,
        skill_gems,
        gem_effects,
        granted_effects,
        active_skills,
        inherent_skills,
        usl,
        ust,
        words,
        official_tree,
    ) = _load_facts_inputs(facts_zip)
    ic_by_row = {r["_row"]: r["values"]["Id"] for r in item_classes}
    bi_by_row = {r["_row"]: r["values"] for r in base_items}
    eff_by_row = {r["_row"]: r["values"] for r in gem_effects}
    ge_by_row = {r["_row"]: r["values"] for r in granted_effects}
    ac_by_row = {r["_row"]: r["values"] for r in active_skills}
    ust_by_row = {r["_row"]: r["values"] for r in ust}
    word_by_row = {r["_row"]: r["values"] for r in words}

    log(f"loading official passive tree WebP sheets for {patch}")
    tree_revision, all_sheets, tree_maps = _load_official_tree_sheets(patch, downloads_root=downloads_root)

    # Extract mastery/cluster center effect image map from official-tree JSON.
    mastery_nodes: dict[str, str] = {}
    if official_tree and isinstance(official_tree.get("nodes"), dict):
        for node in official_tree["nodes"].values():
            skill = node.get("skill")
            effect = node.get("activeEffectImage")
            if isinstance(skill, int) and isinstance(effect, str) and effect:
                norm = native_art.normalize_icon_key(effect)
                if norm in tree_maps["masteries_active"] or norm in tree_maps["masteries_disabled"]:
                    mastery_nodes[str(skill)] = norm

    log("fetching visual DAT tables and Art/UIImages1.txt")
    decoder = None
    if client_ggpk is not None:
        fetcher_ctx = GgpkFetcher(client_ggpk, max_selected_raw=MAX_ART_SELECTED_RAW)
    else:
        decoder = client_sources.PersistentExternalDecoder(
            sys.executable,
            ROOT / "uv.lock",
            {
                "decoder": {
                    "repository": facts_extract.DECODER_PINS["repository"],
                    "revision": facts_extract.DECODER_PINS["revision"],
                }
            },
        )
        fetcher_ctx = CdnFetcher(
            patch,
            cache_root=cdn_cache,
            budget_mib=MAX_ART_NETWORK // MIB,
            max_selected_raw=MAX_ART_SELECTED_RAW,
            max_cache_bytes=MAX_ART_CACHE_BYTES,
            max_records=MAX_ART_RECORDS,
            allowed_encoders=frozenset({8, 9, 12, 13}),
            decoder=decoder,
            log=log,
        )

    try:
        with fetcher_ctx as fetcher:
            meta_fetched = fetcher.fetch(
                [
                    "Data/Balance/ItemVisualIdentity.datc64",
                    "Data/Balance/PassiveJewelArt.datc64",
                    "Data/Balance/PassiveJewelUniqueArt.datc64",
                    "Art/UIImages1.txt",
                ]
            )
            decoded_tables = native_art.decode_visual_tables(
                {
                    "ItemVisualIdentity": meta_fetched["Data/Balance/ItemVisualIdentity.datc64"][0],
                    "PassiveJewelArt": meta_fetched["Data/Balance/PassiveJewelArt.datc64"][0],
                    "PassiveJewelUniqueArt": meta_fetched["Data/Balance/PassiveJewelUniqueArt.datc64"][0],
                },
                schema_root=ROOT,
            )
            ui_index = native_art.parse_ui_images(meta_fetched["Art/UIImages1.txt"][0])
            ivi_by_row = {r["_row"]: r["values"] for r in decoded_tables["ItemVisualIdentity"]}

            # 1. Collect build-relevant base items -> deduplicated (dds, composition) artwork keys grouped by bucket
            art_targets: dict[tuple[str, int], tuple[int, int]] = {}  # (dds, comp) -> (max_gw, max_gh)
            art_bucket: dict[tuple[str, int], str] = {}
            base_item_bindings: list[tuple[str, str, int, int, tuple[str, int]]] = []
            for row in base_items:
                v = row["values"]
                cls = ic_by_row.get(v["ItemClass"], "")
                if cls in native_art.NON_BUILD_ITEM_CLASSES:
                    continue
                iv = ivi_by_row.get(v["ItemVisualIdentity"])
                if not iv or not iv.get("DDSFile"):
                    continue
                dds = iv["DDSFile"].replace("\\", "/")
                comp = int(iv.get("Composition") or 0)
                gw = max(1, int(v.get("Width") or 1))
                gh = max(1, int(v.get("Height") or 1))
                key = (dds, comp)
                prev = art_targets.get(key)
                art_targets[key] = (max(gw, prev[0]), max(gh, prev[1])) if prev else (gw, gh)
                art_bucket.setdefault(key, _item_bucket(cls))
                base_item_bindings.append((v["Id"], v.get("Name") or "", gw, gh, key))

            # 2. Collect all UniqueStashLayout entries -> unique name bindings (uniques-only art gets its own bucket)
            unique_bindings: list[tuple[str, int, int, tuple[str, int]]] = []
            for row in usl:
                v = row["values"]
                iv = ivi_by_row.get(v["ItemVisualIdentityKey"])
                word = word_by_row.get(v["WordsKey"])
                if not iv or not iv.get("DDSFile") or not word:
                    continue
                dds = iv["DDSFile"].replace("\\", "/")
                comp = int(iv.get("Composition") or 0)
                utype = ust_by_row.get(v["UniqueStashTypesKey"]) or {}
                gw = max(1, int(v.get("OverrideWidth") or utype.get("Width") or 1))
                gh = max(1, int(v.get("OverrideHeight") or utype.get("Height") or 1))
                key = (dds, comp)
                prev = art_targets.get(key)
                art_targets[key] = (max(gw, prev[0]), max(gh, prev[1])) if prev else (gw, gh)
                art_bucket.setdefault(key, "items-uniques-small" if gw * gh <= 2 else "items-uniques-large")
                for field in ("Text", "Text2"):
                    name = (word.get(field) or "").strip()
                    if name:
                        unique_bindings.append((name, gw, gh, key))

            # 3. Collect socketed jewel icons (PassiveJewelArt + PassiveJewelUniqueArt)
            jewel_ui_targets: dict[str, tuple[str, int, int, int, int]] = {}
            jewel_bindings: dict[str, str] = {}
            for row in decoded_tables["PassiveJewelArt"]:
                v = row["values"]
                base = bi_by_row.get(v["BaseItemTypesKey"])
                entry = _lookup_ui_entry(ui_index, v.get("SocketedImage") or "")
                if not base or not entry:
                    continue
                art_key = f"jewel:{entry[0]}:{entry[1]},{entry[2]},{entry[3]},{entry[4]}"
                jewel_ui_targets[art_key] = entry
                if base.get("Id"):
                    jewel_bindings[base["Id"]] = art_key
                if base.get("Name"):
                    jewel_bindings[base["Name"]] = art_key
            for row in decoded_tables["PassiveJewelUniqueArt"]:
                v = row["values"]
                word = word_by_row.get(v["Name"])
                entry = _lookup_ui_entry(ui_index, v.get("JewelArt") or "")
                if not word or not entry:
                    continue
                art_key = f"jewel:{entry[0]}:{entry[1]},{entry[2]},{entry[3]},{entry[4]}"
                jewel_ui_targets[art_key] = entry
                for field in ("Text", "Text2"):
                    name = (word.get(field) or "").strip()
                    if name:
                        jewel_bindings[name] = art_key

            # 4. Collect PoE2 in-game UI frame textures
            ui_targets: dict[str, tuple[str, int, int, int, int]] = {}
            for ui_key, candidates in native_art.UI_FRAME_SPECS.items():
                for candidate in candidates:
                    entry = ui_index.get(candidate.lower())
                    if entry is not None:
                        ui_targets[ui_key] = entry
                        break

            # 4b. Collect player active skill bar icons and active/meta/support gem 2D item icons
            skill_dds_targets: set[str] = set()
            skill_bindings: dict[str, str] = {}
            gem_dds_targets: set[str] = set()
            gem_bindings: dict[str, str] = {}
            player_ge_ids: set[str] = set()
            for row in skill_gems:
                v = row["values"]
                base = bi_by_row.get(v.get("BaseItemType"))
                gem_dds = ""
                if base:
                    iv = ivi_by_row.get(base.get("ItemVisualIdentity"))
                    if iv and iv.get("DDSFile"):
                        gem_dds = iv["DDSFile"].replace("\\", "/")
                        gem_dds_targets.add(gem_dds)
                        if base.get("Id"):
                            gem_bindings.setdefault(base["Id"], gem_dds)
                for eff_row in v.get("GemEffects") or []:
                    eff = eff_by_row.get(eff_row)
                    if not eff:
                        continue
                    ge_refs = [eff.get("GrantedEffect"), *(eff.get("AdditionalGrantedEffects") or [])]
                    for g_row in ge_refs:
                        ge = ge_by_row.get(g_row)
                        gid = (ge.get("Id") or "") if ge else ""
                        if not gid:
                            continue
                        player_ge_ids.add(gid)
                        if gem_dds:
                            gem_bindings.setdefault(gid, gem_dds)
            for row in inherent_skills:
                for g_row in row["values"].get("Skill") or []:
                    ge = ge_by_row.get(g_row)
                    if ge and ge.get("Id"):
                        player_ge_ids.add(ge["Id"])
            for row in granted_effects:
                v = row["values"]
                gid = v.get("Id") or ""
                if not gid:
                    continue
                act = ac_by_row.get(v.get("ActiveSkill"))
                icon_dds = (act.get("Icon_DDSFile") or "").replace("\\", "/") if act else ""
                if not icon_dds:
                    continue
                if gid in player_ge_ids or gid.endswith("Player") or (act and act.get("IsGem")):
                    skill_dds_targets.add(icon_dds)
                    skill_bindings.setdefault(gid, icon_dds)

            # 5. Fetch ALL required DDS files in one batched pass (plus redirect hops)
            all_dds_paths: set[str] = {dds for dds, _ in art_targets}
            all_dds_paths.update(entry[0] for entry in jewel_ui_targets.values())
            all_dds_paths.update(entry[0] for entry in ui_targets.values())
            all_dds_paths.update(skill_dds_targets)
            all_dds_paths.update(gem_dds_targets)
            log(f"fetching {len(all_dds_paths)} distinct DDS textures from client bundles")
            raw_dds, missing_dds = _resolve_dds_batch(fetcher, all_dds_paths)
            log(f"fetched {len(raw_dds)} DDS files ({len(missing_dds)} missing)")
    finally:
        if decoder is not None:
            decoder.close()

    def redirect_resolver(target: str) -> bytes | None:
        return raw_dds.get(target)

    # 6. Decode and pack item/unique sprites into compact 512px slot-aligned sheets
    decoded_by_bucket: dict[str, dict[str, Image.Image]] = {}
    decode_errors: list[str] = []
    for (dds, comp), (max_gw, max_gh) in sorted(art_targets.items()):
        raw = raw_dds.get(dds)
        if raw is None:
            continue
        try:
            unwrapped = native_art.extract_dds_bytes(raw, redirect_resolver)
            img = native_art.decode_dds_image(
                unwrapped,
                composition=comp,
                max_size=(max_gw * max_cell_px, max_gh * max_cell_px),
            )
            bucket = art_bucket.get((dds, comp), "items-melee")
            decoded_by_bucket.setdefault(bucket, {})[f"{dds}#{comp}"] = img
        except Exception as exc:
            decode_errors.append(f"{dds}#{comp}: {exc}")

    total_decoded = sum(len(v) for v in decoded_by_bucket.values())
    log(f"packing {total_decoded} deduplicated item/unique textures across {len(decoded_by_bucket)} slot buckets")
    item_frames: dict[str, dict[str, int | str]] = {}
    for bucket_name in sorted(decoded_by_bucket):
        bucket_sheets, bucket_frames = native_art.pack_sprite_sheets(
            decoded_by_bucket[bucket_name],
            sheet_prefix=bucket_name,
            max_dim=512,
            padding=2,
            quality=item_quality,
        )
        all_sheets.update(bucket_sheets)
        item_frames.update(bucket_frames)

    # 7. Decode and pack socketed jewel icons
    decoded_jewels: dict[str, Image.Image] = {}
    for art_key, (dds, x1, y1, x2, y2) in sorted(jewel_ui_targets.items()):
        raw = raw_dds.get(dds)
        if raw is None:
            continue
        try:
            unwrapped = native_art.extract_dds_bytes(raw, redirect_resolver)
            decoded_jewels[art_key] = native_art.decode_dds_image(
                unwrapped, crop_box=(x1, y1, x2, y2), max_size=(160, 160)
            )
        except Exception as exc:
            decode_errors.append(f"{art_key}: {exc}")
    jewel_sheets, jewel_frames = native_art.pack_sprite_sheets(
        decoded_jewels, sheet_prefix="jewel-sockets", max_dim=1024, padding=2, quality=90
    )
    all_sheets.update(jewel_sheets)

    # 8. Decode and pack PoE2 UI frame textures
    decoded_ui: dict[str, Image.Image] = {}
    for ui_key, (dds, x1, y1, x2, y2) in sorted(ui_targets.items()):
        raw = raw_dds.get(dds)
        if raw is None:
            continue
        try:
            unwrapped = native_art.extract_dds_bytes(raw, redirect_resolver)
            decoded_ui[ui_key] = native_art.decode_dds_image(unwrapped, crop_box=(x1, y1, x2, y2))
        except Exception as exc:
            decode_errors.append(f"ui:{ui_key}: {exc}")
    ui_sheets, ui_frames = native_art.pack_sprite_sheets(
        decoded_ui, sheet_prefix="ui-frames", max_dim=2048, padding=2, quality=ui_quality
    )
    all_sheets.update(ui_sheets)

    # 8b. Decode and pack player active skill bar icons and skill/support gem 2D icons into 512px sheets
    decoded_skills: dict[str, Image.Image] = {}
    for dds in sorted(skill_dds_targets):
        raw = raw_dds.get(dds)
        if raw is None:
            continue
        try:
            unwrapped = native_art.extract_dds_bytes(raw, redirect_resolver)
            decoded_skills[dds] = native_art.decode_dds_image(unwrapped, max_size=(64, 64))
        except Exception as exc:
            decode_errors.append(f"skill:{dds}: {exc}")
    skill_sheets, skill_frames_by_dds = native_art.pack_sprite_sheets(
        decoded_skills, sheet_prefix="skills-icons", max_dim=512, padding=2, quality=76
    )
    all_sheets.update(skill_sheets)

    decoded_gems: dict[str, Image.Image] = {}
    for dds in sorted(gem_dds_targets):
        raw = raw_dds.get(dds)
        if raw is None:
            continue
        try:
            unwrapped = native_art.extract_dds_bytes(raw, redirect_resolver)
            decoded_gems[dds] = native_art.decode_dds_image(unwrapped, max_size=(64, 64))
        except Exception as exc:
            decode_errors.append(f"gem:{dds}: {exc}")
    gem_sheets, gem_frames_by_dds = native_art.pack_sprite_sheets(
        decoded_gems, sheet_prefix="items-gems", max_dim=512, padding=2, quality=76
    )
    all_sheets.update(gem_sheets)

    # 9. Assemble manifest mappings (items_by_name aliases into items to keep manifest compact)
    items_manifest: dict[str, dict] = {}
    items_by_name: dict[str, str] = {}
    for base_id, name, gw, gh, (dds, comp) in sorted(base_item_bindings):
        frame = item_frames.get(f"{dds}#{comp}")
        if frame is None:
            continue
        items_manifest[base_id] = {**frame, "gw": gw, "gh": gh}
        if name and name not in items_by_name:
            items_by_name[name] = base_id

    uniques_manifest: dict[str, dict] = {}
    for name, gw, gh, (dds, comp) in sorted(unique_bindings):
        frame = item_frames.get(f"{dds}#{comp}")
        if frame is None or name in uniques_manifest:
            continue
        uniques_manifest[name] = {**frame, "gw": gw, "gh": gh}

    jewel_sockets_manifest: dict[str, dict] = {}
    for name_or_id, art_key in sorted(jewel_bindings.items()):
        frame = jewel_frames.get(art_key)
        if frame is not None:
            jewel_sockets_manifest[name_or_id] = frame

    skills_manifest: dict[str, dict] = {}
    for gid, dds in sorted(skill_bindings.items()):
        frame = skill_frames_by_dds.get(dds)
        if frame is not None:
            skills_manifest[gid] = frame

    gems_manifest: dict[str, dict] = {}
    for key, dds in sorted(gem_bindings.items()):
        frame = gem_frames_by_dds.get(dds)
        if frame is not None:
            gems_manifest[key] = frame

    sheets_manifest: dict[str, dict] = {}
    for sheet_id in sorted(all_sheets):
        webp_bytes, width, height = all_sheets[sheet_id]
        sheets_manifest[sheet_id] = {
            "file": f"sheets/{sheet_id}.webp",
            "width": width,
            "height": height,
            "bytes": len(webp_bytes),
            "sha256": sha256(webp_bytes),
        }

    manifest = {
        "schema": native_art.MANIFEST_SCHEMA,
        "game": "poe2",
        "game_patch": patch,
        "realm": "international",
        "official_tree_revision": tree_revision,
        "sheets": sheets_manifest,
        "items": items_manifest,
        "items_by_name": items_by_name,
        "uniques": uniques_manifest,
        "jewel_sockets": jewel_sockets_manifest,
        "skills": skills_manifest,
        "gems": gems_manifest,
        "tree": {
            **tree_maps,
            "mastery_nodes": mastery_nodes,
        },
        "ui": ui_frames,
    }
    manifest_bytes = native_art.encode_manifest(manifest)

    # 10. Write deterministic STORED ZIP + SHA256SUMS + art-summary.json
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / asset_name(patch)
    members: list[tuple[str, bytes]] = [("art-manifest.json", manifest_bytes)]
    for sheet_id in sorted(all_sheets):
        members.append((f"sheets/{sheet_id}.webp", all_sheets[sheet_id][0]))

    tmp_zip = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        for member_name, payload in members:
            info = zipfile.ZipInfo(member_name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            zf.writestr(info, payload)
    tmp_zip.replace(zip_path)

    zip_bytes = zip_path.read_bytes()
    zip_sha = sha256(zip_bytes)
    _write_atomic(out_dir / "SHA256SUMS", f"{zip_sha}  {zip_path.name}\n".encode())

    summary = {
        "schema": SUMMARY_SCHEMA,
        "game_patch": patch,
        "archive": zip_path.name,
        "archive_bytes": len(zip_bytes),
        "archive_sha256": zip_sha,
        "official_tree_revision": tree_revision,
        "sheet_count": len(sheets_manifest),
        "total_webp_bytes": sum(s["bytes"] for s in sheets_manifest.values()),
        "counts": {
            "items": len(items_manifest),
            "items_by_name": len(items_by_name),
            "uniques": len(uniques_manifest),
            "jewel_sockets": len(jewel_sockets_manifest),
            "skills": len(skills_manifest),
            "gems": len(gems_manifest),
            "tree_icons": len(tree_maps["icons"]),
            "tree_frames": len(tree_maps["frames"]),
            "tree_backgrounds": len(tree_maps["backgrounds"]),
            "tree_mastery_nodes": len(mastery_nodes),
            "ui_frames": len(ui_frames),
            "missing_dds": len(missing_dds),
            "decode_errors": len(decode_errors),
        },
        "decode_errors_sample": decode_errors[:20],
    }
    _write_atomic(out_dir / "art-summary.json", encoded(summary))
    log(
        f"wrote {zip_path} ({len(zip_bytes) / MIB:.2f} MiB, {len(sheets_manifest)} sheets, "
        f"{len(items_manifest)} items, {len(uniques_manifest)} uniques, "
        f"{len(skills_manifest)} skills, {len(gems_manifest)} gems, "
        f"{len(jewel_sockets_manifest)} jewel sockets, {len(ui_frames)} UI frames, "
        f"{len(decode_errors)} decode errors)"
    )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extract derived PoE2 WebP sprite atlases for frontend consumption")
    parser.add_argument("--patch", required=True, help="PoE2 patch version (e.g. 1.0.0.5.2)")
    parser.add_argument("--facts", required=True, type=Path, help="Path to repoe-facts-<patch>.zip")
    parser.add_argument("--out", type=Path, help="Output directory (default: .cache/release/art-<patch>)")
    parser.add_argument("--client-ggpk", type=Path, help="Optional local PoE2 install directory or Content.ggpk")
    parser.add_argument("--cdn-cache", type=Path, help="Optional CDN range cache directory override")
    parser.add_argument("--max-cell-px", type=int, default=64, help="Max pixels per inventory grid cell (default: 64)")
    args = parser.parse_args(argv)
    out_dir = args.out or (CACHE / f"art-{args.patch}")
    extract_art(
        patch=args.patch,
        facts_zip=args.facts,
        out_dir=out_dir,
        client_ggpk=args.client_ggpk,
        cdn_cache=args.cdn_cache,
        max_cell_px=args.max_cell_px,
    )


if __name__ == "__main__":
    main()
