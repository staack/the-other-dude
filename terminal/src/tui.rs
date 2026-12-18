use anyhow::{ensure, Result};
use crossterm::{
    cursor::{Hide, MoveTo, Show},
    event::{self, Event, KeyCode, KeyEventKind, KeyModifiers},
    execute, queue,
    style::{Color, Print, ResetColor, SetForegroundColor},
    terminal::{self, Clear, ClearType, EnterAlternateScreen, LeaveAlternateScreen},
};
use reqwest::{blocking::Client, redirect::Policy, Url};
use serde::Deserialize;
use std::{
    io::{self, IsTerminal, Write},
    time::{Duration, Instant},
};
use uuid::Uuid;

#[derive(clap::Args)]
pub struct Options {
    #[arg(long)]
    server: Url,
    #[arg(long)]
    tenant: Uuid,
    #[arg(long)]
    key_file: std::path::PathBuf,
    /// Use Beacon colors on a light terminal (default Sonar).
    #[arg(long)]
    beacon: bool,
    /// Enable confirmed acknowledgement and one-hour silence (requires alerts:write).
    #[arg(long)]
    allow_alert_actions: bool,
    #[arg(long, default_value_t=30, value_parser=clap::value_parser!(u64).range(10..=3600))]
    refresh_seconds: u64,
}

#[derive(Deserialize)]
struct Page {
    items: Vec<Row>,
    total: usize,
    #[serde(skip)]
    totals: Option<String>,
}

#[derive(Deserialize)]
struct Row {
    id: String,
    tenant_id: String,
    uptime_seconds: Option<u64>,
    last_cpu_load: Option<i32>,
    last_memory_used_pct: Option<i32>,
    acknowledged_at: Option<String>,
    silenced_until: Option<String>,
    #[serde(alias = "device_hostname")]
    hostname: Option<String>,
    ip_address: Option<String>,
    status: String,
    model: Option<String>,
    last_seen: Option<String>,
    severity: Option<String>,
    message: Option<String>,
}

fn inventory(rows: Vec<Row>, page: usize, filter: &str) -> Page {
    let online = rows.iter().filter(|r| r.status == "online").count();
    let offline = rows.iter().filter(|r| r.status == "offline").count();
    let totals = Some(format!(
        "Fleet {}   Online {online}   Offline {offline}   Other {}",
        rows.len(),
        rows.len() - online - offline
    ));
    let search = filter.to_lowercase();
    let mut items: Vec<_> = rows
        .into_iter()
        .filter(|r| {
            search.is_empty()
                || [&r.hostname, &r.ip_address]
                    .into_iter()
                    .flatten()
                    .any(|field| field.to_lowercase().contains(&search))
        })
        .collect();
    let total = items.len();
    items = items.into_iter().skip((page - 1) * 25).take(25).collect();
    Page {
        items,
        total,
        totals,
    }
}

fn fetch(client: &Client, opts: &Options, alerts: bool, page: usize, filter: &str) -> Result<Page> {
    let path = if alerts {
        format!("alerts?status=firing&per_page=25&page={page}")
    } else {
        "fleet/summary".into()
    };
    let url = opts
        .server
        .join(&format!("/api/tenants/{}/{path}", opts.tenant))?;
    let response = client
        .get(url)
        .bearer_auth(crate::ssh::gateway_key(&opts.key_file)?)
        .send()
        .map_err(|_| anyhow::anyhow!("Cannot reach TOD. Check address and TLS."))?;
    ensure!(
        response.status().is_success(),
        "TOD returned HTTP {}",
        response.status()
    );
    let tenant = opts.tenant.to_string();
    if alerts {
        let data: Page = response.json()?;
        ensure!(
            data.items.iter().all(|r| r.tenant_id == tenant),
            "Unexpected alert organization"
        );
        Ok(data)
    } else {
        let rows: Vec<Row> = response.json()?;
        ensure!(
            rows.iter().all(|r| r.tenant_id == tenant),
            "Unexpected fleet organization"
        );
        Ok(inventory(rows, page, filter))
    }
}

#[derive(Clone, Copy)]
enum Action {
    Acknowledge,
    Silence,
}
impl Action {
    fn label(self) -> &'static str {
        match self {
            Self::Acknowledge => "Acknowledge",
            Self::Silence => "Silence for 60 min",
        }
    }
    fn apply(self, client: &Client, opts: &Options, id: Uuid) -> Result<&'static str> {
        ensure!(opts.allow_alert_actions, "Read-only gateway");
        let path = match self {
            Self::Acknowledge => "acknowledge",
            Self::Silence => "silence",
        };
        let url = opts
            .server
            .join(&format!("/api/tenants/{}/alerts/{id}/{path}", opts.tenant))?;
        let request = client
            .post(url)
            .bearer_auth(crate::ssh::gateway_key(&opts.key_file)?);
        let request = match self {
            Self::Acknowledge => request,
            Self::Silence => request.json(&serde_json::json!({"duration_minutes":60})),
        };
        Ok(match request.send() {
            Ok(r) if r.status().is_success() => "Alert updated",
            Ok(r) if r.status().as_u16() == 403 => "Denied. Check alerts:write scope",
            Ok(r) if r.status().is_client_error() => "Request rejected. Check current alert",
            _ => "Update uncertain. Verify before retrying",
        })
    }
}

fn percent(v: Option<i32>) -> String {
    v.map_or_else(|| "—".into(), |n| format!("{n}%"))
}
fn selection(data: &Page, previous: Option<&str>) -> usize {
    data.items
        .iter()
        .position(|r| Some(r.id.as_str()) == previous)
        .unwrap_or(0)
}

struct Screen;
impl Drop for Screen {
    fn drop(&mut self) {
        let _ = execute!(io::stdout(), ResetColor, Show, LeaveAlternateScreen);
        let _ = terminal::disable_raw_mode();
    }
}

// Never interpret terminal controls from inventory or notification fields.
fn clean(text: &str, width: u16) -> String {
    text.chars()
        .filter(|c| !c.is_control())
        .take(width.saturating_sub(1) as usize)
        .collect()
}

pub fn run(opts: Options) -> Result<()> {
    ensure!(
        opts.server.scheme() == "https"
            && opts.server.username().is_empty()
            && opts.server.password().is_none()
            && opts.server.path() == "/"
            && opts.server.query().is_none()
            && opts.server.fragment().is_none(),
        "Use an HTTPS origin without credentials or path"
    );
    let client = Client::builder()
        .timeout(Duration::from_secs(10))
        .redirect(Policy::none())
        .build()?;
    let mut out = io::stdout();
    ensure!(
        out.is_terminal() && io::stdin().is_terminal(),
        "Interactive terminal required"
    );
    let mut beacon = opts.beacon;
    let (mut alerts, mut page, mut selected) = (false, 1, 0usize);
    let mut filter = String::new();
    let mut editing: Option<String> = None;
    let mut data = fetch(&client, &opts, alerts, page, &filter)?;
    let interval = Duration::from_secs(opts.refresh_seconds);
    let mut next = Instant::now() + interval;
    let mut pending: Option<(Action, Uuid)> = None;
    let mut notice = "";
    terminal::enable_raw_mode()?;
    let _screen = Screen;
    execute!(out, EnterAlternateScreen, Hide)?;
    loop {
        let paused = pending.is_some() || editing.is_some();
        if !paused && Instant::now() >= next {
            let previous = data.items.get(selected).map(|r| r.id.clone());
            let mut updated = fetch(&client, &opts, alerts, page, &filter)?;
            if page > 1 && updated.items.is_empty() {
                page = 1;
                updated = fetch(&client, &opts, alerts, page, &filter)?;
            }
            selected = selection(&updated, previous.as_deref());
            data = updated;
            next = Instant::now() + interval;
        }
        let (w, h) = terminal::size()?;
        let accent = if beacon { Color::DarkBlue } else { Color::Cyan };
        let count = usize::from(h.saturating_sub(9)).max(1);
        let start = (selected / count) * count;
        queue!(
            out,
            MoveTo(0, 0),
            Clear(ClearType::All),
            SetForegroundColor(accent)
        )?;
        let title = if alerts { "Firing alerts" } else { "Devices" };
        let theme = if beacon { "Beacon" } else { "Sonar" };
        queue!(
            out,
            Print(clean(
                &format!(
                    "TOD / {theme}    {title} · {} results    Page {page}",
                    data.total
                ),
                w
            )),
            ResetColor,
            MoveTo(0, 1),
            Print(clean(
                &format!(
                    "Organization {}  {}",
                    opts.tenant,
                    if alerts { "" } else { &filter }
                ),
                w
            ))
        )?;
        let summary = data
            .totals
            .as_deref()
            .unwrap_or(if opts.allow_alert_actions {
                "A Acknowledge   S Silence 60m   Confirm with Y"
            } else {
                "Read-only · includes silenced events"
            });
        let refresh = if paused {
            "Paused".into()
        } else {
            format!("Refresh {}s", opts.refresh_seconds)
        };
        queue!(
            out,
            MoveTo(0, 2),
            Print(clean(&format!("{summary}   {refresh}"), w))
        )?;
        for (i, row) in data.items.iter().enumerate().skip(start).take(count) {
            let name = row.hostname.as_deref().unwrap_or("Unknown");
            let state = row.severity.as_ref().unwrap_or(&row.status);
            let value = row.ip_address.as_deref().unwrap_or("");
            if i == selected {
                queue!(out, SetForegroundColor(accent))?;
            }
            let marker = if i == selected { ">" } else { " " };
            queue!(
                out,
                MoveTo(0, 4 + (i - start) as u16),
                Print(clean(&format!("{marker} {state:12} {value:16} {name}"), w)),
                ResetColor
            )?;
        }
        let detail = match data.items.get(selected) {
            Some(row) if alerts => row.message.clone().unwrap_or_default(),
            Some(row) => format!(
                "{} · Last seen {}",
                row.model.as_deref().unwrap_or("Unknown model"),
                row.last_seen.as_deref().unwrap_or("never")
            ),
            None => "No results".into(),
        };
        let metrics = match data.items.get(selected) {
            Some(row) if alerts => format!(
                "{} · Silence until {}",
                if row.acknowledged_at.is_some() {
                    "Acknowledged"
                } else {
                    "Unacknowledged"
                },
                row.silenced_until.as_deref().unwrap_or("—")
            ),
            Some(row) => format!(
                "Last CPU {}   Memory {}   Uptime {}",
                percent(row.last_cpu_load),
                percent(row.last_memory_used_pct),
                row.uptime_seconds.map_or_else(
                    || "—".into(),
                    |s| format!("{}d {}h {}m", s / 86400, s / 3600 % 24, s / 60 % 60)
                )
            ),
            None => String::new(),
        };
        let footer = editing
            .as_ref()
            .map(|s| format!("Find device: {s}_"))
            .unwrap_or_else(|| {
                "1 Devices  2 Firing  / Find  ↑↓ Select  ←→ Page  R Reload  T Theme  Q Quit".into()
            });
        let footer = if let Some((action, id)) = pending {
            format!("{}? Y yes / Esc cancel · {id}", action.label())
        } else {
            footer
        };
        queue!(
            out,
            MoveTo(0, h.saturating_sub(4)),
            Print(clean(&metrics, w)),
            MoveTo(0, h.saturating_sub(3)),
            Print(clean(&detail, w)),
            MoveTo(0, h.saturating_sub(2)),
            Print(clean(notice, w)),
            MoveTo(0, h.saturating_sub(1)),
            SetForegroundColor(accent),
            Print(clean(&footer, w)),
            ResetColor
        )?;
        out.flush()?;
        if !paused && !event::poll(next.saturating_duration_since(Instant::now()))? {
            continue;
        }
        let Event::Key(key) = event::read()? else {
            continue;
        };
        if key.kind == KeyEventKind::Release {
            continue;
        }
        if key.code == KeyCode::Char('c') && key.modifiers.contains(KeyModifiers::CONTROL) {
            break;
        }
        notice = "";
        if let Some((action, id)) = pending.take() {
            if key.code == KeyCode::Char('Y') {
                notice = action.apply(&client, &opts, id)?;
                next = Instant::now();
            }
            continue;
        }
        if let Some(s) = editing.as_mut() {
            match key.code {
                KeyCode::Enter => {
                    filter = editing.take().unwrap();
                    alerts = false;
                    page = 1;
                }
                KeyCode::Esc => {
                    editing = None;
                    continue;
                }
                KeyCode::Backspace => {
                    s.pop();
                    continue;
                }
                KeyCode::Char(c) if s.len() < 120 => {
                    s.push(c);
                    continue;
                }
                _ => continue,
            }
        } else {
            match key.code {
                KeyCode::Char('q') | KeyCode::Esc => break,
                KeyCode::Char('1' | '2') => {
                    alerts = key.code == KeyCode::Char('2');
                    page = 1;
                    filter.clear();
                }
                KeyCode::Char('/') => {
                    editing = Some(String::new());
                    continue;
                }
                KeyCode::Char('t') => {
                    beacon = !beacon;
                    continue;
                }
                KeyCode::Down => {
                    selected = (selected + 1).min(data.items.len().saturating_sub(1));
                    continue;
                }
                KeyCode::Up => {
                    selected = selected.saturating_sub(1);
                    continue;
                }
                KeyCode::Left if page > 1 => page -= 1,
                KeyCode::Right if page * 25 < data.total => page += 1,
                KeyCode::Char('a' | 's') if alerts && opts.allow_alert_actions => {
                    if let Some(row) = data.items.get(selected) {
                        let action = if key.code == KeyCode::Char('a') {
                            Action::Acknowledge
                        } else {
                            Action::Silence
                        };
                        pending = Some((action, Uuid::parse_str(&row.id)?));
                    }
                    continue;
                }
                KeyCode::Char('r') => {
                    next = Instant::now();
                    continue;
                }
                _ => continue,
            }
        }
        selected = 0;
        data = fetch(&client, &opts, alerts, page, &filter)?;
        next = Instant::now() + interval;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn whole_fleet_totals_and_stable_selection() {
        let rows=(0..27).map(|i|serde_json::from_value(serde_json::json!({"id":i.to_string(),"tenant_id":"x","hostname":format!("AP{i}"),"status":if i==0{"offline"}else{"online"}})).unwrap()).collect();
        let data = inventory(rows, 1, "ap2");
        assert_eq!(data.total, 8);
        assert_eq!(selection(&data, Some("21")), 2);
        assert_eq!(selection(&data, Some("gone")), 0);
        assert_eq!(
            data.totals.unwrap(),
            "Fleet 27   Online 26   Offline 1   Other 0"
        );
    }
    #[test]
    fn strips_terminal_controls() {
        assert_eq!(clean("AP\x1b[2J\r\n\u{009b}", 30), "AP[2J");
        assert_eq!(clean("long", 3), "lo");
    }
}
