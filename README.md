# QLdns-client 0.1.0

A native local resolver for Quantum Leap applications. It queries pinned QLdns servers over authenticated QL, caches verified answers, and exposes a Unix-socket daemon, a CLI and stdin/stdout RPC for applications such as Feather.

**QLdns-client by Blaine Bouvier — CPAL-1.0.** Experimental software.

## What it does

- Numeric bootstrap endpoints with out-of-band server public-key pins.
- Strict endpoint, authority, server-key, TTL and QLH1 profile validation.
- Positive/negative caching with no expired-answer fallback.
- Resolver failover within one bounded timeout.
- Read-only local Unix socket and bounded newline-JSON RPC.
- Existing Quantum Leap suite 2: ML-KEM-768 + X25519, ML-DSA-65 and AES-256-GCM.
- Compiled Linux executables for x86-64 and ARM64, with static musl packaging,
  systemd/OpenRC definitions and staged installation.

The matching component is [QLdns-server](https://github.com/WebWalker3D/QLdns-server).
The shared implementation is pinned to an exact
[Quantum-Leap](https://github.com/WebWalker3D/Quantum-Leap) commit in Cargo.toml and
Cargo.lock. This repository contains the client application and its CLI;
cryptography and QL framing are shared with the transport.

## Build

Install the pinned Rust 1.100.1 toolchain, then:

```sh
git clone https://github.com/WebWalker3D/QLdns-client.git
cd QLdns-client
cargo build --locked --release
./target/release/qldns-client --help
```

The native executable has no Python runtime dependency. See the
[Linux installation guide](docs/QLDNS_INSTALL.md) for distro prerequisites,
static builds, binary archives, Debian packages and service setup. The optional
archive builder and packaging tests use Python only on the build machine.

## Quick start

```sh
qldns-client init --directory ./client \
  --resolver 127.0.0.1:5354 --server-key /trusted/path/server.pub
qldns-client check --config ./client/client.json
qldns-client query ql://demo.ql/ --config ./client/client.json
```

Obtain the resolver public key through a trusted channel. Keep the source pin outside the destination client directory; init creates its own `resolver.pub` and refuses to overwrite files. Use `--socket /run/qldns/client.sock` when initializing the packaged system service. The example name must exist in the server’s zone.

## Feather integration

[Feather PR #1](https://github.com/WebWalker3D/Feather/pull/1) adds the native
`ql://` browser transport and QLdns resolution. Configure either the local
client socket or the local client executable/configuration in Feather’s QL
registry. Feather uses the answer to open a separate authenticated QCS connection.
See [the protocol, record and IPC guide](docs/QLDNS.md) and
[Feather setup](https://github.com/WebWalker3D/Feather/blob/feat/ql-protocol/docs/QUANTUM_LEAP.md).

QLdns carries names and QL service identity/profile data. It does not modify
ordinary DNS settings. QCS still requires a provisioned browser client identity;
name resolution does not change content-server access policy. Distributed shadow
hosts, public name registration and recursive resolution are future work.

## Tests

```sh
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
python3 -m unittest discover -s tests -p 'test_qldns_packaging.py' -v
```

The shared QL repository tests real encrypted UDP exchanges, concurrent readers,
wrong pins, cookies, framing and deadlines. Feather’s `tests/qldns_loopback.py`
tests the native resolver and actual QCS worker together. Verification details and
actual platform coverage are recorded in [VERIFICATION.md](VERIFICATION.md).

## License and source

[CPAL-1.0](LICENSE), with Blaine Bouvier attribution in [ATTRIBUTION.md](ATTRIBUTION.md).
[Source availability](SOURCE.md) identifies the repositories and exact-version
retrieval process. Third-party notices accompany packaged native binaries.
