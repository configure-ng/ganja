#!/bin/bash
# Builds dist/ganja.pkg.tar.zst, for Omarchy and other Arch-based distributions,
# from the wheel that release/build_wheel.sh made. makepkg refuses to run as root.
set -euo pipefail
cd "$(dirname "$0")"

dist="$(realpath ../../dist)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

wheel="$(basename "$dist"/ganja-*.whl)"
cp PKGBUILD ganja ganja-setup ganja.desktop ganja-setup.desktop ganja.install \
    ../../ganja/static/icons/logo.png ../../docs/LICENSE "$dist/$wheel" "$dist/constraints.txt" "$work"
cd "$work"
# --nodeps: they are needed to run Ganja, not to package it.
GANJA_VERSION="$(cut -d- -f2 <<< "$wheel")" PKGDEST="$work/out" PKGEXT=.pkg.tar.zst makepkg --nodeps

# No version in the name, so that the README can link to the latest release.
mv out/ganja-*.pkg.tar.zst "$dist/ganja.pkg.tar.zst"
