#!/bin/sh
set -eu

project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ "$#" -eq 0 ]; then
    locations=$(ioreg -p IOUSB -w0 | awk '
        {
            line = tolower($0)
            if (match(line, /a4tech.*camera@[0-9a-f]+/)) {
                location = substr(line, RSTART, RLENGTH)
                sub(/^.*@/, "", location)
                print location
            }
        }')
    # Each detected entry is a hexadecimal USB location.
    set -- $locations
    if [ "$#" -ne 2 ]; then
        printf 'Expected two A4Tech cameras, found %s. Connect both or pass their USB locations.\n' "$#" >&2
        exit 1
    fi
fi

build=$(mktemp -d)
trap 'rm -f "$build/uvc-exposure"; rmdir "$build"' EXIT

xcrun clang -std=c11 -Wall -Wextra -framework IOKit -framework CoreFoundation \
    "$project/webcams/uvc-exposure-macos.c" -o "$build/uvc-exposure"

"$build/uvc-exposure" "$@"
