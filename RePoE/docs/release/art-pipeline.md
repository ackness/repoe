# Visual Atlas Extraction Pipeline (`art:extract`)

`mise run art:extract` builds a derived, frontend-ready WebP sprite archive
(`repoe-art-<patch>.zip`, `SHA256SUMS`, `art-summary.json`) without bloating
`repoe-facts-<patch>.zip` or publishing raw client files.

## Sources

1. **Official passive tree WebP atlases**: downloaded from the pinned
   `grindinggear/poe2-skilltree-export` revision in `sources/sources.lock.json`
   (`skills`, `skills-disabled`, `frame`, `group-background`, `mastery-effect-*`,
   `jewel`, `background`, and `background-<class>`).
2. **Client visual tables & DDS artwork** (via `CdnFetcher` or `--client-ggpk`):
   - `Data/Balance/ItemVisualIdentity.datc64` joined with `BaseItemTypes` and
     `UniqueStashLayout` / `Words` from `repoe-facts-<patch>.zip` (deduplicated
     by `(DDSFile, Composition)`, with 3-panel flask alpha compositing).
   - `Data/Balance/PassiveJewelArt.datc64` and
     `Data/Balance/PassiveJewelUniqueArt.datc64` resolved via `Art/UIImages1.txt`.
   - Active/meta/support gem 2D item artwork (`SkillGems` + `BaseItemTypes` ->
     `ItemVisualIdentity`) and player active skill icons (`GrantedEffects` ->
     `ActiveSkills.Icon_DDSFile`), packed into `512x512` `items-gems` and
     `skills-icons` sheets (`skills` and `gems` maps keyed by `GrantedEffect.Id`
     / `BaseItemType.Id`).
   - PoE2 in-game tooltip/item frame UI textures (`ItemsHeader*`, `ItemsSeparator*`,
     `VeiledItemSymbol`, `VaalItemIcon`, `FracturedItemSymbol`, `HoverModBgAbyss`,
     and `RuneSocketFilled*`) resolved via `Art/UIImages1.txt`.

## Output layout (`repoe-art-manifest/v1`)

The STORED ZIP contains `art-manifest.json` and `sheets/*.webp`. Item and unique
textures are packed into fine-grained `512x512` slot-aligned buckets
(`items-helmets`, `items-body`, `items-gloves`, `items-boots`, `items-offhands`,
`items-bows`, `items-casters`, `items-melee`, `items-jewelry`, `items-flasks`,
`items-jewels`, `items-runes`, `items-uniques-small`, and `items-uniques-large`)
so web clients only fetch the compact sprite sheets needed for the items
actually displayed. Every frame entry uses `{sheet, x, y, w, h}` (plus
`gw`/`gh` inventory grid dimensions for items and uniques), while
`items_by_name` maps normalized base names to `base_id` aliases to keep the
manifest compact.
