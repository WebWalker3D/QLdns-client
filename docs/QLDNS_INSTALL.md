# Installing qldns-client on Linux

This repository ships the native Rust executable **`qldns-client`**. The independent
[QLdns-server](https://github.com/WebWalker3D/QLdns-server) and
[QLdns-client](https://github.com/WebWalker3D/QLdns-client) repositories produce
separate archives and Debian packages that may be installed together. Neither
executable requires Python, a Python environment, OpenSSL, or an installed Rust
toolchain. Python 3.9 or newer is used only by the optional archive builder and
packaging tests. The shell installer uses standard Linux utilities (`sh`, `sed`,
`cmp`, `cksum`, `mktemp`, `find`, `sort`, `mkdir`, `chmod`, `mv`, `rm`, and `rmdir`).

`qldns-server` publishes an authoritative zone over Quantum Leap. `qldns-client`
caches authenticated answers and offers a read-only local resolution interface.
This does not replace `/etc/resolv.conf`, ordinary DNS, or the independent
authentication of the content service returned by a lookup.

## Choose a build

| Build | Intended use | Runtime constraint |
| --- | --- | --- |
| `x86_64-unknown-linux-musl` | Portable x86-64 Linux archive | Static ELF; compatible CPU and Linux kernel |
| `aarch64-unknown-linux-musl` | Portable 64-bit ARM Linux archive | Static ELF; compatible CPU and Linux kernel |
| `x86_64-unknown-linux-gnu` | Native build on an x86-64 glibc distribution | Compatible glibc and other libraries from that build |
| `aarch64-unknown-linux-gnu` | Native build on a 64-bit ARM glibc distribution | Compatible glibc and other libraries from that build |

Prefer the static musl archive when the same artifact must run on both glibc
systems and Alpine. Static linking removes the libc loader requirement; it does
not emulate another CPU or remove Linux kernel requirements. The package builder
checks the ELF architecture and refuses a musl payload with a program interpreter
or shared-library dependency. Build for the deployment CPU architecture and do
not use `-C target-cpu=native` for a generally distributed artifact.

These are build and installation recipes, **not a tested distribution matrix**.
Actual validation must identify the target, toolchain, host, and services exercised.
In particular, testing a staging directory does not test systemd/OpenRC startup,
SELinux policy, an Alpine runtime, or a second architecture. Rust documents its
own target support and C runtime linkage separately:
[platform support](https://doc.rust-lang.org/rustc/platform-support.html) and
[static/dynamic runtimes](https://doc.rust-lang.org/reference/linkage.html#static-and-dynamic-c-runtimes).

## Build dependencies by distribution

Run the row for the build host, from a normal user account with administrative
access for package installation. These packages provide the native linker,
headers, source retrieval, HTTPS certificate roots, and optional Python packaging
helper. The project uses Rust cryptographic implementations; no OpenSSL development
package or Python crypto package is required for the native executables.

| Distribution family | Build-host prerequisites |
| --- | --- |
| Debian / Ubuntu | `sudo apt-get update` followed by `sudo apt-get install --yes build-essential curl ca-certificates git python3 binutils` |
| Fedora | `sudo dnf install --assumeyes gcc glibc-devel make curl ca-certificates git python3 binutils` |
| RHEL / Rocky / AlmaLinux | `sudo dnf install --assumeyes gcc glibc-devel make curl ca-certificates git python3 binutils` |
| openSUSE Leap / Tumbleweed | `sudo zypper install --no-confirm gcc glibc-devel make curl ca-certificates git-core python3 binutils` |
| Arch Linux | `sudo pacman -Syu --needed base-devel curl ca-certificates git python binutils` |
| Alpine Linux | `sudo apk add build-base curl ca-certificates git python3 binutils` (omit `sudo` when using a root shell) |

Use the project's Rust 1.100.1 toolchain so that the Rust 2024 edition and the
locked dependency versions are supported. A distribution's older Rust package
may not be sufficient. Install Rust as the build user:

```sh
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs -o /tmp/qldns-rustup-init.sh
sh /tmp/qldns-rustup-init.sh -y --profile minimal --default-toolchain 1.100.1
. "$HOME/.cargo/env"
rustup toolchain install 1.100.1 --profile minimal
rustc --version
cargo --version
```

The official [Rust installation instructions](https://www.rust-lang.org/tools/install)
explain `rustup`. The archive builder collects both crate notices and the Rust
toolchain's license files; keep those installed with the toolchain. The initial
build downloads locked crates, and packaging then reads Cargo metadata offline.

For OpenRC integration, install OpenRC using the distribution's package manager if
it is not already the init system. For systemd integration, use the distribution's
normal systemd installation. Installing the archive itself does not replace or
install an init system.

### Native source build

From this repository's checkout:

```sh
QLDNS_TARGET=$(rustc -vV | sed -n 's/^host: //p')
cargo build --locked --release --target "$QLDNS_TARGET" \
  --bin qldns-client
"target/$QLDNS_TARGET/release/qldns-client" --help
python3 tools/package_qldns.py \
  --binary-dir "target/$QLDNS_TARGET/release" \
  --target "$QLDNS_TARGET" --output-dir dist/qldns
```

The builder accepts the four targets in the table above. A GNU build should be
built against the oldest deployment environment you intend to support, or be
replaced by a static musl build. Do not infer an older glibc compatibility floor
from the Rust target name alone.

### Static musl build for glibc and Alpine

This recipe uses the same CPU architecture as the build host. Rust ships the
musl startup objects and libraries needed by this project's Rust-only dependency
graph. Its bundled `rust-lld` linker avoids requiring a separate musl cross C
toolchain on Fedora, RHEL, or openSUSE. Rust documents this behavior under
[link-self-contained](https://doc.rust-lang.org/rustc/codegen-options/index.html#link-self-contained).

```sh
case "$(uname -m)" in
  x86_64) QLDNS_TARGET=x86_64-unknown-linux-musl ;;
  aarch64) QLDNS_TARGET=aarch64-unknown-linux-musl ;;
  *) printf 'Choose a supported target architecture.\n' >&2; exit 1 ;;
esac
rustup target add "$QLDNS_TARGET"
QLDNS_RUST_HOST=$(rustc -vV | sed -n 's/^host: //p')
QLDNS_LINKER="$(rustc --print sysroot)/lib/rustlib/$QLDNS_RUST_HOST/bin/rust-lld"
RUSTFLAGS="-C linker=$QLDNS_LINKER -C linker-flavor=ld.lld -C link-self-contained=yes -C target-feature=+crt-static" \
  cargo build --locked --release --target "$QLDNS_TARGET" \
  --bin qldns-client
"target/$QLDNS_TARGET/release/qldns-client" --help
python3 tools/package_qldns.py \
  --binary-dir "target/$QLDNS_TARGET/release" \
  --target "$QLDNS_TARGET" --output-dir dist/qldns
```

Use an official rustup toolchain that includes `rust-lld`. If a downstream
toolchain omits it, install that toolchain's linker component or use the official
toolchain. For Debian/Ubuntu, an alternative native musl linker is available with
`sudo apt-get install --yes musl-tools`, and Fedora provides `musl-gcc`. These
packages are optional for the self-contained recipe above.

The `.tar.gz` contains this component in `bin/`, `install.sh`, `uninstall.sh`, their shared shell
helper, service templates, JSON examples, installation documentation, `LICENSE`,
`ATTRIBUTION.md`, `SOURCE.md`, dependency/toolchain notices, `THIRD_PARTY.json`, `BUILD_INFO.json`,
and a checksum inventory. An adjacent `.sha256` file covers the archive. Set
`SOURCE_DATE_EPOCH` when reproducible archive timestamps are required. Checksums
detect changed bytes; they are not a substitute for obtaining artifacts through
an authenticated release channel.

## Install a binary archive

Substitute the artifact name actually produced:

```sh
cd dist/qldns
sha256sum -c qldns-client-0.1.0-x86_64-unknown-linux-musl.tar.gz.sha256
tar -xzf qldns-client-0.1.0-x86_64-unknown-linux-musl.tar.gz
cd qldns-client-0.1.0-x86_64-unknown-linux-musl
sha256sum -c SHA256SUMS
sudo ./install.sh --init systemd
```

The defaults are `/usr/local/bin`, `/etc/qldns`, and this archive's `client`
component. The local Cargo package name selects which binary the packager includes;
it does not require the other repository's executable. The archive records that
identity in `COMPONENT`; its installer and uninstaller default to that component
and reject requests to manage another one. Install the separate client archive
on a browsing machine, the server archive on an authority, or install both
archives for a local demonstration. `--init openrc` installs OpenRC
scripts; `--init none` installs the executables and rendered service templates
without registering an init service. `--init auto` detects the live init system
and uses `none` for a staged installation.

The installer writes only `*.json.example` templates in the configuration
directory. It **never generates or replaces configured JSON files or private
keys, and never starts or enables a service**. Real root installations create the
optional system account `qldns`, unless `--no-user` is supplied. Existing accounts
are preserved. If that account is managed centrally, provision both its user and
group first. A newly created configuration directory is mode `0750`, with group
`qldns` when available; existing directory permissions remain unchanged.

The service templates run as `qldns:qldns`. Systemd applies a read-only filesystem,
empty capability set, no new privileges, private temporary/device namespaces,
and network address-family restrictions that permit Unix, IPv4, and IPv6
sockets. The default authority uses unprivileged UDP port 5354. To use a port
below 1024, the operator must deliberately adjust the capability policy or
redirect traffic; the supplied service does not have bind-service capability.

Keep the unpacked archive for a later `uninstall.sh` invocation. The installer
records checksums for the files it manages. It refuses to overwrite an untracked
or modified executable/service file with different bytes. For service
customizations, prefer a systemd drop-in and retain the managed unit unchanged.

### Custom prefix and non-root staging

```sh
./install.sh --prefix /opt/qldns --sysconfdir /etc/qldns \
  --init systemd --destdir "$PWD/stage"
"$PWD/stage/opt/qldns/bin/qldns-client" --help
./uninstall.sh --prefix /opt/qldns --sysconfdir /etc/qldns \
  --destdir "$PWD/stage"
```

`--destdir` is an absolute staging directory, not part of the paths written into
service files. A staged install never creates users, changes host ownership,
creates `/run/qldns`, reloads a service manager, or starts/enables a service. It
works as a normal user. Symlinks in destination paths and path traversal are
rejected. `--prefix` and `--sysconfdir` must use absolute paths containing only
letters, digits, `/`, `_`, `-`, and `.`; this keeps service command rendering
unambiguous. A staging directory may contain spaces.

A non-root live install is also possible with a user-writable prefix and config
directory and `--init none`. Run the foreground commands yourself, with a socket
path in a directory that you own. The system service policy expects configuration
outside home directories and the default socket under `/run/qldns`.

## Configure and start

The following sections cover the complete resolver deployment. Run each
component's commands on a machine where that separate component is installed.
The two components share `/etc/qldns` but have different identity/config names,
service files, documentation directories, and installation receipts.

### Authoritative server

For a local demonstration, initialize an empty `ql` zone on loopback:

```sh
sudo qldns-server init --directory /etc/qldns --listen 127.0.0.1:5354
sudo chown qldns:qldns /etc/qldns/server.seed
sudo chmod 0600 /etc/qldns/server.seed
sudo chgrp qldns /etc/qldns
sudo chmod 0750 /etc/qldns
sudo -u qldns qldns-server check --config /etc/qldns/server.json
```

`init` uses no-overwrite creation; it will not rotate an existing identity or
replace a configured zone. It produces `server.seed`, `server.pub`, `server.json`,
and `zones.json`. Public deployment requires an explicitly chosen numeric listen
address and a UDP firewall rule for the configured port. A wildcard listen such
as `0.0.0.0:5354` is not an address that clients can use as a bootstrap endpoint.

The sample server JSON is:

```json
{
  "version": 1,
  "listen": "127.0.0.1:5354",
  "identity": "/etc/qldns/server.seed",
  "zone": "/etc/qldns/zones.json",
  "max_sessions": 64,
  "per_ip_sessions": 8,
  "timeout_ms": 10000
}
```

Populate `zones.json` with the records described in [QLDNS.md](QLDNS.md). The
packaged empty zone intentionally contains no fabricated endpoint or public key.
Each published service record needs its actual independent content-server public
key and profile. The authoritative resolver's public key authenticates the name
answer; it is not the content server's identity. Invalid zone changes retain the
last valid loaded zone while the server reports the problem.

For systemd:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now qldns-server.service
sudo systemctl status qldns-server.service
```

For OpenRC:

```sh
sudo rc-update add qldns-server default
sudo rc-service qldns-server start
```

### Local client

Obtain the resolver's `server.pub` from its operator through an authenticated
channel. Keep that input file outside the intended `/etc/qldns/resolver.pub`
destination; client `init` copies it there without overwriting existing files.
Do not obtain the pin from the unauthenticated resolver endpoint itself. For a
same-machine demonstration, use the server's already generated public file:

```sh
sudo qldns-client init --directory /etc/qldns \
  --resolver 127.0.0.1:5354 --server-key /etc/qldns/server.pub \
  --socket /run/qldns/client.sock
sudo chown qldns:qldns /etc/qldns/client.seed
sudo chmod 0600 /etc/qldns/client.seed
sudo chgrp qldns /etc/qldns
sudo chmod 0750 /etc/qldns
sudo -u qldns qldns-client check --config /etc/qldns/client.json
```

For a separate client machine, replace `--server-key /etc/qldns/server.pub` with
the path to the authenticated public-key file you received. Specify `--socket`
explicitly for a system service: without it, `init` selects `client.sock` in the
configuration directory. Run `check` as the service user after changing key
ownership; private-key checks enforce the invoking user's ownership rules.

Each client gets its own identity. No shared reader private key is distributed.
Resolvers are configured with numeric addresses and an out-of-band public-key
pin. Equivalent failovers may be added as additional `resolvers` entries.

```json
{
  "version": 1,
  "identity": "/etc/qldns/client.seed",
  "socket": "/run/qldns/client.sock",
  "resolvers": [
    {
      "address": "127.0.0.1:5354",
      "server_public_key": "/etc/qldns/resolver.pub"
    }
  ],
  "timeout_ms": 5000,
  "cache_entries": 1024
}
```

For systemd:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now qldns-client.service
qldns-client resolve ql://demo.ql/ --socket /run/qldns/client.sock
```

For OpenRC:

```sh
sudo rc-update add qldns-client default
sudo rc-service qldns-client start
qldns-client resolve ql://demo.ql/ --socket /run/qldns/client.sock
```

The service manager creates `/run/qldns` owned by `qldns:qldns`, mode `0755`.
The daemon creates `client.sock` mode `0666`, allowing local applications to
request public read-only resolution. Other users cannot replace entries in the
directory. No zone update, private key, or remote administrative command is
available through that socket. Do not make the parent directory world-writable.
The empty demonstration zone returns `nxdomain` until real records are added.

If you use a different socket path with systemd, also adjust `RuntimeDirectory`
and the unit's writable path policy through an operator-maintained drop-in. Both
init templates assume the default `/run/qldns/client.sock` location.

### Foreground and restricted-environment use

To run without an init system, first create a private configuration and an owned
runtime directory, and choose that directory's socket path during client `init`:

```sh
qldns-server serve --config /path/to/server.json
qldns-client daemon --config /path/to/client.json
```

Where the environment forbids creating Unix sockets, the native client also
offers `qldns-client rpc --config /path/to/client.json`: newline-delimited JSON
requests on stdin and responses on stdout. Configure Feather's QLdns subprocess
adapter with that binary/config pair. `qldns-client query ql://demo.ql/ --config
/path/to/client.json` performs a direct diagnostic lookup. These alternatives
still authenticate the resolver over Quantum Leap and do not need Python to run
the native QLdns process. Consult the protocol/Feather documentation for the IPC
message format and application-side settings.

## Optional Debian/Ubuntu package

Install `dpkg` on the packaging host if `dpkg-deb` is absent:

```sh
sudo apt-get install --yes dpkg
python3 tools/package_qldns.py \
  --binary-dir target/x86_64-unknown-linux-musl/release \
  --target x86_64-unknown-linux-musl --output-dir dist/qldns --deb
sudo apt install ./dist/qldns/qldns-client_0.1.0-1_amd64.deb
```

For aarch64, select `aarch64-unknown-linux-musl`; the package architecture is
`arm64`. This builder accepts static binaries for `.deb` output. It deliberately
does not guess shared-library dependency versions for a GNU binary built on a
different distribution.

The package installs `/usr/bin/qldns-client`, its systemd unit in
`/usr/lib/systemd/system`, examples and notices under `/usr/share/doc/qldns-client`,
and its OpenRC template under `/usr/share/qldns/openrc`. Server and client package
payloads have no overlapping regular files and may be installed together. Their
configuration steps create
the `qldns` account and a new `/etc/qldns` directory when needed. Configuration and
key files are generated only by the operator's explicit `init` command. No service
is started, enabled, or automatically restarted during install or upgrade. Use
the configuration/start instructions above after reviewing the files.

The package's sole declared runtime package dependency is `adduser`; the payload
executable is static. The service manager is an operator choice. This is a
direct binary package, not a claim of Debian archive policy review or a complete
Debian source-package workflow. Do not overlay the tar installer and `.deb` onto
the same files; select one installation method for a given prefix.

## Upgrade and removal

Before upgrading, back up configuration and keys, stop the selected service, and
install the replacement native build. The archive installer preserves active
configuration, key files and modified managed files. Validate the existing
configuration with the new binary, then restart the service explicitly.

For a systemd archive installation:

```sh
sudo systemctl disable --now qldns-client.service
sudo ./uninstall.sh
sudo systemctl daemon-reload
```

For OpenRC:

```sh
sudo rc-service qldns-client stop
sudo rc-update del qldns-client default
sudo ./uninstall.sh
```

Pass the same `--prefix`, `--sysconfdir`, and `--destdir` used during installation.
Uninstall removes only recorded binaries, service files, examples and package
documentation whose checksums still match. It preserves modified installation
files, every active configuration/key/data file, and the `qldns` account. It never
executes a service-manager command, so stop/disable live services first. A
component-only uninstall preserves the other component and its notices. Each
component's notices live under its own `share/doc/qldns-client` or
`share/doc/qldns-server` directory.

For a `.deb` installation, stop/disable the configured services first, then use
`sudo apt remove qldns-client`. Operator-created `/etc/qldns` files and the account remain
even if the package is purged. Remove retained keys/data manually only after
deciding that they are no longer needed.

## Verification and operating notes

From a source checkout, run the staged packaging suite with:

```sh
python3 -m unittest discover -s tests -p test_qldns_packaging.py -v
```

These tests compile tiny native ELF fixtures, exercise real archive extraction
and optional `dpkg-deb` output, run installed executable paths, and check that
staged installation/removal preserves data and cannot call host user/service
management utilities. They do not replace end-to-end tests of the actual Rust
resolver or live service-manager tests. Compilation of static fixtures requires
the host's static libc development files; only static archive tests are skipped
when those are unavailable.

On a deployment machine, check `qldns-server --version`, `qldns-client --version`,
both `check` commands, a known successful lookup, an unknown name, and the socket
owner/modes. Keep the pinned resolver public key and the service records under
operator control. In a distribution with SELinux/AppArmor or other local policy,
apply the local policy needed for the chosen executable/config/socket paths and
UDP port. The package does not disable those protections or install a universal
distribution-specific policy.
