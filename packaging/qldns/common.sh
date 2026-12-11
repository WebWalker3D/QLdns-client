#!/bin/sh
# SPDX-License-Identifier: CPAL-1.0
# Quantum Leap. Original Developer: Blaine Bouvier, Copyright (c) 2026.
# Shared POSIX-shell helpers. This file is data until sourced by an installer.

die() { printf 'qldns: %s\n' "$*" >&2; exit 1; }

package_component() {
    PACKAGE_COMPONENT=both
    if [ -f "$SCRIPT_DIR/COMPONENT" ]; then
        PACKAGE_COMPONENT=$(cat "$SCRIPT_DIR/COMPONENT")
    fi
    case "$PACKAGE_COMPONENT" in client|server|both) ;;
        *) die "invalid archive COMPONENT metadata" ;;
    esac
    COMPONENT=$PACKAGE_COMPONENT
}

validate_logical_path() (
    case "$1" in
        /*) ;;
        *) die "paths must be absolute: $1" ;;
    esac
    case "$1" in
        *[!A-Za-z0-9_./-]*|*//*|*/../*|*/./*|*/..|*/.)
            die "paths must contain only letters, digits, /, _, -, . and no traversal: $1" ;;
    esac
)

validate_options() {
    validate_logical_path "$PREFIX"
    validate_logical_path "$SYSCONFDIR"
    [ "$PREFIX" = / ] || PREFIX=${PREFIX%/}
    [ "$SYSCONFDIR" = / ] || SYSCONFDIR=${SYSCONFDIR%/}
    # /etc itself must never become a qldns-owned directory.
    case "$SYSCONFDIR" in /|/etc|/usr|/usr/local|/var|/run)
        die "--sysconfdir must be a dedicated qldns configuration directory" ;;
    esac
    if [ -n "$DESTDIR" ]; then
        case "$DESTDIR" in /*) ;; *) die "--destdir must be absolute" ;; esac
        DESTDIR=${DESTDIR%/}
        case "$DESTDIR" in ''|/|*//*|*/../*|*/./*|*/..|*/.)
            die "--destdir must be a non-root staging directory without traversal" ;;
        esac
        case "$DESTDIR" in *'
'*) die "--destdir must not contain a newline" ;; esac
    fi
    case "$COMPONENT" in client|server|both) ;; *) die "invalid --component: $COMPONENT" ;; esac
    if [ "$PACKAGE_COMPONENT" != both ] && [ "$COMPONENT" != "$PACKAGE_COMPONENT" ]; then
        die "this archive contains only the $PACKAGE_COMPONENT component"
    fi
    # PREFIX=/ is supported without introducing a double slash.
    BASE=${PREFIX%/}
    SHARE="$BASE/share/qldns"
    MANIFESTDIR="$DESTDIR$SHARE/manifests"
}

# Check every existing ancestor before mkdir/write/remove. A staged /etc symlink
# must not redirect an otherwise innocuous installation into the host's /etc.
check_ancestors() (
    checked_path=$1
    while [ "$checked_path" != / ]; do
        [ ! -L "$checked_path" ] || die "refusing symlink in destination: $checked_path"
        checked_path=${checked_path%/*}
        [ -n "$checked_path" ] || checked_path=/
    done
)

ensure_directory() (
    check_ancestors "$1"
    if [ -e "$1" ]; then
        [ -d "$1" ] || die "destination is not a directory: $1"
    else
        mkdir -p "$1"
        chmod "${2:-755}" "$1"
    fi
)

ensure_regular_destination() (
    check_ancestors "$1"
    [ ! -e "$1" ] || [ -f "$1" ] || die "destination is not a regular file: $1"
)

matches_receipt() (
    receipt=$1
    logical=$2
    target="$DESTDIR$logical"
    [ -f "$receipt" ] && [ ! -L "$receipt" ] && [ -f "$target" ] || exit 1
    while read -r crc size installed extra; do
        [ "$installed" = "$logical" ] || continue
        [ -z "$extra" ] || exit 1
        set -- $(cksum < "$target")
        [ "$crc" = "$1" ] && [ "$size" = "$2" ]
        exit $?
    done < "$receipt"
    exit 1
)

# Keep an existing modified service definition or binary under operator control.
# Identical files are safe to adopt, including after a partially failed install.
install_managed() (
    source=$1
    logical=$2
    mode=$3
    old_receipt=$4
    new_receipt=$5
    target="$DESTDIR$logical"
    ensure_directory "${target%/*}"
    ensure_regular_destination "$target"
    if [ -e "$target" ] && ! cmp -s "$source" "$target"; then
        matches_receipt "$old_receipt" "$logical" || die "refusing to overwrite untracked or modified file: $target"
    fi
    temporary=$(mktemp "$target.tmp.XXXXXX")
    trap 'rm -f "$temporary"' EXIT HUP INT TERM
    cat "$source" > "$temporary"
    chmod "$mode" "$temporary"
    mv -f "$temporary" "$target"
    set -- $(cksum < "$target")
    printf '%s %s %s\n' "$1" "$2" "$logical" >> "$new_receipt"
)

render_template() {
    sed -e "s|@PREFIX@|$BASE|g" -e "s|@SYSCONFDIR@|$SYSCONFDIR|g" "$1" > "$2"
}

component_path_allowed() {
    case "$2" in
        "$BASE/bin/qldns-$1"|"$SYSCONFDIR/$1.json.example"|\
        "$SHARE/systemd/qldns-$1.service"|"$SHARE/openrc/qldns-$1"|\
        "/etc/systemd/system/qldns-$1.service"|"/etc/init.d/qldns-$1") return 0 ;;
    esac
    [ "$1" != server ] || [ "$2" != "$SYSCONFDIR/zones.json.example" ] || return 0
    case "$2" in
        "$BASE/share/doc/qldns-$1/LICENSE"|"$BASE/share/doc/qldns-$1/ATTRIBUTION.md"|\
        "$BASE/share/doc/qldns-$1/SOURCE.md"|\
        "$BASE/share/doc/qldns-$1/QLDNS_INSTALL.md"|"$BASE/share/doc/qldns-$1/QLDNS.md"|\
        "$BASE/share/doc/qldns-$1/BUILD_INFO.json"|"$BASE/share/doc/qldns-$1/THIRD_PARTY.json") return 0 ;;
        "$BASE/share/doc/qldns-$1/licenses/"*)
            validate_logical_path "$2"
            return 0 ;;
    esac
    return 1
}
