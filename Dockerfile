FROM debian:trixie-slim AS boot-assets

WORKDIR /tmp/boot-assets
# Keep the signed bundle and its checksum on the same upstream release.
RUN dpkg --add-architecture amd64 \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && curl -fsSL --retry 3 -o ipxeboot.tar.gz https://github.com/ipxe/ipxe/releases/download/v2.0.0/ipxeboot.tar.gz \
    && echo '01a526d4cc791fc30362259c609d6c506cc64a7bdff51b9a5eb788354e17eee1  ipxeboot.tar.gz' | sha256sum --check \
    && tar -xzf ipxeboot.tar.gz ipxeboot/x86_64-sb \
    && install -D -m 0644 ipxeboot/x86_64-sb/snponly-shim.efi /boot-assets/tftp/snponly-shim.efi \
    && install -m 0644 ipxeboot/x86_64-sb/snponly.efi /boot-assets/tftp/ \
    && cp /boot-assets/tftp/snponly.efi /boot-assets/tftp/ipxe.efi \
    && apt-get download shim-signed:amd64 \
    && dpkg-deb -x shim-signed_*.deb debian-shim \
    && install -D -m 0644 debian-shim/usr/lib/shim/shimx64.efi.signed /boot-assets/http/debian-shimx64.efi

FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends busybox ca-certificates dnsmasq-base iproute2 ipxe gunicorn python3-flask libarchive-tools \
    && install -D -m 0644 /usr/lib/ipxe/undionly.kpxe /srv/tftp/undionly.kpxe \
    && rm -rf /var/lib/apt/lists/*

COPY --from=boot-assets /boot-assets/tftp/ /srv/tftp/
COPY --from=boot-assets /boot-assets/http/ /srv/andraser/

COPY pxe/start-http pxe/start-dhcp /usr/local/bin/
WORKDIR /opt/andraser-pxe
COPY scripts/import-iso.sh scripts/
COPY web/ web/
RUN chmod 0755 /usr/local/bin/start-http /usr/local/bin/start-dhcp \
    && install -d -o 65534 -g 65534 /var/lib/andraser \
    && install -d -m 0700 -o 65534 -g 65534 /var/lib/andraser-collector /var/lib/andraser-worker \
        /var/lib/andraser-workflows /run/andraser-workflows
