**Windows**: download and run `Ganja-setup.exe`. Windows may warn that it does not know the app, because the installer is not signed: choose **More info**, then **Run anyway**.

**Omarchy** (and other Arch-based distributions): download `ganja.pkg.tar.zst`, then run `sudo pacman -U ganja.pkg.tar.zst` where it was saved.

**Docker and Unraid**: use `ghcr.io/configure-ng/ganja:latest`, or `ghcr.io/configure-ng/ganja:nvidia` to make karaoke tracks on an NVIDIA card. The images appear a few minutes after the release. [How to run them](https://github.com/configure-ng/ganja#docker-instructions).

To upgrade, install the new version the same way. Songs, settings and the AI add-on are kept.
