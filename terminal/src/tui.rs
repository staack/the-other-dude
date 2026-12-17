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
    time::Duration,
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
}

#[derive(Deserialize)]
struct Page {
    items: Vec<Row>,
    total: usize,
}

#[derive(Deserialize)]
struct Row {
    #[serde(alias = "device_hostname")]
    hostname: Option<String>,
    ip_address: Option<String>,
    status: String,
    model: Option<String>,
    last_seen: Option<String>,
    severity: Option<String>,
    message: Option<String>,
}

fn fetch(client: &Client, opts: &Options, alerts: bool, page: usize, filter: &str) -> Result<Page> {
    let path = if alerts {
        "alerts?status=firing&per_page=25"
    } else {
        "devices?page_size=25&sort_by=hostname&sort_order=asc"
    };
    let url = opts
        .server
        .join(&format!("/api/tenants/{}/{path}&page={page}", opts.tenant))?;
    let token = crate::ssh::gateway_key(&opts.key_file)?;
    let mut req = client.get(url).bearer_auth(token);
    if !alerts && !filter.is_empty() {
        req = req.query(&[("search", filter)]);
    }
    let response = req
        .send()
        .map_err(|_| anyhow::anyhow!("Cannot reach TOD. Check address and TLS."))?;
    ensure!(
        response.status().is_success(),
        "TOD returned HTTP {}",
        response.status()
    );
    Ok(response.json()?)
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
    terminal::enable_raw_mode()?;
    let _screen = Screen;
    execute!(out, EnterAlternateScreen, Hide)?;
    loop {
        let (w, h) = terminal::size()?;
        let accent = if beacon { Color::DarkBlue } else { Color::Cyan };
        let count = usize::from(h.saturating_sub(7)).max(1);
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
                MoveTo(0, 3 + (i - start) as u16),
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
        let footer = editing
            .as_ref()
            .map(|s| format!("Find device: {s}_"))
            .unwrap_or_else(|| {
                "1 Devices  2 Firing  / Find  ↑↓ Select  ←→ Page  R Reload  T Theme  Q Quit".into()
            });
        queue!(
            out,
            MoveTo(0, h.saturating_sub(3)),
            Print(clean(&detail, w)),
            MoveTo(0, h.saturating_sub(1)),
            SetForegroundColor(accent),
            Print(clean(&footer, w)),
            ResetColor
        )?;
        out.flush()?;
        let Event::Key(key) = event::read()? else {
            continue;
        };
        if key.kind == KeyEventKind::Release {
            continue;
        }
        if key.code == KeyCode::Char('c') && key.modifiers.contains(KeyModifiers::CONTROL) {
            break;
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
                KeyCode::Char('r') => (),
                _ => continue,
            }
        }
        selected = 0;
        data = fetch(&client, &opts, alerts, page, &filter)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strips_terminal_controls() {
        assert_eq!(clean("AP\x1b[2J\r\n\u{009b}", 30), "AP[2J");
        assert_eq!(clean("long", 3), "lo");
    }
}
