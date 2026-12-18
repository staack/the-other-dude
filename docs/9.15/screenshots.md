# 9.15 walkthrough

[Setup and command reference](README.md) · Screenshots use synthetic data. Select a screenshot for the full image.

## Import devices from The Dude

Export a CSV with device names and IPv4 addresses. Copy the destination organization ID from Add Device → Add Multiple → The Dude import. Run the preview locally in a private directory. Open the resulting JSON in TOD, check conflicts and choose a credential profile. Only selected names and addresses are submitted. Upstream links are hints. Adding devices can start polling, and successful additions persist if others fail.

### Open a device preview

Choose the JSON preview made from a device list in The Dude.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-start-dark.png">
  <img src="../website/assets/915-start-light.png" alt="Add Multiple dialog with the file picker for a TOD device preview." width="1440">
</picture>

### Review devices before adding them

Check existing inventory, upstream hints and the projected device count.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-review-dark.png">
  <img src="../website/assets/915-review-light.png" alt="Six eligible routers selected and one existing device excluded from bulk import." width="1440">
</picture>

### Check each result

Review which devices were added before retrying any failures.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-results-dark.png">
  <img src="../website/assets/915-results-light.png" alt="Bulk Add results showing six successful additions with individual addresses and names." width="1440">
</picture>

## Import maps and review probes

Map import is a separate, experimental workflow tested with RouterOS 7.23.7. Keep the original database export private. Convert it locally, inspect the JSON and open it under Network Topology → The Dude maps. Saving replaces the organization’s previous layout. It does not enroll routers, execute scripts or enable imported checks or delivery. For supported metrics, choose Adapt for Alerts, review the threshold and channel, then enable the saved rule in Alerts when ready.

### Preview a map from The Dude

Convert the database locally, then inspect the layout in Network Topology before saving it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-maps-dark.png">
  <img src="../website/assets/915-maps-light.png" alt="Regional backbone preview with seven devices, six links and two map tabs." width="1440">
</picture>

### Check probe compatibility

Review probe assignments and notification transitions. Imported checks and delivery stay inactive.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-probes-dark.png">
  <img src="../website/assets/915-probes-light.png" alt="Saved map with CPU and memory readings supported and ping and uptime marked for review." width="1440">
</picture>

### Adapt a check for TOD Alerts

Choose a threshold and destination. The new rule starts disabled.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-alerts-dark.png">
  <img src="../website/assets/915-alerts-light.png" alt="CPU warning draft for Cedar Ridge with an 85 percent threshold over three polls." width="1440">
</picture>

## Monitor devices behind a gateway

Under VPN → Downstream monitoring, choose an enabled WireGuard gateway. Select a saved Dude device or enter its name and private IPv4 address. Reserve an alias, review and apply the generated RouterOS rules, then test SNMP before enrolling. Each target needs its own VPN address.

### Monitor devices behind a gateway

Select a saved device from The Dude and reserve a WireGuard address for downstream monitoring.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-downstream-dark.png">
  <img src="../website/assets/915-downstream-light.png" alt="Gateway with three enrolled targets, one reservation and a new downstream device selected." width="1440">
</picture>

## Forecast capacity

Open Fleet Health → Capacity forecast and choose a device. Enter the interface speed for traffic forecasts. Change the planning threshold to compare estimates without changing alert rules. Estimates require at least 23 usable days in the last 28 days. An uncertain trend means the model cannot reliably project a crossing.

### Plan for capacity

Compare historical averages with a planning threshold for CPU, memory, disk and interface traffic.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-forecast-dark.png">
  <img src="../website/assets/915-forecast-light.png" alt="Five utilization charts with a 90 percent threshold and a 100 Mbps interface." width="1440">
</picture>

## Terminal access and RKS search

Use tod connect with an SSH key and a configured TOD gateway to view the fleet. The separate tod preview command can use RKS to search a temporary local batch by name or address. RKS is optional. Filtering the preview makes no inventory changes.

### Check the fleet from a terminal

Browse devices and inspect the selected router’s last readings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-terminal-dark.png">
  <img src="../website/assets/915-terminal-light.png" alt="TOD terminal showing 23 online devices and one offline device with Cedar Ridge selected." width="1440">
</picture>

### Filter a preview with RKS

Search a local batch before importing. This example finds two of 24 devices and makes no inventory changes.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../website/assets/915-rks-dark.png">
  <img src="../website/assets/915-rks-light.png" alt="Terminal output listing two matching devices and their upstream addresses." width="1440">
</picture>
