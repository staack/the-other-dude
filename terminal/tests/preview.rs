use serde_json::{json, Value};
use std::{fs, process::Command};

#[test]
#[ignore = "requires TOD_TEST_RKS pointing to a trusted RKS executable"]
fn rks_round_trip_and_filtered_preview() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("devices.csv");
    fs::write(
        &path,
        "Name,Address,Script,Parent\nQuarry AP,192.0.2.10,ignored,192.0.2.1\nCore,192.0.2.1,ignored,\n",
    )
    .unwrap();
    let tenant = "00000000-0000-4000-8000-000000000001";
    let result = Command::new(env!("CARGO_BIN_EXE_tod"))
        .arg("preview")
        .arg(path)
        .args(["--upstream", "Parent"])
        .args(["--tenant", tenant, "--rks"])
        .arg(std::env::var_os("TOD_TEST_RKS").unwrap())
        .args(["--search", "quarry"])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap(),
        json!({
            "tenant":tenant,"format":"tod-dude-v1","devices":[{"hostname":"Quarry AP","ip_address":"192.0.2.10","upstream_ip":"192.0.2.1"}]
        })
    );
}
