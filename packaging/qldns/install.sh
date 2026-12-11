#!/bin/sh
# SPDX-License-Identifier: CPAL-1.0
# Quantum Leap. Original Developer: Blaine Bouvier, Copyright (c) 2026.
set -eu
set -f
umask 022
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$SCRIPT_DIR/common.sh"

usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]
  --prefix PATH        Executables/data prefix (default: /usr/local)
  --sysconfdir PATH    Dedicated config directory (default: /etc/qldns)
  --destdir PATH       Stage beneath PATH; never touches host users/services
  --component NAME    client, server, or both (default: package contents)
  --init NAME         systemd, openrc, none, or auto (default: auto)
  --no-user           Do not create the optional qldns service account
  --help              Show this help

Only .json.example templates are installed. Existing configurations and keys
are never generated or replaced. Services are never started or enabled.
EOF
}

PREFIX=/usr/local
SYSCONFDIR=/etc/qldns
DESTDIR=
package_component
INIT=auto
CREATE_USER=yes
while [ "$#" -gt 0 ]; do
    case "$1" in
        --prefix|--sysconfdir|--destdir|--component|--init)
            [ "$#" -ge 2 ] || die "missing value for $1"
            case "$1" in
                --prefix) PREFIX=$2 ;; --sysconfdir) SYSCONFDIR=$2 ;;
                --destdir) DESTDIR=$2 ;; --component) COMPONENT=$2 ;; --init) INIT=$2 ;;
            esac
            shift 2 ;;
        --no-user) CREATE_USER=no; shift ;;
        --help|-h) usage; exit 0 ;;
        *) die "unknown option: $1" ;;
    esac
done
validate_options
case "$INIT" in systemd|openrc|none|auto) ;; *) die "invalid --init: $INIT" ;; esac
if [ "$INIT" = auto ]; then
    if [ -n "$DESTDIR" ]; then INIT=none
    elif [ -d /run/systemd/system ]; then INIT=systemd
    elif command -v openrc-run >/dev/null 2>&1; then INIT=openrc
    else INIT=none
    fi
fi
REAL_ROOT=no
if [ -z "$DESTDIR" ] && [ "$(id -u)" -eq 0 ]; then REAL_ROOT=yes; fi
if [ -z "$DESTDIR" ] && [ "$INIT" != none ] && [ "$REAL_ROOT" != yes ]; then
    die "installing init services requires root or --destdir"
fi
for utility in cmp cksum mktemp sed; do
    command -v "$utility" >/dev/null 2>&1 || die "required command is missing: $utility"
done

case "$COMPONENT" in both) COMPONENTS='client server' ;; *) COMPONENTS=$COMPONENT ;; esac
for selected in $COMPONENTS; do
    [ -f "$SCRIPT_DIR/bin/qldns-$selected" ] && [ -x "$SCRIPT_DIR/bin/qldns-$selected" ] ||
        die "missing executable bin/qldns-$selected; use a built QLdns archive"
done
ensure_directory "$MANIFESTDIR"

# No accounts, runtime directories, service-manager calls or chowns on a stage.
if [ "$REAL_ROOT" = yes ] && [ "$CREATE_USER" = yes ]; then
    if ! id qldns >/dev/null 2>&1; then
        if command -v useradd >/dev/null 2>&1 && command -v groupadd >/dev/null 2>&1; then
            if ! getent group qldns >/dev/null 2>&1; then groupadd --system qldns; fi
            NOLOGIN=/usr/sbin/nologin
            [ -x "$NOLOGIN" ] || NOLOGIN=/sbin/nologin
            useradd --system --gid qldns --home-dir /nonexistent --no-create-home --shell "$NOLOGIN" qldns
        elif command -v adduser >/dev/null 2>&1 && command -v addgroup >/dev/null 2>&1; then
            if ! getent group qldns >/dev/null 2>&1; then addgroup -S qldns; fi
            adduser -S -D -H -h /nonexistent -s /sbin/nologin -G qldns qldns
        else
            die "cannot create qldns account; create it manually and use --no-user"
        fi
    fi
fi
CONFIG_NEW=no
[ -e "$DESTDIR$SYSCONFDIR" ] || CONFIG_NEW=yes
ensure_directory "$DESTDIR$SYSCONFDIR" 750
if [ "$REAL_ROOT" = yes ] && [ "$CONFIG_NEW" = yes ] && id qldns >/dev/null 2>&1; then
    chgrp qldns "$SYSCONFDIR"
fi

WORK=$(mktemp -d "$MANIFESTDIR/.install.XXXXXX")
trap 'rm -rf "$WORK"' EXIT HUP INT TERM
for selected in $COMPONENTS; do
    OLD="$MANIFESTDIR/$selected.list"
    ensure_regular_destination "$OLD"
    NEW="$WORK/$selected.list"
    : > "$NEW"
    install_managed "$SCRIPT_DIR/bin/qldns-$selected" "$BASE/bin/qldns-$selected" 755 "$OLD" "$NEW"
    render_template "$SCRIPT_DIR/config/$selected.json.example" "$WORK/$selected.json.example"
    install_managed "$WORK/$selected.json.example" "$SYSCONFDIR/$selected.json.example" 644 "$OLD" "$NEW"
    if [ "$selected" = server ]; then
        install_managed "$SCRIPT_DIR/config/zones.json.example" "$SYSCONFDIR/zones.json.example" 644 "$OLD" "$NEW"
    fi
    render_template "$SCRIPT_DIR/systemd/qldns-$selected.service.in" "$WORK/qldns-$selected.service"
    render_template "$SCRIPT_DIR/openrc/qldns-$selected.in" "$WORK/qldns-$selected"
    install_managed "$WORK/qldns-$selected.service" "$SHARE/systemd/qldns-$selected.service" 644 "$OLD" "$NEW"
    install_managed "$WORK/qldns-$selected" "$SHARE/openrc/qldns-$selected" 755 "$OLD" "$NEW"
    case "$INIT" in
        systemd) install_managed "$WORK/qldns-$selected.service" "/etc/systemd/system/qldns-$selected.service" 644 "$OLD" "$NEW" ;;
        openrc) install_managed "$WORK/qldns-$selected" "/etc/init.d/qldns-$selected" 755 "$OLD" "$NEW" ;;
    esac
    # Keep ownership records for a previously selected init system, so switching
    # init modes does not leave an untracked unit behind at uninstall time.
    if [ -f "$OLD" ]; then
        while read -r crc size installed extra; do
            [ -z "$extra" ] && component_path_allowed "$selected" "$installed" || die "invalid install receipt: $OLD"
            case "$installed" in
                /etc/systemd/system/*|/etc/init.d/*)
                    if ! matches_receipt "$NEW" "$installed"; then
                        printf '%s %s %s\n' "$crc" "$size" "$installed" >> "$NEW"
                    fi ;;
            esac
        done < "$OLD"
    fi
    DOCDIR="$BASE/share/doc/qldns-$selected"
    for doc in LICENSE ATTRIBUTION.md SOURCE.md BUILD_INFO.json THIRD_PARTY.json; do
        [ ! -f "$SCRIPT_DIR/$doc" ] || install_managed "$SCRIPT_DIR/$doc" "$DOCDIR/$doc" 644 "$OLD" "$NEW"
    done
    for doc in QLDNS_INSTALL.md QLDNS.md; do
        [ ! -f "$SCRIPT_DIR/docs/$doc" ] || install_managed "$SCRIPT_DIR/docs/$doc" "$DOCDIR/$doc" 644 "$OLD" "$NEW"
    done
    if [ -d "$SCRIPT_DIR/licenses" ]; then
        # Packaging accepts only safe relative names; a line-oriented list is enough.
        find "$SCRIPT_DIR/licenses" -type f -print | LC_ALL=C sort > "$WORK/notices.list"
        while IFS= read -r notice; do
            relative=${notice#"$SCRIPT_DIR/"}
            validate_logical_path "/$relative"
            install_managed "$notice" "$DOCDIR/$relative" 644 "$OLD" "$NEW"
        done < "$WORK/notices.list"
    fi
    chmod 644 "$NEW"
    mv -f "$NEW" "$OLD"
done
printf 'Installed QLdns %s under %s%s (init: %s).\n' "$COMPONENT" "$DESTDIR" "$PREFIX" "$INIT"
printf 'Configure %s, check the configuration, then explicitly enable/start the service.\n' "$SYSCONFDIR"
if [ -n "$DESTDIR" ]; then
    printf 'Staged install: no host users, runtime directories or services were changed.\n'
fi
