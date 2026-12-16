#!/bin/bash
set -euo pipefail

version=2.17.2
sha256=56daf3f719202de1fdfe36404657ea51f5c5b535996e7f0c047682ab1849a123
if [ "$1" = --commit ]; then
    printf '%s\n' "$version"
    exit
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
archive=$tmp/spot-$version.tar.gz
curl -fsSL "https://www.lrde.epita.fr/dload/spot/spot-$version.tar.gz" -o "$archive"
if command -v sha256sum >/dev/null; then
    printf '%s  %s\n' "$sha256" "$archive" | sha256sum -c -
else
    printf '%s  %s\n' "$sha256" "$archive" | shasum -a 256 -c -
fi
mkdir -- "$1"
tar -xzf "$archive" -C "$1" --strip-components=1
