# QLDNS/1: native Quantum Leap name resolution

QLdns maps a logical QL authority such as `demo.ql:443` to numeric endpoints,
a server identity and the exact QLH1 profile required to connect. The native
applications live in [QLdns-server](https://github.com/WebWalker3D/QLdns-server)
and [QLdns-client](https://github.com/WebWalker3D/QLdns-client). This repository
supplies the shared wire implementation and record validation, on top of QLS6.
The application repositories pin its exact Git revision.

## Connection flow and trust

1. A QL-aware application extracts the authority from `ql://demo.ql/path`.
2. It asks the local QLdns client through a Unix socket or stdin/stdout RPC.
3. The client checks its monotonic TTL cache, then contacts a configured numeric
   resolver endpoint when needed. Its resolver ML-DSA public-key pin is installed
   out of band; ordinary DNS and first-contact trust are not used.
4. The authoritative server supplies a record over suite-2 QLS6. The client
   verifies the response version, query ID, authority, TTL, endpoints and profile.
5. The application opens a separate QL connection to the returned content endpoint,
   authenticates its returned server key, and checks its QLH1 application profile.

The resolver's authority includes choosing the content server key. A compromised
trusted resolver can therefore misdirect its names. Install bootstrap pins through
a channel the operator trusts. The network never controls local executable paths,
configuration paths, client private keys or browser runtime selection.

QLdns is an application name service, not a DNS wire-format replacement. Installing
it does not edit `/etc/resolv.conf`, NSS, systemd-resolved or browser HTTPS behavior.
Port 5354 is a configurable default, not an IANA-assigned QLdns service port.
Numeric bootstrap and content endpoints support IPv4 and IPv6; the present
resolver carrier is UDP. Logical QLH1 authorities use DNS-label names, including
ASCII IDNA A-labels; literal IPv6 logical authorities are not supported by QCS.

## Public read admission

Each resolver client generates its own ML-DSA-65 identity. Before QLS6 begins,
the server accepts a bounded public-key advertisement:

| Field | Encoding |
| --- | --- |
| Magic | 8 bytes `QLDNSP1\0` |
| Kind | 1 byte: PROBE=1, COOKIE=2, KEY=3, READY=4 |
| Nonce | 16 random bytes |
| Key hash | 32 bytes SHA-256 of the reader's public key |
| Cookie | 8-byte big-endian issue time plus 32-byte HMAC-SHA256 |

PROBE carries a zero cookie; PROBE, COOKIE and READY are 97 bytes. The MAC domain
is `QLdns/public-key-cookie/v1\0` and binds address family, source IP, source port,
nonce, key hash and issue time. Cookies older than 30 seconds or from the future
are rejected. KEY appends a one-byte zero-based fragment index and 768, 768 or
416 key bytes. All three fragments must agree and hash to the advertised key.
Pending assembly expires after five seconds.

The advertisement grants public **read** access only. The subsequent unchanged
QLS6 handshake proves possession of that client key and authenticates the pinned
server key. There is no shared guest private key, trust-on-first-use or suite
downgrade. The advertisement itself exposes the public client identity/hash and
timing; lookup authorities travel inside encrypted QLS6. Ordinary outer addresses,
packet lengths and timing remain visible.

Pending keys and active workers share a configured global/per-IP capacity limit
(defaults 64/8). Every worker has a 64-datagram bounded queue and an absolute
lifetime. Prelude responses have global/per-IP token buckets; new cryptographic
admissions have separate 16/s global and 4/s per-IP sustained budgets (bursts
32/8). Existing QLS6 admission, retransmission and record limits still apply.
These bounds constrain resource use; they are not a public-Internet DDoS guarantee.

## Encrypted application framing

One request and one response use opposite halves of one interactive QLS6 stream.
Each frame is `QLDNS/1\0` (8 bytes), a four-byte big-endian payload length, then
UTF-8 JSON. Request payloads are at most 4096 bytes; responses at most 32768.
Offsets must be contiguous and FIN must follow exactly the declared frame.
The client sends a Direct receipt containing `QLDNS/1\0ACK` and SHA-256 of the
response body. Receipt cleanup is bounded; a verified read answer remains usable
if the final receipt is lost. A fresh query gets a fresh session and identity nonce.

This first implementation uses one query per session. The local daemon/RPC process
cache avoids repeated network handshakes for cache hits. It does not claim a DNS
throughput or WAN latency advantage over other name services.

## JSON request and response

Request fields are exact; unknown fields and malformed values fail closed:

```json
{"version":1,"id":"b22db0936078ec587172c752a64a87054","authority":"demo.ql:443"}
```

The client CLI accepts a bare name or `ql://` URL. Authority names are lowercase,
at most 253 characters, with 1..63-character labels containing letters, digits
and interior hyphens. Port is 1..65535 and defaults to 443. The network/IPC request
must already use canonical `name:port`. Paths, queries and fragments are omitted.

An `ok` response has the following shape. Placeholder key/scope values below must
be replaced with the actual QCS public key and profile; `check` rejects placeholders.

```json
{
  "version": 1,
  "id": "b22db0936078ec587172c752a64a87054",
  "status": "ok",
  "authority": "demo.ql:443",
  "ttl": 60,
  "serial": 1,
  "record": {
    "authority": "demo.ql:443",
    "ttl": 60,
    "record_revision": 1,
    "endpoints": [{"address":"127.0.0.1","port":49444}],
    "crypto_suite": 2,
    "server_public_key": "BASE64_OF_1952_BYTE_ML_DSA_PUBLIC_KEY",
    "profile": {
      "service": "qcs/site/v1",
      "scope_id": "64_LOWERCASE_HEX_CHARACTERS_FROM_QCS",
      "max_body": 8388608,
      "max_active": 4,
      "deadline_ms": 30000
    }
  }
}
```

There are 1..8 unique usable numeric endpoints. Wildcard/multicast addresses,
IPv6 link-local and mapped IPv6 addresses are rejected. Public keys are canonical
standard base64 encoding of a valid 1952-byte ML-DSA-65 key; suite must be 2.
QLH1 service/scope/limits match the content server exactly. `max_body` is
1..16777216, `max_active` is 1..16, and `deadline_ms` is 1..300000.

Positive TTL is 1..3600 seconds and `record_revision`/zone `serial` are positive.
The response `ttl` is remaining time and cannot exceed the record TTL. A local
cache response receives the current request ID. Answers with less than one whole
second remaining are refreshed. Expired answers are never served on upstream
failure; errors are not positive cache entries.

| Status | Meaning | Record/TTL |
| --- | --- | --- |
| `ok` | Authenticated service record | Record required, TTL 1..3600 |
| `nxdomain` | Authoritative name/port absent | No record, TTL 1..300 |
| `refused` | Name outside configured authoritative zones | No record, TTL 0 |
| `servfail` | Lookup failed | No record, TTL 0 |
| `invalid_request` | Reserved structured request error | No record, TTL 0 |

Malformed framing/JSON may close the request without a structured reply. Neither
client nor server performs recursion, DNS/HTTP fallback or network zone updates.

## Local IPC

Unix sockets use one newline-terminated JSON object in each direction per connection,
with the same 4096/32768 payload bounds. The client daemon limits concurrent IPC
connections to 64, bounds incomplete reads and checks its socket directory.
The read-only socket is mode 0666 in a trusted mode-0755 service directory.
Consumers must verify trusted owner/peer credentials, as the supplied client and
Feather adapter do.

`qldns-client rpc --config PATH` uses the same newline contract on stdin/stdout.
Multiple request lines in one process share a cache; a caller that launches a new
process per lookup gets no cache across processes. Diagnostics go to stderr.
Feather supports both modes and uses a locally configured client identity for QCS.

## Zone operations

The zone file contains `version:1`, a monotonically increasing `serial`, a list
of authoritative suffixes in `zones`, `negative_ttl` and `records`. Label boundaries
are checked: authority over `ql` includes `demo.ql`, not `evilql`. Records must
belong to an authoritative suffix and must be unique by complete authority.

Validate a new file before deployment. Replace it atomically and increment its
serial for changes. The server detects file identity and timestamp changes on
lookup; it retains its last valid zone on invalid or non-increasing updates and
logs the reason. Restarting the server reloads the configured file from disk.
Existing client caches retain a previous answer only until its TTL expires.

## Feather and current boundaries

[Feather PR #1](https://github.com/WebWalker3D/Feather/pull/1) contains the native
`ql://` browser transport and its QLdns integration. Explicit site routes retain
precedence. For dynamic names, it resolves before dispatch, checks TTL and record
changes, and retires previous workers when necessary. It may try another content
endpoint during connection establishment; it never automatically replays a
submitted content request. Resolver errors do not enable stale or HTTP fallback.

QCS 0.2.0 still requires the browser's own provisioned client identity; resolving
its name does not change content admission. QLdns permits public readers but
does not introduce public QCS access, a global name-registration service or
distributed shadow resolvers. Mirrored answers would need independently signed,
expiring records/snapshots: session authentication alone is not transferable proof.

QLdns 0.1.0 is experimental software. Native components and the QL/QCS integration
have tests; the new resolver application has not had an external security audit.
