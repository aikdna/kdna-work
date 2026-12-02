#!/usr/bin/env python3
"""Verify the Finder document claims in the app that will actually ship."""

import argparse
import json
import plistlib
from pathlib import Path
from xml.parsers.expat import ExpatError


WORK_TYPE = "com.aikdna.kdna.asset"
READER_TYPE = "private.kdna.judgment-asset"
WORK_MIME = "application/vnd.kdna.asset"
WORK_ALLOWED_ROLES = ("Editor", "Viewer")
READER_ALLOWED_ROLES = ("Viewer",)
ERROR = "KDNA_MACOS_DOCUMENT_TYPES_INVALID"


def check_macos_kdna_associations(app: Path) -> None:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as exc:
        raise SystemExit(f"{ERROR}: cannot read the app's Info.plist") from exc
    if not isinstance(info, dict):
        raise SystemExit(f"{ERROR}: Info.plist has no dictionary")

    declarations = info.get("CFBundleDocumentTypes")
    if not isinstance(declarations, list):
        raise SystemExit(f"{ERROR}: missing Finder document declarations")
    for uti, rank, extensions, allowed_roles in (
        (WORK_TYPE, "Owner", ["kdna"], WORK_ALLOWED_ROLES),
        (READER_TYPE, "Alternate", [], READER_ALLOWED_ROLES),
    ):
        matches = [item for item in declarations if isinstance(item, dict) and item.get("LSItemContentTypes") == [uti]]
        if (
            len(matches) != 1
            or matches[0].get("CFBundleTypeRole") not in allowed_roles
            or matches[0].get("LSHandlerRank") != rank
            or matches[0].get("CFBundleTypeExtensions", []) != extensions
        ):
            role_label = "/".join(allowed_roles)
            raise SystemExit(f"{ERROR}: expected one {rank} {role_label} declaration for {uti}")
    if len(declarations) != 2:
        raise SystemExit(f"{ERROR}: extra Finder document declarations")

    exports = info.get("UTExportedTypeDeclarations")
    if not isinstance(exports, list) or len(exports) != 1 or not isinstance(exports[0], dict):
        raise SystemExit(f"{ERROR}: only the Work UTI should be exported")
    exported = exports[0]
    tags = exported.get("UTTypeTagSpecification")
    if (
        exported.get("UTTypeIdentifier") != WORK_TYPE
        or exported.get("UTTypeConformsTo") != ["public.data"]
        or not isinstance(tags, dict)
        or tags.get("public.filename-extension") != ["kdna"]
        or tags.get("public.mime-type") != WORK_MIME
    ):
        raise SystemExit(f"{ERROR}: Work's .kdna type or MIME declaration changed")
    print("Finder .kdna Editor/Viewer declarations verified for Work and Reader assets")


def check_tauri_kdna_associations(conf_path: Path) -> None:
    """Verify the source `tauri.conf.json` declares Work as Editor/Owner for `.kdna`."""
    try:
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{ERROR}: cannot read tauri.conf.json") from exc
    associations = ((conf.get("bundle") or {}).get("fileAssociations")) if isinstance(conf, dict) else None
    if not isinstance(associations, list) or len(associations) != 2:
        raise SystemExit(f"{ERROR}: expected two bundle.fileAssociations entries in tauri.conf.json")
    work = [a for a in associations if isinstance(a, dict) and a.get("contentTypes") == [WORK_TYPE]]
    reader = [a for a in associations if isinstance(a, dict) and a.get("contentTypes") == [READER_TYPE]]
    if (
        len(work) != 1
        or work[0].get("role") != "Editor"
        or work[0].get("rank") != "Owner"
        or work[0].get("ext") != ["kdna"]
        or work[0].get("mimeType") != WORK_MIME
        or (work[0].get("exportedType") or {}).get("identifier") != WORK_TYPE
        or (work[0].get("exportedType") or {}).get("conformsTo") != ["public.data"]
    ):
        raise SystemExit(f"{ERROR}: tauri.conf.json Work association must be Editor/Owner for {WORK_TYPE}")
    if (
        len(reader) != 1
        or reader[0].get("role") != "Viewer"
        or reader[0].get("rank") != "Alternate"
        or reader[0].get("ext") != []
        or "exportedType" in reader[0]
    ):
        raise SystemExit(f"{ERROR}: tauri.conf.json Reader association must be Viewer/Alternate for {READER_TYPE}")
    print("tauri.conf.json .kdna Editor/Owner and Reader Alternate declarations verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, nargs="?", help="the built macOS .app bundle")
    parser.add_argument("--tauri-conf", type=Path, help="verify source tauri.conf.json fileAssociations")
    args = parser.parse_args()
    if args.tauri_conf is not None:
        check_tauri_kdna_associations(args.tauri_conf)
    if args.app is not None:
        check_macos_kdna_associations(args.app)
    if args.app is None and args.tauri_conf is None:
        parser.error("supply an .app bundle path and/or --tauri-conf")
