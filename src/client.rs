// SPDX-License-Identifier: CPAL-1.0
//
// The contents of this file are subject to the Common Public Attribution License Version 1.0
// (the “License”); you may not use this file except in compliance with the License. You may
// obtain a copy of the License at https://opensource.org/license/CPAL-1.0. The License is
// based on the Mozilla Public License Version 1.1 but Sections 14 and 15 have been added to
// cover use of software over a computer network and provide for limited attribution for the
// Original Developer. In addition, Exhibit A has been modified to be consistent with Exhibit
// B.
// Software distributed under the License is distributed on an “AS IS” basis, WITHOUT WARRANTY
// OF ANY KIND, either express or implied. See the License for the specific language governing
// rights and limitations under the License.
// The Original Code is QLdns-client.
// The Original Developer is the Initial Developer.
// The Initial Developer of the Original Code is Blaine Bouvier. All portions of the code
// written by Blaine Bouvier are Copyright (c) 2026 Blaine Bouvier. All Rights Reserved.
// Contributor: none designated in this notice.

//! Local caching client; no ordinary DNS lookup or expired-answer fallback.

use quantum_leap::qldns::{
    invalid,
    protocol::{self, Request, Response, Status},
    read_json, relative_to, transport,
};
use serde::{Deserialize, Serialize};
use std::{
    collections::HashMap,
    fs,
    io::{self, BufRead, Read, Write},
    net::SocketAddr,
    os::unix::{
        fs::{FileTypeExt, MetadataExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    thread,
    time::{Duration, Instant},
};
use zeroize::Zeroizing;

fn default_timeout() -> u64 {
    5000
}
fn default_cache() -> usize {
    1024
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Resolver {
    pub address: String,
    pub server_public_key: PathBuf,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub version: u8,
    pub identity: PathBuf,
    pub socket: PathBuf,
    pub resolvers: Vec<Resolver>,
    #[serde(default = "default_timeout")]
    pub timeout_ms: u64,
    #[serde(default = "default_cache")]
    pub cache_entries: usize,
}

impl Config {
    pub fn load(path: &Path) -> io::Result<Self> {
        let mut config: Self = read_json(path, 65536)?;
        if config.version != 1
            || config.resolvers.is_empty()
            || config.resolvers.len() > 8
            || !(500..=30000).contains(&config.timeout_ms)
            || !(1..=16384).contains(&config.cache_entries)
        {
            return Err(invalid(
                "invalid client version, resolver count, timeout or cache size",
            ));
        }
        config.identity = relative_to(path, &config.identity);
        config.socket = relative_to(path, &config.socket);
        let seed = Zeroizing::new(quantum_leap::files::read_regular(
            &config.identity,
            32,
            true,
        )?);
        quantum_leap::crypto::identity(&seed)?;
        let mut seen = std::collections::HashSet::new();
        for resolver in &mut config.resolvers {
            let endpoint = protocol::numeric_endpoint(&resolver.address)?;
            if !seen.insert(endpoint) {
                return Err(invalid("duplicate bootstrap endpoint"));
            }
            resolver.server_public_key = relative_to(path, &resolver.server_public_key);
            quantum_leap::crypto::pin(&quantum_leap::files::read_pin(
                &resolver.server_public_key,
                1952,
            )?)?;
        }
        Ok(config)
    }
}

struct Entry {
    answer: Response,
    expires: Instant,
    touched: u64,
}
#[derive(Default)]
struct Cache {
    entries: HashMap<String, Entry>,
    clock: u64,
}

impl Cache {
    fn get(&mut self, request: &Request, now: Instant) -> Option<Response> {
        self.clock = self.clock.wrapping_add(1);
        let entry = self.entries.get_mut(&request.authority)?;
        let ttl = entry.expires.saturating_duration_since(now).as_secs() as u32;
        if ttl == 0 {
            self.entries.remove(&request.authority);
            return None;
        }
        entry.touched = self.clock;
        let mut answer = entry.answer.clone();
        answer.id = request.id.clone();
        answer.ttl = ttl;
        Some(answer)
    }
    fn put(&mut self, answer: Response, now: Instant, capacity: usize) {
        if !matches!(answer.status, Status::Ok | Status::Nxdomain) || answer.ttl == 0 {
            return;
        }
        self.entries.retain(|_, entry| entry.expires > now);
        if self.entries.len() >= capacity
            && !self.entries.contains_key(&answer.authority)
            && let Some(oldest) = self
                .entries
                .iter()
                .min_by_key(|(_, entry)| entry.touched)
                .map(|(key, _)| key.clone())
        {
            self.entries.remove(&oldest);
        }
        self.clock = self.clock.wrapping_add(1);
        self.entries.insert(
            answer.authority.clone(),
            Entry {
                expires: now + Duration::from_secs(u64::from(answer.ttl)),
                answer,
                touched: self.clock,
            },
        );
    }
}

pub struct Client {
    pub config: Config,
    seed: Zeroizing<Vec<u8>>,
    resolvers: Vec<(SocketAddr, Vec<u8>)>,
    cache: Mutex<Cache>,
}

impl Client {
    pub fn load(path: &Path) -> io::Result<Self> {
        let config = Config::load(path)?;
        let seed = Zeroizing::new(quantum_leap::files::read_regular(
            &config.identity,
            32,
            true,
        )?);
        let resolvers = config
            .resolvers
            .iter()
            .map(|r| {
                Ok((
                    protocol::numeric_endpoint(&r.address)?,
                    quantum_leap::files::read_pin(&r.server_public_key, 1952)?,
                ))
            })
            .collect::<io::Result<Vec<_>>>()?;
        Ok(Self {
            config,
            seed,
            resolvers,
            cache: Mutex::new(Cache::default()),
        })
    }
    pub fn resolve(&self, request: &Request) -> io::Result<Response> {
        request.validate()?;
        if let Some(answer) = self
            .cache
            .lock()
            .map_err(|_| io::Error::other("cache lock poisoned"))?
            .get(request, Instant::now())
        {
            return Ok(answer);
        }
        let body = serde_json::to_vec(request).map_err(io::Error::other)?;
        let end = Instant::now() + Duration::from_millis(self.config.timeout_ms);
        let mut last = io::Error::new(io::ErrorKind::TimedOut, "no resolver answered");
        for (index, (endpoint, pin)) in self.resolvers.iter().enumerate() {
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            // Reserve a fair share of the single total deadline for fallback roots.
            let budget = remaining / (self.resolvers.len() - index) as u32;
            let result = transport::query(*endpoint, &self.seed, pin, &body, budget)
                .and_then(|bytes| Response::decode(&bytes, request));
            match result {
                Ok(answer) if !matches!(answer.status, Status::Servfail | Status::Refused) => {
                    self.cache
                        .lock()
                        .map_err(|_| io::Error::other("cache lock poisoned"))?
                        .put(answer.clone(), Instant::now(), self.config.cache_entries);
                    return Ok(answer);
                }
                Ok(answer) if index + 1 == self.resolvers.len() => return Ok(answer),
                Ok(_) => last = io::Error::other("resolver refused or failed query"),
                Err(error) => last = error,
            }
        }
        Err(last)
    }
    fn response_bytes(&self, bytes: &[u8]) -> io::Result<Vec<u8>> {
        let request = Request::decode(bytes)?;
        let answer = match self.resolve(&request) {
            Ok(answer) => answer,
            Err(error) => {
                eprintln!("qldns-client: resolution failed: {error}");
                Response::error(&request, Status::Servfail)
            }
        };
        let mut body = serde_json::to_vec(&answer).map_err(io::Error::other)?;
        if body.len() > protocol::MAX_RESPONSE {
            return Err(invalid("response too large"));
        }
        body.push(b'\n');
        Ok(body)
    }
}

/// Supported pipe IPC for applications without a local daemon. One JSON per line.
pub fn rpc(config_path: &Path, input: impl BufRead, mut output: impl Write) -> io::Result<()> {
    let client = Client::load(config_path)?;
    let mut reader = input;
    loop {
        let mut line = Vec::new();
        let count = (&mut reader)
            .take(protocol::MAX_REQUEST as u64 + 2)
            .read_until(b'\n', &mut line)?;
        if count == 0 {
            return Ok(());
        }
        if line.last() != Some(&b'\n') || line.len() > protocol::MAX_REQUEST + 1 {
            return Err(invalid(
                "IPC request must be one bounded newline-terminated object",
            ));
        }
        line.pop();
        output.write_all(&client.response_bytes(&line)?)?;
        output.flush()?;
    }
}

fn read_line(stream: &mut UnixStream, max: usize, end: Instant) -> io::Result<Vec<u8>> {
    let mut line = Vec::new();
    let mut buffer = [0u8; 1024];
    loop {
        let remaining = end
            .checked_duration_since(Instant::now())
            .ok_or_else(|| io::Error::new(io::ErrorKind::TimedOut, "IPC deadline expired"))?;
        stream.set_read_timeout(Some(remaining))?;
        let n = stream.read(&mut buffer)?;
        if n == 0 {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "IPC object missing newline",
            ));
        }
        if let Some(pos) = buffer[..n].iter().position(|b| *b == b'\n') {
            if pos + 1 != n {
                return Err(invalid("one request per Unix connection"));
            }
            line.extend_from_slice(&buffer[..pos]);
            if line.len() > max {
                return Err(invalid("IPC object exceeds size limit"));
            }
            return Ok(line);
        }
        if line.len() + n > max {
            return Err(invalid("IPC object exceeds size limit"));
        }
        line.extend_from_slice(&buffer[..n]);
    }
}

fn trusted_uid(uid: u32) -> bool {
    if uid == 0 || uid == rustix::process::geteuid().as_raw() {
        return true;
    }
    // The packaged system service runs as the locally provisioned qldns user.
    // Trust the root-owned account database, not a name supplied in a record.
    let Ok(bytes) = quantum_leap::files::read_pin(Path::new("/etc/passwd"), 1024 * 1024) else {
        return false;
    };
    let Ok(accounts) = std::str::from_utf8(&bytes) else {
        return false;
    };
    accounts.lines().any(|line| {
        let mut fields = line.split(':');
        fields.next() == Some("qldns")
            && fields.nth(1).and_then(|s| s.parse::<u32>().ok()) == Some(uid)
    })
}

fn trusted_socket_parent(path: &Path) -> io::Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| invalid("socket requires a parent directory"))?;
    let info = fs::symlink_metadata(parent)?;
    if !info.is_dir() || !trusted_uid(info.uid()) || info.mode() & 0o022 != 0 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "socket directory must be trusted and not group/world writable",
        ));
    }
    Ok(())
}

fn connect_local(path: &Path, timeout: Duration) -> io::Result<UnixStream> {
    let socket = socket2::Socket::new(socket2::Domain::UNIX, socket2::Type::STREAM, None)?;
    socket.connect_timeout(&socket2::SockAddr::unix(path)?, timeout)?;
    Ok(socket.into())
}

pub fn lookup_socket(path: &Path, input: &str, timeout: Duration) -> io::Result<Response> {
    trusted_socket_parent(path)?;
    let info = fs::symlink_metadata(path)?;
    // A system service account owns the public socket; directory integrity is
    // the trust boundary. User-owned sockets are also supported.
    if !info.file_type().is_socket() || !trusted_uid(info.uid()) {
        return Err(invalid("untrusted local resolver socket"));
    }
    let request = Request::new(input)?;
    let end = Instant::now() + timeout;
    let mut socket = connect_local(path, timeout)?;
    #[cfg(target_os = "linux")]
    if !trusted_uid(rustix::net::sockopt::socket_peercred(&socket)?.uid.as_raw()) {
        return Err(invalid("untrusted local resolver peer"));
    }
    socket.set_write_timeout(Some(timeout))?;
    let mut bytes = serde_json::to_vec(&request).map_err(io::Error::other)?;
    bytes.push(b'\n');
    socket.write_all(&bytes)?;
    let bytes = read_line(&mut socket, protocol::MAX_RESPONSE, end)?;
    Response::decode(&bytes, &request)
}

struct SocketCleanup(PathBuf);
impl Drop for SocketCleanup {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
struct Slot(Arc<AtomicUsize>);
impl Drop for Slot {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

pub fn daemon(config_path: &Path) -> io::Result<()> {
    let client = Arc::new(Client::load(config_path)?);
    let path = &client.config.socket;
    trusted_socket_parent(path)?;
    if let Ok(info) = fs::symlink_metadata(path) {
        if !info.file_type().is_socket() || info.uid() != rustix::process::geteuid().as_raw() {
            return Err(invalid(
                "refusing to replace foreign socket or non-socket path",
            ));
        }
        match connect_local(path, Duration::from_millis(500)) {
            Ok(_) => {
                return Err(io::Error::new(
                    io::ErrorKind::AddrInUse,
                    "client socket already active",
                ));
            }
            Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => fs::remove_file(path)?,
            Err(e) => return Err(e),
        }
    }
    let listener = UnixListener::bind(path)?;
    let _cleanup = SocketCleanup(path.clone());
    fs::set_permissions(path, fs::Permissions::from_mode(0o666))?;
    eprintln!(
        "QLdns-client {} listening on {}",
        env!("CARGO_PKG_VERSION"),
        path.display()
    );
    let active = Arc::new(AtomicUsize::new(0));
    for incoming in listener.incoming() {
        let mut socket = match incoming {
            Ok(socket) => socket,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        };
        if active.fetch_add(1, Ordering::Relaxed) >= 64 {
            active.fetch_sub(1, Ordering::Relaxed);
            continue;
        }
        let slot = Slot(Arc::clone(&active));
        let client = Arc::clone(&client);
        if let Err(error) = thread::Builder::new()
            .name("qldns-ipc".into())
            .spawn(move || {
                let _slot = slot;
                let result = (|| -> io::Result<()> {
                    let request = read_line(
                        &mut socket,
                        protocol::MAX_REQUEST,
                        Instant::now() + Duration::from_secs(2),
                    )?;
                    let bytes = client.response_bytes(&request)?;
                    socket.set_write_timeout(Some(Duration::from_secs(2)))?;
                    socket.write_all(&bytes)
                })();
                if let Err(error) = result {
                    eprintln!("qldns-client: local request rejected: {error}");
                }
            })
        {
            eprintln!("qldns-client: cannot admit local request: {error}");
        }
    }
    Ok(())
}

pub fn init(
    directory: &Path,
    resolver: &str,
    server_key: &Path,
    socket: Option<&Path>,
) -> io::Result<PathBuf> {
    protocol::numeric_endpoint(resolver)?;
    let pin = quantum_leap::files::read_pin(server_key, 1952)?;
    quantum_leap::crypto::pin(&pin)?;
    fs::create_dir_all(directory)?;
    let directory = fs::canonicalize(directory)?;
    for name in ["client.seed", "client.pub", "resolver.pub", "client.json"] {
        if directory.join(name).exists() {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                format!("{name} already exists"),
            ));
        }
    }
    quantum_leap::qldns::keygen(
        &directory.join("client.seed"),
        &directory.join("client.pub"),
    )?;
    quantum_leap::files::write_new(&directory.join("resolver.pub"), &pin, 0o644)?;
    let config = Config {
        version: 1,
        identity: directory.join("client.seed"),
        socket: socket.map_or_else(|| directory.join("client.sock"), Path::to_owned),
        resolvers: vec![Resolver {
            address: resolver.into(),
            server_public_key: directory.join("resolver.pub"),
        }],
        timeout_ms: 5000,
        cache_entries: 1024,
    };
    let path = directory.join("client.json");
    quantum_leap::qldns::write_json(&path, &config)?;
    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn negative_cache_binds_new_ids_and_expires_without_stale_fallback() {
        let now = Instant::now();
        let request = Request::new("missing.ql").unwrap();
        let answer = Response {
            version: 1,
            id: request.id.clone(),
            status: Status::Nxdomain,
            authority: request.authority.clone(),
            ttl: 3,
            serial: 1,
            record: None,
        };
        let mut cache = Cache::default();
        cache.put(answer, now, 2);
        let next = Request::new("missing.ql").unwrap();
        let hit = cache.get(&next, now + Duration::from_secs(1)).unwrap();
        assert_eq!(hit.id, next.id);
        assert_eq!(hit.ttl, 2);
        assert!(
            cache
                .get(&next, now + Duration::from_millis(2100))
                .is_none()
        );
        assert!(cache.get(&next, now + Duration::from_secs(4)).is_none());
    }
    #[test]
    fn cache_capacity_and_errors_are_bounded() {
        let now = Instant::now();
        let mut cache = Cache::default();
        for i in 0..5 {
            let q = Request::new(&format!("{i}.ql")).unwrap();
            cache.put(
                Response {
                    version: 1,
                    id: q.id,
                    status: Status::Nxdomain,
                    authority: q.authority,
                    ttl: 20,
                    serial: 1,
                    record: None,
                },
                now,
                2,
            );
        }
        assert_eq!(cache.entries.len(), 2);
        let q = Request::new("error.ql").unwrap();
        cache.put(Response::error(&q, Status::Servfail), now, 2);
        assert!(cache.get(&q, now).is_none());
        assert!(cache.get(&Request::new("0.ql").unwrap(), now).is_none());
    }
}
