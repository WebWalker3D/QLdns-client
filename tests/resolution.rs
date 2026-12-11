// SPDX-License-Identifier: CPAL-1.0
// Copyright (c) 2026 Blaine Bouvier. All Rights Reserved.
//! Standalone client tests against actual pinned, suite-2 QLS6 UDP authorities.

use qldns_client::client::{Client, Config, Resolver};
use quantum_leap::{
    crypto, files,
    qldns::{
        self,
        protocol::{Request, Response, Status},
        transport::{self, Limits},
    },
};
use std::{
    fs, io,
    net::{SocketAddr, UdpSocket},
    os::unix::fs::PermissionsExt,
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

const AUTHORITY_SEED: [u8; 32] = [91; 32];

struct Fixture {
    directory: PathBuf,
    client: Client,
}

impl Fixture {
    fn new(addresses: &[SocketAddr], timeout_ms: u64) -> Self {
        let random = crypto::generate_seed().unwrap();
        let suffix = u128::from_be_bytes(random[..16].try_into().unwrap());
        let directory = std::env::temp_dir().join(format!(
            "qldns-client-resolution-{}-{suffix:032x}",
            std::process::id()
        ));
        fs::create_dir(&directory).unwrap();
        fs::set_permissions(&directory, fs::Permissions::from_mode(0o700)).unwrap();
        // Generate an independent client identity using the public provisioning
        // helper. Bootstrap pins are supplied out of band in an ordinary config.
        qldns::keygen(
            &directory.join("client.seed"),
            &directory.join("client.pub"),
        )
        .unwrap();
        let public = crypto::public_key(&crypto::identity(&AUTHORITY_SEED).unwrap());
        files::write_new(&directory.join("resolver.pub"), &public, 0o644).unwrap();
        let config = Config {
            version: 1,
            identity: "client.seed".into(),
            socket: "client.sock".into(),
            resolvers: addresses
                .iter()
                .map(|address| Resolver {
                    address: address.to_string(),
                    server_public_key: "resolver.pub".into(),
                })
                .collect(),
            timeout_ms,
            cache_entries: 8,
        };
        let config_path = directory.join("client.json");
        qldns::write_json(&config_path, &config).unwrap();
        let client = Client::load(&config_path).unwrap();
        Self { directory, client }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.directory).unwrap();
    }
}

struct Authority {
    stop: Arc<AtomicBool>,
    calls: Arc<AtomicUsize>,
    worker: Option<JoinHandle<io::Result<()>>>,
}

impl Authority {
    fn start(socket: UdpSocket) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let calls = Arc::new(AtomicUsize::new(0));
        let worker_stop = Arc::clone(&stop);
        let handler_calls = Arc::clone(&calls);
        let handler = Arc::new(move |bytes: Vec<u8>| -> io::Result<Vec<u8>> {
            let request = Request::decode(&bytes)?;
            handler_calls.fetch_add(1, Ordering::SeqCst);
            serde_json::to_vec(&Response {
                version: 1,
                id: request.id,
                status: Status::Nxdomain,
                authority: request.authority,
                ttl: 30,
                serial: 9,
                record: None,
            })
            .map_err(io::Error::other)
        });
        let worker = thread::spawn(move || {
            transport::serve(
                socket,
                AUTHORITY_SEED,
                Limits {
                    max_sessions: 8,
                    per_ip_sessions: 4,
                    timeout: Duration::from_secs(3),
                },
                worker_stop,
                handler,
            )
        });
        Self {
            stop,
            calls,
            worker: Some(worker),
        }
    }
}

impl Drop for Authority {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        self.worker.take().unwrap().join().unwrap().unwrap();
    }
}

#[test]
fn silent_primary_falls_back_within_budget_and_cached_answer_rebinds_id() {
    // Keep the primary bound and unread: it must consume its allotted timeout,
    // rather than immediately failing with an ICMP port-unreachable response.
    let silent = UdpSocket::bind("127.0.0.1:0").unwrap();
    let listening = UdpSocket::bind("127.0.0.1:0").unwrap();
    let addresses = [
        silent.local_addr().unwrap(),
        listening.local_addr().unwrap(),
    ];
    let authority = Authority::start(listening);
    let calls = Arc::clone(&authority.calls);
    let fixture = Fixture::new(&addresses, 1200);
    let first = Request::new("ql://absent.ql/private?never-sent").unwrap();
    let started = Instant::now();
    let answer = fixture.client.resolve(&first).unwrap();
    let elapsed = started.elapsed();
    assert!(
        elapsed >= Duration::from_millis(450),
        "silent primary was skipped: {elapsed:?}"
    );
    assert!(
        elapsed < Duration::from_millis(1200),
        "fallback exceeded total deadline: {elapsed:?}"
    );
    assert_eq!(answer.status, Status::Nxdomain);
    assert_eq!(answer.id, first.id);
    assert_eq!(answer.authority, "absent.ql:443");
    assert_eq!(answer.serial, 9);
    assert_eq!(calls.load(Ordering::SeqCst), 1);

    // The cache must still answer after the authoritative server is stopped.
    drop(authority);
    let second = Request::new("absent.ql").unwrap();
    assert_ne!(second.id, first.id);
    let cached = fixture.client.resolve(&second).unwrap();
    cached.validate(&second).unwrap();
    assert_eq!(cached.id, second.id);
    assert_eq!(cached.status, Status::Nxdomain);
    assert!(cached.ttl > 0 && cached.ttl <= answer.ttl);
    assert_eq!(cached.serial, answer.serial);
    assert_eq!(calls.load(Ordering::SeqCst), 1);
}

#[test]
fn silent_roots_share_one_deadline_and_timeout_does_not_poison_cache() {
    let primary = UdpSocket::bind("127.0.0.1:0").unwrap();
    let secondary = UdpSocket::bind("127.0.0.1:0").unwrap();
    let addresses = [
        primary.local_addr().unwrap(),
        secondary.local_addr().unwrap(),
    ];
    let fixture = Fixture::new(&addresses, 800);
    let first = Request::new("retry.ql").unwrap();
    let started = Instant::now();
    let error = fixture.client.resolve(&first).unwrap_err();
    let elapsed = started.elapsed();
    assert_eq!(error.kind(), io::ErrorKind::TimedOut);
    assert!(
        elapsed >= Duration::from_millis(700),
        "deadline was cut short: {elapsed:?}"
    );
    // Allow scheduling granularity, while rejecting a complete 800ms timeout
    // for each of the two roots (which would take at least 1600ms).
    assert!(
        elapsed < Duration::from_millis(1100),
        "deadline was multiplied by roots: {elapsed:?}"
    );

    // A restarted daemon gets a new socket, rather than inheriting a sink's
    // unread probes addressed to client sockets that have already closed.
    // Preserve the configured endpoint without preserving that artificial queue.
    let primary_address = primary.local_addr().unwrap();
    drop(primary);
    let restarted = UdpSocket::bind(primary_address).unwrap();
    // Retry the same authority with a fresh ID. A cached error would prevent
    // this live, authenticated answer from the restarted primary.
    let authority = Authority::start(restarted);
    let second = Request::new("retry.ql").unwrap();
    assert_ne!(first.id, second.id);
    let retry_started = Instant::now();
    let answer = fixture.client.resolve(&second).unwrap_or_else(|error| {
        panic!(
            "recovery failed after {:?}, handler calls {}: {error}",
            retry_started.elapsed(),
            authority.calls.load(Ordering::SeqCst)
        )
    });
    answer.validate(&second).unwrap();
    assert_eq!(answer.status, Status::Nxdomain);
    assert_eq!(answer.id, second.id);
    assert_eq!(authority.calls.load(Ordering::SeqCst), 1);
}
