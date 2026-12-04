#!/usr/bin/env python3
"""Build and verify the two-item Finder window for the macOS installer."""

from argparse import ArgumentParser
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from dmgbuild import build_dmg
from ds_store import DSStore


PACKAGING = Path(__file__).resolve().parent
PLATFORM = PACKAGING.parent
ROOT = PLATFORM.parent
GUI = PLATFORM / "surfaces/gui"
WINDOW_SIZE = (640, 350)
ICON_SIZE = 100
APPLICATIONS = "Applications"


def icon_positions(app_name: str) -> dict[str, tuple[int, int]]:
    return {app_name: (174, 175), APPLICATIONS: (466, 175)}


def verify_notices(app: Path) -> None:
    resources = app / "Contents/Resources"
    originals = {
        "LICENSE": ROOT / "LICENSE",
        "NOTICE": ROOT / "NOTICE",
        "TRADEMARK.md": ROOT / "TRADEMARK.md",
        "third-party-licenses/OpenWorker-MIT.txt": PLATFORM / "LICENSE",
        "third-party-licenses/Manrope-OFL.txt": GUI / "src/fonts/OFL.txt",
    }
    reader_notices = GUI / "vendor/kdna-reader-browser/distribution-notices"
    if not (reader_notices / "index.html").is_file():
        raise ValueError("The Reader attribution index is missing from the build sources")
    originals.update({
        str(Path("third-party-licenses/kdna-reader-notices") / path.relative_to(reader_notices)): path
        for path in reader_notices.rglob("*") if path.is_file()
    })
    for name, original in originals.items():
        packaged = resources / name
        if not packaged.is_file() or packaged.read_bytes() != original.read_bytes():
            raise ValueError(f"Installer app is missing the original {name}")


def verify_image(image: Path, app_name: str) -> None:
    with TemporaryDirectory(prefix="kdna-dmg-verify-") as mount:
        subprocess.run([
            "hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
            "-mountpoint", mount, str(image),
        ], check=True, stdout=subprocess.DEVNULL)
        try:
            volume = Path(mount)
            visible = {path.name for path in volume.iterdir() if not path.name.startswith(".")}
            if visible != set(icon_positions(app_name)):
                raise ValueError(f"Unexpected items in the Finder window: {sorted(visible)}")
            applications = volume / APPLICATIONS
            if not applications.is_symlink() or applications.readlink() != Path("/Applications"):
                raise ValueError("The Applications shortcut must open /Applications")
            with DSStore.open(str(volume / ".DS_Store"), "r") as store:
                view = store["."]["icvp"]
                if view["iconSize"] != ICON_SIZE or view["backgroundType"] != 2 or not view["showIconPreview"]:
                    raise ValueError("Installer icon layout or background is missing")
                for name, position in icon_positions(app_name).items():
                    if store[name]["Iloc"] != position:
                        raise ValueError(f"Incorrect installer position for {name}")
            verify_notices(volume / app_name)
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True, stdout=subprocess.DEVNULL)
    print("Verified the Finder layout, Applications shortcut and bundled license files.")


def make_image(app: Path, image: Path) -> None:
    verify_notices(app)
    image.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".kdna-dmg-", dir=image.parent) as directory:
        candidate = Path(directory) / image.name
        build_dmg(str(candidate), app.stem, settings={
            "format": "UDZO",
            "files": [str(app)],
            "symlinks": {APPLICATIONS: "/Applications"},
            "background": str(PACKAGING / "dmg-background.tiff"),
            "window_rect": ((200, 120), WINDOW_SIZE),
            "icon_locations": icon_positions(app.name),
            "icon_size": ICON_SIZE,
            "text_size": 14,
            "show_icon_preview": True,
        })
        verify_image(candidate, app.name)
        candidate.replace(image)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--verify", action="store_true", help="verify an existing image")
    args = parser.parse_args()
    if args.verify:
        verify_image(args.image, args.app.name)
    else:
        make_image(args.app.resolve(), args.image.resolve())
