"""Offline, autoescaped HTML mail. Keep the plain-text alternative at each call site."""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

_env = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates" / "email"),
    autoescape=True,
    undefined=StrictUndefined,
)
_COLORS = {
    "critical": ("#a82941", "#ffeaed"),
    "warning": ("#884b00", "#fff0d7"),
    "info": ("#1d4acd", "#e7eeff"),
    "resolved": ("#006a4c", "#def8ed"),
}


def render_email(
    title: str,
    footer: str,
    *,
    intro: str = "",
    rows: tuple[tuple[str, object], ...] = (),
    state: str = "",
    tone: str = "info",
    reset_url: str | None = None,
) -> str:
    ink, tint = _COLORS.get(tone, _COLORS["info"])
    return _env.get_template("message.html").render(
        title=title,
        intro=intro,
        rows=rows,
        state=state,
        ink=ink,
        tint=tint,
        reset_url=reset_url,
        footer=footer,
    )
