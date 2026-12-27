# Releasing UnexpectedSlicer

Releases are published manually from local builds to [`PredellaN/UnexpectedSlicer`](https://github.com/PredellaN/UnexpectedSlicer/releases) (no GitHub Actions workflow is configured).

## Versioning & Tagging
- **Stable releases (`main`):** CalVer `YYYY.MM.DD` matching `version` in `blender_manifest.toml` (e.g. `2026.12.23`).
  - Release title: `UnexpectedSlicer <version>`
  - Marked as `Latest`.
- **Snapshots / pre-releases (`builtin-libslic3r`):** `<branch>-YYYY.MM.DD` (e.g. `builtin-libslic3r-2026.12.27`), published with `--prerelease` so `Latest` remains pointing at the stable `main` release.

## Build Artifacts
Run `./build.sh` to produce:
- **From `main` (all platforms, external PrusaSlicer):**
  - `release/UnexpectedSlicer-linux_x64.zip`
  - `release/UnexpectedSlicer-macos_arm64.zip`
  - `release/UnexpectedSlicer-windows_x64.zip`
- **From `builtin-libslic3r` (Linux x64 only, bundled `libslic3r`):**
  - `release/UnexpectedSlicer-builtin-linux_x64.zip`
  - Requires `native/bin/linux-x64/libunexpectedslicer_slic3r.so` (built with `scripts/build_libslic3r.sh` or the `builder-ubuntu-24.04` Docker image).

`build.sh` uses `git archive` for both branches so it never switches branches or dirties the working tree, and invokes `blender --command extension build --split-platforms`.

## Publishing with `gh`
Stable release:
```bash
./build.sh
gh release create 2026.12.23 \
  --repo PredellaN/UnexpectedSlicer \
  --title "UnexpectedSlicer 2026.12.23" \
  release/UnexpectedSlicer-linux_x64.zip \
  release/UnexpectedSlicer-macos_arm64.zip \
  release/UnexpectedSlicer-windows_x64.zip
```

Pre-release snapshot of `builtin-libslic3r`:
```bash
./build.sh
gh release create builtin-libslic3r-2026.12.27 \
  --repo PredellaN/UnexpectedSlicer \
  --prerelease \
  --title "UnexpectedSlicer builtin-libslic3r (2026.12.27)" \
  release/UnexpectedSlicer-builtin-linux_x64.zip
```
