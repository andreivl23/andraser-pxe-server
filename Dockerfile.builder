FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates cpio debian-archive-keyring debootstrap dosfstools fakeroot file \
        git grub-common grub-efi-amd64-bin isolinux libarchive-tools live-build mtools \
        python3 rsync squashfs-tools syslinux-common util-linux wget xorriso zstd \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 65534 -g 65534 /var/lib/andraser

WORKDIR /opt/andraser-pxe
COPY scripts/import-iso.sh scripts/
COPY web/ web/
CMD ["python3", "-m", "web.builder"]
