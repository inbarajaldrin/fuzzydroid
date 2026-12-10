#!/usr/bin/env bash
# Rebuild assets/robo-render-vendor.iife.js from the pinned packages in scripts/vendor/.
# Reference: https://github.com/mrdoob/three.js
# Reference: https://github.com/gkjohnson/urdf-loaders
#
#   scripts/rebuild_vendor_bundle.sh           rebuild the bundle and its .sha256 file
#   scripts/rebuild_vendor_bundle.sh --check   rebuild in a scratch folder; fail unless it
#                                               matches the committed bundle byte for byte
#
# npm ci installs exactly the versions in scripts/vendor/package-lock.json and refuses any
# package whose contents differ from the integrity recorded there. Authoring time only:
# runtime users never need Node or npm.
set -euo pipefail

mode="${1:-}"
case "$mode" in ""|--check) ;; *) echo "usage: $0 [--check]" >&2; exit 2 ;; esac

skill_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bundle="$skill_root/assets/robo-render-vendor.iife.js"
scratch="$(mktemp -d "${TMPDIR:-/tmp}/robo-render-vendor.XXXXXX")"
cleanup() { rm -rf -- "$scratch"; }
trap cleanup EXIT

cp "$skill_root/scripts/vendor/package.json" "$skill_root/scripts/vendor/package-lock.json" \
  "$skill_root/scripts/vendor/entry.js" "$scratch/"
cd "$scratch"
npm ci --ignore-scripts --no-audit --no-fund >/dev/null

version() { node -p "require('./node_modules/$1/package.json').version"; }
banner="/* three.js $(version three) (MIT) + urdf-loader $(version urdf-loader) (Apache-2.0). See assets/licenses/. References: https://github.com/mrdoob/three.js ; https://github.com/gkjohnson/urdf-loaders */"

"$scratch/node_modules/.bin/esbuild" "$scratch/entry.js" \
  --bundle --format=iife --platform=browser --target=es2020 --minify \
  --legal-comments=none --banner:js="$banner" --log-level=warning \
  --outfile="$scratch/robo-render-vendor.iife.js"

if [ "$mode" = "--check" ]; then
  if cmp -s "$scratch/robo-render-vendor.iife.js" "$bundle"; then
    echo "assets/robo-render-vendor.iife.js rebuilds byte for byte."
  else
    echo "assets/robo-render-vendor.iife.js differs from a rebuild of scripts/vendor/; run $0" >&2
    exit 1
  fi
else
  cp "$scratch/robo-render-vendor.iife.js" "$bundle"
  (cd "$skill_root/assets" && shasum -a 256 robo-render-vendor.iife.js > robo-render-vendor.iife.js.sha256)
  cat "$skill_root/assets/robo-render-vendor.iife.js.sha256"
fi
