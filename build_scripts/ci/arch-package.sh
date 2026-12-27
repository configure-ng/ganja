#!/bin/bash
# Builds the Omarchy package, installs it and checks that Ganja starts. Run as
# root in a clean Arch Linux container, in a checkout with the wheel in dist,
# which is copied: makepkg refuses root, and the checkout is somebody else's.
set -e

useradd --create-home singer
cp -r . /home/singer/ganja
chown -R singer /home/singer/ganja
checkout="$PWD"
cd /home/singer/ganja
as_singer() {
    # XDG_RUNTIME_DIR, as any desktop sets: without it Ganja does not log its start.
    runuser -u singer -- env HOME=/home/singer XDG_RUNTIME_DIR=/tmp "$@"
}

as_singer ./build_scripts/arch/build_package.sh
pacman -Syu --noconfirm
pacman -U --noconfirm dist/ganja.pkg.tar.zst
as_singer ganja-setup --no-ai
as_singer ./build_scripts/ci/smoketest.sh --installed
cp dist/ganja.pkg.tar.zst "$checkout/dist"
