# QLdns 0.1.0 verification

Date: 2026-12-11. Build toolchain: Rust 1.100.1 on Linux x86-64.

## Source and dependency

The standalone applications pin shared Quantum Leap source commit
`bc5a737f697d48a85f228998c5618ca4e26a4eac` in Cargo.toml and Cargo.lock.
[Shared source review](https://github.com/WebWalker3D/Quantum-Leap/pull/10).
The binaries report their standalone Cargo package version, 0.1.0.

## Executed checks

| Check | Result |
| --- | --- |
| Shared Quantum Leap Rust library | 186 passed, 0 failed; 1 existing CAP_NET_RAW-only test ignored |
| Shared native QLdns transport | Real suite-2 UDP, concurrent distinct reader keys, 12 KB responses, wrong pins, cookie source binding, malformed framing and deadline tests passed |
| Server application | Atomic zone replacement, last-good retention and serial rollback regression passed |
| Client application | 2 cache regressions plus 2 real QL UDP integration tests passed: silent-primary failover, one total deadline, cached ID rebinding and recovery after an uncached timeout |
| Clippy | Shared transport and standalone applications passed with warnings denied |
| Packaging, each standalone repo | 11 tests passed, including native ELF fixtures, staged install/removal, config/key/mode preservation, modified service preservation, unsafe path/receipt rejection, checksums, Debian extraction and two-component coinstallation |
| Standalone portable builds | x86_64-unknown-linux-musl and aarch64-unknown-linux-musl compiled successfully for both components; ELF inspection confirmed static linking and the correct architecture |
| Feather full toolkit-independent suite | 154 total: 151 passed, 3 real Unix-socket cases explicitly skipped because this execution environment denies AF_UNIX creation |
| Real standalone x86-64 static binaries -> Feather worker -> QCS | 6 passed, 0 failed in 19.332 seconds |

The six end-to-end cases exercise document/assets/POST delivery, authenticated
record update and worker replacement, unknown-name refusal, wrong content key,
wrong resolver key and prevention of replay after a lost POST response. The
resolver client was the actual compiled standalone executable using stdin/stdout
IPC. Network resolution and content fetching used separate real encrypted QL
UDP sessions with independent reader/content-client identities.

The final package BUILD_INFO.json records its exact source commit, dependency
notices, target architecture and binary checksums. SHA256SUMS covers packaged
files. SOURCE.md states where the corresponding CPAL source is available.

## Coverage limits

Local native Unix-socket creation is blocked by the execution environment; an
attempt to use the permitted escalation mechanism was rejected by its approval
policy. No bypass was used. The Unix daemon and ownership/deadline logic are
implemented and reviewed; Feather's CI job runs the same six end-to-end cases
with QLDNS_IPC=socket on an ordinary Ubuntu runner. Consult that run for separate
runtime evidence rather than inferring it from stdio tests.

Systemd/OpenRC files and staged installation are tested; service startup on a
real distribution was not performed here. ARM64 artifacts were compiled and
structurally checked but not executed on ARM64 hardware. Static linking removes
a glibc dependency; this is not a test matrix covering every distribution/kernel.
No WAN performance, external security audit or unrestricted public QCS admission
is claimed. QCS 0.2.0 still requires its provisioned browser identity.

## Reproduce

From either standalone repository:

```sh
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
python3 -m unittest discover -s tests -p test_qldns_packaging.py -v
```

From Feather with the optional QCS runtime installed:

```sh
QLDNS_SERVER=/absolute/path/to/qldns-server \
QLDNS_CLIENT=/absolute/path/to/qldns-client \
QLDNS_IPC=stdio \
python tests/qldns_loopback.py -v
```

Use QLDNS_IPC=socket on a host that permits Unix sockets to exercise the native
daemon. Existing Feather browser-renderer CI remains separate from these
transport checks.
