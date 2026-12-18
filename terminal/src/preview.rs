use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashSet, fs::File, io::Read, net::Ipv4Addr, path::PathBuf};
use uuid::Uuid;
mod staging;

#[derive(clap::Args)]
pub struct Options {
    input: PathBuf,
    #[arg(long)]
    tenant: Uuid,
    #[arg(long, default_value = "Name")]
    name: String,
    #[arg(long, default_value = "Address")]
    address: String,
    /// Optional dependency column containing one upstream IPv4 address per device.
    #[arg(long)]
    upstream: Option<String>,
    /// Absolute path to a trusted RKS binary for isolated staging and verification.
    #[arg(long)]
    rks: Option<PathBuf>,
    /// Limit output to RKS search matches.
    #[arg(long, requires = "rks")]
    search: Option<String>,
}

#[derive(Serialize, Deserialize, Debug, PartialEq)]
struct Device {
    hostname: String,
    ip_address: Ipv4Addr,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    upstream_ip: Option<Ipv4Addr>,
}

fn parse(
    input: impl Read,
    name: &str,
    address: &str,
    upstream: Option<&str>,
) -> Result<Vec<Device>> {
    const MAX: u64 = 2 * 1024 * 1024;
    let mut bytes = vec![];
    input.take(MAX + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= MAX as usize, "CSV exceeds 2 MiB");
    let mut csv = csv::ReaderBuilder::new()
        .trim(csv::Trim::All)
        .from_reader(bytes.as_slice());
    let columns = csv.headers()?;
    let column = |key: &str| -> Result<usize> {
        let mut matches = columns
            .iter()
            .enumerate()
            .filter(|(_, v)| v.eq_ignore_ascii_case(key));
        let (index, _) = matches.next().context("Missing mapped column")?;
        ensure!(matches.next().is_none(), "Ambiguous column mapping");
        Ok(index)
    };
    let (n, a) = (column(name)?, column(address)?);
    ensure!(n != a, "Choose distinct name and address columns");
    let parent = upstream.map(column).transpose()?;
    ensure!(
        parent != Some(n) && parent != Some(a),
        "Choose a separate upstream column"
    );
    let mut names = HashSet::new();
    let mut ips = HashSet::new();
    let mut devices = Vec::new();
    for (i, record) in csv.records().enumerate() {
        ensure!(
            i < 500,
            "Split the export into batches of up to 500 devices"
        );
        let row = record.with_context(|| format!("Malformed CSV record {}", i + 1))?;
        let hostname = &row[n];
        ensure!(
            !hostname.is_empty()
                && hostname.len() <= 128
                && !hostname.chars().any(char::is_control),
            "Invalid name at record {}",
            i + 1
        );
        let ip_address = row[a]
            .parse::<Ipv4Addr>()
            .with_context(|| format!("Expected one IPv4 address at record {}", i + 1))?;
        ensure!(
            names.insert(hostname.to_lowercase()) && ips.insert(ip_address),
            "Duplicate name or address at record {}",
            i + 1
        );
        let upstream_ip = parent
            .map(|col| &row[col])
            .filter(|v| !v.is_empty())
            .map(|v| v.parse::<Ipv4Addr>())
            .transpose()
            .with_context(|| format!("Invalid upstream address at record {}", i + 1))?;
        devices.push(Device {
            upstream_ip,
            hostname: hostname.into(),
            ip_address,
        });
    }
    ensure!(!devices.is_empty(), "Empty device list");
    // Resolve after parsing so parent rows may follow their children. An
    // upstream dependency must be acyclic, unlike a physical network link.
    let parents: std::collections::HashMap<_, _> = devices
        .iter()
        .map(|d| (d.ip_address, d.upstream_ip))
        .collect();
    let mut resolved = HashSet::new();
    for (index, d) in devices.iter().enumerate() {
        let mut visited = HashSet::new();
        let mut current = Some(d.ip_address);
        while let Some(ip) = current {
            if resolved.contains(&ip) {
                break;
            }
            ensure!(
                visited.insert(ip),
                "Upstream cycle from record {}",
                index + 1
            );
            current = *parents
                .get(&ip)
                .with_context(|| format!("Missing upstream in chain from record {}", index + 1))?;
        }
        resolved.extend(visited);
    }
    Ok(devices)
}

pub fn run(opts: Options) -> Result<()> {
    let mut devices = parse(
        File::open(opts.input)?,
        &opts.name,
        &opts.address,
        opts.upstream.as_deref(),
    )?;
    let count = devices.len();
    if let Some(binary) = opts.rks {
        devices = staging::verify(&binary, devices, opts.search.as_deref())?;
    }
    ensure!(!devices.is_empty(), "No matching devices");
    eprintln!(
        "{} of {count} devices ready for review. No changes applied.",
        devices.len()
    );
    let preview: Value =
        json!({"format":"tod-dude-v1","tenant":opts.tenant.to_string(),"devices":devices});
    println!("{}", serde_json::to_string_pretty(&preview)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mapped_export_ignores_extra_fields() {
        let rows = parse(
            "\u{feff}IP,Device,Script\r\n192.0.2.1,\"Lake, West\",ignored".as_bytes(),
            "device",
            "IP",
            None,
        )
        .unwrap();
        assert_eq!(
            serde_json::to_value(rows).unwrap(),
            json!([{"hostname":"Lake, West","ip_address":"192.0.2.1"}])
        );
    }
    #[test]
    fn validates_upstream_paths_after_parsing() {
        let batch = |rows: &str| {
            parse(
                format!("Name,Address,Parent\n{rows}").as_bytes(),
                "Name",
                "Address",
                Some("Parent"),
            )
        };
        let reverse = "Leaf,192.0.2.2,192.0.2.1\nCore,192.0.2.1,";
        assert_eq!(
            batch(reverse).unwrap()[0].upstream_ip.unwrap().to_string(),
            "192.0.2.1"
        );
        assert!(batch(&format!("{reverse}192.0.2.2")).is_err());
        assert!(batch("Leaf,192.0.2.2,192.0.2.1").is_err());
        assert!(batch("Leaf,192.0.2.2,192.0.2.2").is_err());
    }
    #[test]
    fn ambiguous_or_invalid_batches_fail_closed() {
        for input in [
            "Name,Address,Name\na,192.0.2.1,b",
            "Name,Address\na,10.1.1.256",
            "Name,Address\na,192.0.2.1\nA,192.0.2.2",
            "Name,Address\na,192.0.2.1\nb,192.0.2.1",
            "Name,Address\n",
            "Name,Address\na,192.0.2.1,extra",
        ] {
            assert!(parse(input.as_bytes(), "Name", "Address", None).is_err());
        }
    }
}
