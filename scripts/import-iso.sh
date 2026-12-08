#!/bin/sh
set -eu
umask 022

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

[ "$#" -eq 1 ] || fail "Usage: sh scripts/import-iso.sh path/to/andraser-*.iso"
command -v bsdtar >/dev/null || fail "Install bsdtar (libarchive-tools on Debian)."

iso=$(realpath -- "$1")
[ -f "$iso" ] || fail "ISO not found: $iso"
filename=${iso##*/}
release=${filename%.iso}
case "$release" in
    [a-zA-Z0-9]*) ;;
    *) fail "Use an ISO filename beginning with a letter or digit." ;;
esac
case "$release" in
    *[!a-zA-Z0-9._-]*) fail "Use only letters, digits, dots, underscores or hyphens in the ISO basename." ;;
esac
[ "$filename" != "$release" ] || fail "Expected an .iso file: $filename"

if [ -f "$iso.sha256" ]; then
    (cd "${iso%/*}" && sha256sum --strict -c -- "$filename.sha256")
fi

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
images="${ANDRASER_IMPORT_DIR:-$repo/images}"
destination="$images/$release"
mkdir -p -- "$images"
[ ! -e "$destination" ] || fail "Image already imported: $destination"

stage=$(mktemp -d "$images/.import.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM
bsdtar -tf "$iso" >"$stage/.members"

# live-build's plain boot paths can hold the data for the versioned hard links.
kernel=$(awk '/^(\.\/)?live\/vmlinuz$/ { print }' "$stage/.members")
if [ -z "$kernel" ]; then
    kernel=$(awk '/^(\.\/)?live\/vmlinuz-[^/]+$/ { print }' "$stage/.members")
fi
case "$kernel" in
    "") fail "No kernel found under /live in $filename." ;;
    *'
'*) fail "Multiple kernel versions or duplicate kernel entries under /live in $filename." ;;
esac
initrd="${kernel%/*}/initrd.img${kernel##*/vmlinuz}"
squashfs="${kernel%/*}/filesystem.squashfs"

bsdtar -xOf "$iso" -- "$kernel" >"$stage/vmlinuz"
bsdtar -xOf "$iso" -- "$initrd" >"$stage/initrd.img"
bsdtar -xOf "$iso" -- "$squashfs" >"$stage/filesystem.squashfs"
for file in vmlinuz initrd.img filesystem.squashfs; do
    [ -s "$stage/$file" ] || fail "ISO member for $file was empty."
done

rm -- "$stage/.members"
chmod 0755 "$stage"
mv -T --no-clobber -- "$stage" "$destination"
[ ! -d "$stage" ] || fail "Image already imported: $destination"
printf 'Imported %s\nSet PXE_IMAGE=%s in .env\n' "$destination" "$release"
