# Per-Segment Asset Manifest & Zero-Extra-Reference Binding (v0.12.2)

## Goal
Organize per-segment asset bindings (`cast`, `location`, `props`) during storyboard/segment design and enforce automatic on-demand reference binding during storyboard and video generation so irrelevant characters, scenes, and props never leak into `reference_images`.

## Changes
- `lib/state.mjs`: Add `resolveSegmentAssetBindings` to match only characters/scenes/props actually referenced by each segment (preserving unnamed fixture refs for compatibility) and apply prop state conflict filtering.
- `lib/actions/storyboard.mjs`: Scope each storyboard batch's `reference_images` via `resolveSegmentAssetBindings` and persist `asset_manifest: { cast, location, props }` onto every `ep.segments[segId]`.
- `lib/actions/produce.mjs`: Automatically consume `plannedSeg.asset_manifest` / `resolveSegmentAssetBindings` when `cast`/`location`/`props` aren't explicitly overridden, logging `assetManifest` and `excludedAssets` in the run receipt.
- `admin-ui/asset-model.mjs` & `admin-ui/app.mjs`: Display each segment's bound `角色 / 场景 / 道具` manifest on storyboard cards in the Storyboard tab (`分镜台`).
