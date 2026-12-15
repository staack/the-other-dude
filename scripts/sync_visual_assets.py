"""Keep the offline website and isolated frontend Docker context in sync."""

import argparse
from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs/website"
APP = ROOT / "frontend"
PRINT = ROOT / "backend/app/templates/fonts"
PAIRS = [
    *[
        (SITE / "fonts" / name, PRINT / name)
        for name in (
            "space-grotesk.woff2",
            "Space-Grotesk-LICENSE.txt",
            "IBM-Plex-Sans-LICENSE.txt",
            "ibm-plex-sans-latin-400.woff2",
            "ibm-plex-sans-latin-600.woff2",
            "ibm-plex-mono-v20-latin-regular.woff2",
        )
    ],
    (SITE / "palette.css", APP / "src/palette.css"),
    (SITE / "favicon.svg", APP / "public/favicon.svg"),
    *[
        (SITE / "fonts" / name, APP / "src/assets/fonts" / name)
        for name in (
            "space-grotesk.woff2",
            "Space-Grotesk-LICENSE.txt",
            "IBM-Plex-Sans-LICENSE.txt",
            "ibm-plex-sans-latin-400.woff2",
            "ibm-plex-sans-latin-500.woff2",
            "ibm-plex-sans-latin-600.woff2",
        )
    ],
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for src, dst in PAIRS:
        if args.check:
            if not dst.exists() or src.read_bytes() != dst.read_bytes():
                raise SystemExit(f"Out of sync: {dst.relative_to(ROOT)}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            copyfile(src, dst)


if __name__ == "__main__":
    main()
