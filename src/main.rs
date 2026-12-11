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

use clap::{Parser, Subcommand};
use qldns_client::client;
use quantum_leap::qldns::protocol::{Request, Status};
use std::{
    io::{self, Write},
    path::PathBuf,
    time::Duration,
};

#[derive(Parser)]
#[command(name="qldns-client",version=env!("CARGO_PKG_VERSION"),about="QLdns local resolver — QLdns-client by Blaine Bouvier (CPAL-1.0)")]
struct Args {
    #[command(subcommand)]
    command: Command,
}
#[derive(Subcommand)]
enum Command {
    /// Run the local caching Unix-socket resolver daemon.
    Daemon {
        #[arg(long, default_value = "/etc/qldns/client.json")]
        config: PathBuf,
    },
    /// Resolve a ql:// URL through the local daemon and print JSON.
    Resolve {
        name: String,
        #[arg(long, default_value = "/run/qldns/client.sock")]
        socket: PathBuf,
        #[arg(long,default_value_t=6000,value_parser=clap::value_parser!(u64).range(1..=60000))]
        timeout_ms: u64,
    },
    /// Query QLdns directly using the configured numeric roots and public pins.
    Query {
        name: String,
        #[arg(long, default_value = "/etc/qldns/client.json")]
        config: PathBuf,
    },
    /// Application pipe IPC: newline JSON requests on stdin, responses on stdout.
    Rpc {
        #[arg(long, default_value = "/etc/qldns/client.json")]
        config: PathBuf,
    },
    /// Validate configuration and identity/trust-anchor file permissions.
    Check {
        #[arg(long, default_value = "/etc/qldns/client.json")]
        config: PathBuf,
    },
    /// Initialize a client with a fresh identity and an out-of-band resolver pin.
    Init {
        #[arg(long)]
        directory: PathBuf,
        #[arg(long)]
        resolver: String,
        #[arg(long)]
        server_key: PathBuf,
        #[arg(long)]
        socket: Option<PathBuf>,
    },
}
fn run() -> io::Result<i32> {
    let answer = match Args::parse().command {
        Command::Daemon { config } => {
            client::daemon(&config)?;
            return Ok(0);
        }
        Command::Resolve {
            name,
            socket,
            timeout_ms,
        } => client::lookup_socket(&socket, &name, Duration::from_millis(timeout_ms))?,
        Command::Query { name, config } => {
            client::Client::load(&config)?.resolve(&Request::new(&name)?)?
        }
        Command::Rpc { config } => {
            client::rpc(&config, io::stdin().lock(), io::stdout().lock())?;
            return Ok(0);
        }
        Command::Check { config } => {
            client::Config::load(&config)?;
            println!("QLdns client configuration is valid");
            return Ok(0);
        }
        Command::Init {
            directory,
            resolver,
            server_key,
            socket,
        } => {
            let path = client::init(&directory, &resolver, &server_key, socket.as_deref())?;
            println!("{}", path.display());
            return Ok(0);
        }
    };
    let code = if answer.status == Status::Ok {
        0
    } else if answer.status == Status::Nxdomain {
        2
    } else {
        3
    };
    serde_json::to_writer(io::stdout().lock(), &answer).map_err(io::Error::other)?;
    io::stdout().write_all(b"\n")?;
    Ok(code)
}
fn main() {
    match run() {
        Ok(code) => std::process::exit(code),
        Err(error) => {
            eprintln!("qldns-client: {error}");
            std::process::exit(1);
        }
    }
}
