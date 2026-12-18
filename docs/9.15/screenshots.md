# 9.15 website screenshot guide

Use the light and dark PNG pairs in `docs/website/assets/` for Beacon and Sonar. Each image is 1440 × 900. These are development captures with synthetic data. API responses were simulated, including the bulk results. The terminal used the TOD renderer with a fixture fleet. The RKS example shows actual CLI output with illustrative paths.

The first three images show device list import. Map conversion and review are a separate workflow. The last four images stand alone.

## Open a device preview

`915-start-{light,dark}.png`

Choose the JSON preview made from a device list in The Dude.

Alt text — Add Multiple dialog with the file picker for a TOD device preview.

## Review devices before adding them

`915-review-{light,dark}.png`

Check existing inventory, upstream hints and the projected device count.

Alt text — Six eligible routers selected and one existing device excluded from bulk import.

## Check each result

`915-results-{light,dark}.png`

Review which devices were added before retrying any failures.

Alt text — Bulk Add results showing six successful additions with individual addresses and names.

## Preview a map from The Dude

`915-maps-{light,dark}.png`

Convert the database locally, then inspect the layout in Network Topology before saving it.

Alt text — Regional backbone preview with seven devices, six links and two map tabs.

## Check probe compatibility

`915-probes-{light,dark}.png`

Review probe assignments and notification transitions. Imported checks and delivery stay inactive.

Alt text — Saved map with CPU and memory readings supported and ping and uptime marked for review.

## Adapt a check for TOD Alerts

`915-alerts-{light,dark}.png`

Choose a threshold and destination. The new rule starts disabled.

Alt text — CPU warning draft for Cedar Ridge with an 85 percent threshold over three polls.

## Monitor devices behind a gateway

`915-downstream-{light,dark}.png`

Select a saved device from The Dude and reserve a WireGuard address for downstream monitoring.

Alt text — Gateway with three enrolled targets, one reservation and a new downstream device selected.

## Plan for capacity

`915-forecast-{light,dark}.png`

Compare historical averages with a planning threshold for CPU, memory, disk and interface traffic.

Alt text — Five utilization charts with a 90 percent threshold and a 100 Mbps interface.

## Check the fleet from a terminal

`915-terminal-{light,dark}.png`

Browse devices and inspect the selected router’s last readings.

Alt text — TOD terminal showing 23 online devices and one offline device with Cedar Ridge selected.

## Filter a preview with RKS

`915-rks-{light,dark}.png`

Search a local batch before importing. This example finds two of 24 devices and makes no inventory changes.

Alt text — Terminal output listing two matching devices and their upstream addresses.
