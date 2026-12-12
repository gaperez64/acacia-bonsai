#!/bin/bash
set -euo pipefail

commit=7b83019e9859b8f5594390d43ec4f70fcee3d56c
if [ "$1" = --commit ]; then
    printf '%s\n' "$commit"
    exit
fi

repo=$(mktemp -d)
trap 'rm -rf "$repo"' EXIT
git init -q --bare "$repo"
git -C "$repo" fetch --depth=1 https://gitlab.lre.epita.fr/spot/spot.git "$commit"
mkdir "$1"
git -C "$repo" archive "$commit" | tar -x -C "$1"
cd "$1"
autoreconf -vfi
