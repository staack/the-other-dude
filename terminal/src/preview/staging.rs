use super::Device;
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{Command, Stdio},
};

/// One private scratch store per invocation. Never open the user's Brain.
pub(super) fn verify(
    binary: &Path,
    devices: Vec<Device>,
    search: Option<&str>,
) -> Result<Vec<Device>> {
    ensure!(binary.is_absolute(), "Specify an absolute RKS path");
    let root = tempfile::tempdir()?;
    let vault = root.path().join("notes");
    std::fs::create_dir(&vault)?;
    let mut child = Command::new(binary)
        .current_dir(root.path())
        .env_clear()
        .arg("--db")
        .arg(root.path().join("stage.db"))
        .arg("--vault")
        .arg(vault)
        .arg("api")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let result = (|| {
        let mut input = child.stdin.take().context("RKS input missing")?;
        let mut output = BufReader::new(child.stdout.take().context("RKS output missing")?);
        let mut call = |method: &str, params: Value| -> Result<Value> {
            writeln!(
                input,
                "{}",
                json!({"version":1,"command":{"method":method,"params":params}})
            )?;
            input.flush()?;
            let mut line = String::new();
            output.read_line(&mut line)?;
            let response: Value = serde_json::from_str(&line)?;
            ensure!(response["ok"] == true, "RKS rejected {method}");
            Ok(response["result"].clone())
        };
        call(
            "table.create",
            json!({"name":"devices","fields":[
            {"name":"hostname","field_type":"text","required":true},
            {"name":"ip_address","field_type":"text","required":true},
            {"name":"upstream_ip","field_type":"text","required":false}]}),
        )?;
        for d in &devices {
            call(
                "record.insert_keyed",
                json!({"table":"devices","key":d.ip_address.to_string(),"data":d}),
            )?;
        }
        let mut read = |method: &str, params: Value| -> Result<Vec<Device>> {
            let rows = call(method, params)?;
            rows.as_array()
                .context("Invalid RKS records")?
                .iter()
                .map(|r| Ok(serde_json::from_value(r["data"].clone())?))
                .collect()
        };
        let rows = read(
            "record.list",
            json!({"table":"devices","limit":500,"offset":0}),
        )?;
        ensure!(rows == devices, "RKS read-back mismatch");
        if let Some(term) = search {
            ensure!(
                !term.trim().is_empty() && !term.contains(['%', '_']),
                "Use a nonempty search without SQL wildcards"
            );
            let hits = read(
                "record.search",
                json!({"table":"devices","query":term,"limit":500,"offset":0}),
            )?;
            let term = term.to_lowercase();
            Ok(hits
                .into_iter()
                .filter(|d| {
                    rows.contains(d)
                        && (d.hostname.to_lowercase().contains(&term)
                            || d.ip_address.to_string().contains(&term))
                })
                .collect())
        } else {
            Ok(rows)
        }
    })();
    if result.is_err() {
        let _ = child.kill();
    }
    let status = child.wait()?;
    let rows = result?;
    ensure!(status.success(), "RKS exited unsuccessfully");
    Ok(rows)
}
