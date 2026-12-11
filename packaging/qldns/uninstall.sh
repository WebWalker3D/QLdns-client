#!/bin/sh
# SPDX-License-Identifier: CPAL-1.0
# Quantum Leap. Original Developer: Blaine Bouvier, Copyright (c) 2026.
set -eu
set -f
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$SCRIPT_DIR/common.sh"
PREFIX=/usr/local
SYSCONFDIR=/etc/qldns
DESTDIR=
package_component
while [ "$#" -gt 0 ]; do
    case "$1" in
        --prefix|--sysconfdir|--destdir|--component)
            [ "$#" -ge 2 ] || die "missing value for $1"
            case "$1" in
                --prefix) PREFIX=$2 ;; --sysconfdir) SYSCONFDIR=$2 ;;
                --destdir) DESTDIR=$2 ;; --component) COMPONENT=$2 ;;
            esac
            shift 2 ;;
        --help|-h)
            cat <<'EOF'
Usage: ./uninstall.sh [--prefix PATH] [--sysconfdir PATH] [--destdir PATH]
                      [--component client|server|both]
Use the same prefix/sysconfdir/destdir used for installation. Stop and disable
services before a live removal. Only recorded, unchanged installation files
are removed. Configurations, keys, runtime data, modified files and the qldns
service account are preserved. No service-manager command is executed.
EOF
            exit 0 ;;
        *) die "unknown option: $1" ;;
    esac
done
validate_options
check_ancestors "$MANIFESTDIR"

remove_receipt() (
    kind=$1
    receipt="$MANIFESTDIR/$kind.list"
    [ -e "$receipt" ] || exit 0
    ensure_regular_destination "$receipt"
    # Validate the entire receipt before the first deletion.
    while read -r crc size logical extra; do
        case "$crc:$size" in *[!0-9:]*|:*) die "invalid checksum in $receipt" ;; esac
        [ -n "$logical" ] && [ -z "$extra" ] || die "invalid path in $receipt"
        component_path_allowed "$kind" "$logical" || die "unmanaged path in $receipt: $logical"
        check_ancestors "$DESTDIR$logical"
    done < "$receipt"
    while read -r crc size logical extra; do
        target="$DESTDIR$logical"
        [ -e "$target" ] || continue
        if [ -f "$target" ] && matches_receipt "$receipt" "$logical"; then
            rm -f "$target"
        else
            printf 'Preserving modified installation file: %s\n' "$target"
        fi
    done < "$receipt"
    rm -f "$receipt"
)

case "$COMPONENT" in both) COMPONENTS='client server' ;; *) COMPONENTS=$COMPONENT ;; esac
for selected in $COMPONENTS; do
    remove_receipt "$selected"
    DOCDIR="$BASE/share/doc/qldns-$selected"
    # Remove only empty package-owned directories. Operator files prevent rmdir.
    if [ -d "$DESTDIR$DOCDIR/licenses" ]; then
        find "$DESTDIR$DOCDIR/licenses" -depth -type d -exec rmdir '{}' \; 2>/dev/null || :
    fi
    rmdir "$DESTDIR$DOCDIR" 2>/dev/null || :
done
if [ ! -e "$MANIFESTDIR/client.list" ] && [ ! -e "$MANIFESTDIR/server.list" ]; then
    for directory in "$MANIFESTDIR" "$DESTDIR$SHARE/systemd" "$DESTDIR$SHARE/openrc" "$DESTDIR$SHARE"; do
        rmdir "$directory" 2>/dev/null || :
    done
fi
printf 'Removed managed QLdns %s files; configuration, keys and data were preserved.\n' "$COMPONENT"
