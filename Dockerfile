FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends busybox dnsmasq-base iproute2 ipxe \
    && install -d /srv/tftp \
    && install -m 0644 /usr/lib/ipxe/undionly.kpxe /usr/lib/ipxe/snponly.efi /srv/tftp/ \
    && rm -rf /var/lib/apt/lists/*

COPY pxe/start-http pxe/start-dhcp /usr/local/bin/
RUN chmod 0755 /usr/local/bin/start-http /usr/local/bin/start-dhcp
