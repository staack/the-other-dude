mod preview;
mod ssh;
mod tui;

use anyhow::Result;
use clap::{Parser, Subcommand};

#[derive(Parser)]
#[command(about = "The Other Dude • operator tools")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Start a key-only SSH session on a preconfigured TOD gateway.
    Connect(ssh::Connect),
    /// Gateway forced command for one organization (requires OpenSSH ExposeAuthInfo).
    Tui(tui::Options),
    /// Convert a sanitized device-list CSV to a local Bulk Add preview.
    Preview(preview::Options),
}

fn main() -> Result<()> {
    match Cli::parse().command {
        Command::Connect(opts) => ssh::connect(opts),
        Command::Tui(opts) => tui::run(opts),
        Command::Preview(opts) => preview::run(opts),
    }
}
