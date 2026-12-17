//! OpenSSH owns proof of key possession, host trust, and PTY setup.
use anyhow::{ensure, Context, Result};
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
};

#[derive(clap::Args)]
pub struct Connect {
    /// Login on the dedicated TOD gateway, e.g. tod-alice@monitor.example.org.
    destination: String,
    /// Explicit private key or public identity for an unlocked agent key.
    #[arg(short = 'i', long)]
    identity: PathBuf,
    #[arg(short = 'p', long, default_value_t = 22)]
    port: u16,
    #[arg(long)]
    known_hosts: Option<PathBuf>,
}

pub fn connect(opts: Connect) -> Result<()> {
    ensure!(
        !opts.destination.starts_with('-')
            && opts
                .destination
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || "@_.:-".contains(c)),
        "Invalid SSH destination"
    );
    let mut cmd = Command::new("ssh");
    cmd.args([
        "-F",
        "none",
        "-t",
        "-a",
        "-x",
        "-oBatchMode=yes",
        "-oIdentitiesOnly=yes",
        "-oPreferredAuthentications=publickey",
        "-oPasswordAuthentication=no",
        "-oKbdInteractiveAuthentication=no",
        "-oStrictHostKeyChecking=yes",
        "-oClearAllForwardings=yes",
        "-oControlMaster=no",
        "-oControlPath=none",
        "-oPermitLocalCommand=no",
    ]);
    if let Some(path) = opts.known_hosts {
        let file = path.canonicalize()?;
        let name = file.to_str().context("Invalid known hosts path")?;
        ensure!(
            !name.contains(['"', '\n', '\r', '%', '$', '\\']),
            "Unsupported known hosts path"
        );
        cmd.arg("-o").arg(format!("UserKnownHostsFile=\"{name}\""));
    }
    let status = cmd
        .arg("-p")
        .arg(opts.port.to_string())
        .arg("-i")
        .arg(opts.identity.canonicalize()?)
        .arg("--")
        .arg(opts.destination)
        .status()?;
    ensure!(status.success(), "SSH session failed");
    Ok(())
}

fn public_key_only(info: &str) -> bool {
    let mut methods = info.lines();
    methods
        .next()
        .and_then(|s| s.strip_prefix("publickey "))
        .is_some_and(|key| !key.trim().is_empty())
        && methods.next().is_none()
}

pub fn gateway_key(file: &Path) -> Result<String> {
    ensure!(
        std::env::var_os("SSH_TTY").is_some() && std::env::var_os("SSH_CONNECTION").is_some(),
        "Log in through the dedicated SSH gateway"
    );
    ensure!(
        std::env::var("SSH_ORIGINAL_COMMAND")
            .unwrap_or_default()
            .is_empty(),
        "Remote commands are disabled"
    );
    let auth = std::env::var_os("SSH_USER_AUTH")
        .context("Enable ExposeAuthInfo on the OpenSSH gateway")?;
    ensure!(
        public_key_only(&fs::read_to_string(auth)?),
        "An SSH public-key login is required"
    );
    let meta = file.symlink_metadata()?;
    ensure!(
        meta.is_file() && meta.len() <= 512,
        "Expected a regular TOD key file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            meta.permissions().mode() & 0o077 == 0,
            "Restrict TOD key file permissions to its owner"
        );
    }
    let token = fs::read_to_string(file)?.trim().to_owned();
    ensure!(
        token.starts_with("mktp_") && token.len() > 5,
        "Expected an organization API key"
    );
    Ok(token)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_missing_password_and_mixed_authentication() {
        assert!(public_key_only("publickey ssh-ed25519 fixture\n"));
        for auth in [
            "",
            "publickey ",
            "password\n",
            "keyboard-interactive\n",
            "password\npublickey ssh-ed25519 fixture",
            "publickey ssh-ed25519 fixture\npassword",
        ] {
            assert!(!public_key_only(auth));
        }
    }
}
