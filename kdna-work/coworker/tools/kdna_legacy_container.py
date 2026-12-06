"""Self-contained legacy 0.1.0 KDNA container I/O (replaces retired vendor/kdna-python-sdk).

All Container 0.6.0 / native KDNA operations (including protected AEAD assets,
section containers, drafting, review, and diff) run through the bundled
``@aikdna/kdna-cli`` via ``coworker.tools.kdna_native``.

This minimal stdlib + ``cbor2`` module exists solely to preserve backward
compatibility for legacy 0.1.0 local containers (such as ``personal_asset.py``
memory stores, ``kdna_migrate.py`` 0.35-era container upgrades, and historical
0.1.0 test fixtures) without shipping or installing ``vendor/kdna-python-sdk``.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import struct
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cbor2

MIMETYPE = "application/vnd.kdna.asset"
REQUIRED_DIR_ENTRIES = ("mimetype", "kdna.json", "payload.kdnab")
REMOVED_ALIASES = {
    "kdna_spec": "format_version",
    "kdna_version": "format_version",
    "spec_version": "format_version",
}
ALLOWED_TOP_LEVEL_ENTRIES = {
    "mimetype",
    "kdna.json",
    "payload.kdnab",
    "checksums.json",
    "authoring",
    "KDNA_Core.json",
    "KDNA_Patterns.json",
    "KDNA_Scenarios.json",
    "KDNA_Cases.json",
    "KDNA_Reasoning.json",
    "KDNA_Evolution.json",
    "release",
    "signature",
    "components",
}
FORBIDDEN_LEGACY_TOP_LEVEL = {"store", "server", "vendor", "packages"}
ALLOWED_LINEAGE_TYPES = {"original", "fork"}
ALLOWED_ACCESS_MODES = {"public", "licensed", "remote"}
LEGACY_PROFILES = {"judgment-profile-v1", "judgment-v1", "domain-judgment-v1"}

DOS_EPOCH_TIME = 0
DOS_EPOCH_DATE = 1
RUNTIME_CAPSULE_CONTRACT_VERSION = "0.1.0"
DIGEST_PROFILE = "kdna.digest-evidence"
DIGEST_PROFILE_VERSION = "0.1.0"
BASIS = {
    "asset": "kdna.digest-basis.container-bytes",
    "content": "kdna.digest-basis.content-tree",
    "runtime_entry_set": "kdna.digest-basis.runtime-entry-set",
}


class KDNAFormatError(ValueError):
    """Raised when a legacy 0.1.0 .kdna container is structurally invalid."""


@dataclass
class Entry:
    name: str
    data: bytes


@dataclass
class Layout:
    kind: str
    mimetype: str
    manifest: Dict[str, Any]
    payload: Any
    entries: Dict[str, Entry]


def _sha256(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def _crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def compute_runtime_entry_set_digest(manifest_bytes: bytes, payload_bytes: bytes) -> str:
    entries = {
        "kdna.json": hashlib.sha256(manifest_bytes).hexdigest(),
        "payload.kdnab": hashlib.sha256(payload_bytes).hexdigest(),
    }
    combined = "\n".join(f"{name}:{entries[name]}" for name in sorted(entries))
    return f"sha256:{hashlib.sha256(combined.encode('utf-8')).hexdigest()}"


def read_layout(data: bytes) -> Layout:
    """Read a legacy 0.1.0 ZIP container from raw bytes."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise KDNAFormatError("empty container bytes")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise KDNAFormatError(f"not a valid zip container: {exc}") from exc

    entries: Dict[str, Entry] = {}
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            entries[info.filename] = Entry(name=info.filename, data=zf.read(info.filename))

    for required in REQUIRED_DIR_ENTRIES:
        if required not in entries:
            raise KDNAFormatError(f"missing required entry {required}")

    try:
        mimetype = entries["mimetype"].data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise KDNAFormatError(f"invalid mimetype encoding: {exc}") from exc

    try:
        manifest = json.loads(entries["kdna.json"].data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KDNAFormatError(f"invalid kdna.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise KDNAFormatError("kdna.json must be a JSON object")

    try:
        payload = cbor2.loads(entries["payload.kdnab"].data)
    except Exception as exc:  # noqa: BLE001
        raise KDNAFormatError(f"invalid payload.kdnab CBOR: {exc}") from exc

    return Layout(
        kind="packaged_bytes",
        mimetype=mimetype,
        manifest=manifest,
        payload=payload,
        entries=entries,
    )


def read_layout_file(path: str) -> Layout:
    layout = read_layout(Path(path).read_bytes())
    layout.kind = "packaged_file"
    return layout


def build_checksums(source_dir: Path) -> Dict[str, Any]:
    manifest_bytes = (source_dir / "kdna.json").read_bytes()
    payload_bytes = (source_dir / "payload.kdnab").read_bytes()

    def bare_digest(value: bytes) -> str:
        return hashlib.sha256(value).hexdigest()

    return {
        "digest_profile": "kdna.digest-basis.runtime-entry-set",
        "digest_profile_version": "0.1.0",
        "covered_entries": ["kdna.json", "payload.kdnab"],
        "algorithm": "sha256",
        "manifest_digest": f"sha256:{bare_digest(manifest_bytes)}",
        "payload_digest": f"sha256:{bare_digest(payload_bytes)}",
        "entry_set_digest": compute_runtime_entry_set_digest(manifest_bytes, payload_bytes),
        "entries": {
            "kdna.json": {"value": bare_digest(manifest_bytes), "algorithm": "sha256"},
            "payload.kdnab": {"value": bare_digest(payload_bytes), "algorithm": "sha256"},
        },
    }


def _local_header(name: bytes, data: bytes, method: int) -> Tuple[bytes, bytes, int, int, int, int]:
    compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
    compressed = compressor.compress(data) + compressor.flush() if method == 8 else data
    crc = _crc32(data)
    header = bytearray(30 + len(name))
    struct.pack_into(
        "<IHHHHHIIIHH",
        header,
        0,
        0x04034B50,
        20,
        0,
        method,
        DOS_EPOCH_TIME,
        DOS_EPOCH_DATE,
        crc,
        len(compressed),
        len(data),
        len(name),
        0,
    )
    header[30:] = name
    return bytes(header), compressed, crc, DOS_EPOCH_TIME, DOS_EPOCH_DATE, len(data)


def _central_header(
    method: int,
    crc: int,
    dos_time: int,
    dos_date: int,
    compressed: bytes,
    data_length: int,
    offset: int,
    name: bytes,
) -> bytes:
    header = bytearray(46 + len(name))
    struct.pack_into(
        "<IHHHHHHIIIHHHHHII",
        header,
        0,
        0x02014B50,
        20,
        20,
        0,
        method,
        dos_time,
        dos_date,
        crc,
        len(compressed),
        data_length,
        len(name),
        0,
        0,
        0,
        0,
        0,
        offset,
    )
    header[46:] = name
    return bytes(header)


def pack(source_dir: str, output_path: str) -> Dict[str, Any]:
    """Deterministically pack a legacy 0.1.0 authoring directory into a ``.kdna`` file."""
    source = Path(source_dir).resolve()
    if not source.is_dir():
        raise ValueError(f"not a directory: {source}")
    for required in REQUIRED_DIR_ENTRIES:
        if not (source / required).is_file():
            raise ValueError(f"cannot pack: missing required entry {required}")
    mime = (source / "mimetype").read_text(encoding="utf-8")
    if mime != MIMETYPE:
        raise ValueError(f'cannot pack: mimetype is "{mime}", expected "{MIMETYPE}"')

    collected: List[Tuple[str, Path]] = []
    for path in sorted(source.rglob("*")):
        if path.is_file():
            collected.append((path.relative_to(source).as_posix(), path))

    for relative, _ in collected:
        top_level = relative.split("/")[0]
        if top_level not in ALLOWED_TOP_LEVEL_ENTRIES:
            if top_level in FORBIDDEN_LEGACY_TOP_LEVEL:
                raise ValueError(f"cannot pack forbidden top-level source entry: {top_level}")
            raise ValueError(f"cannot pack unsupported top-level entry: {top_level}")

    order = ["mimetype"] + [relative for relative, _ in collected if relative != "mimetype"]
    by_name = dict(collected)

    local_chunks: List[bytes] = []
    central_chunks: List[bytes] = []
    offset = 0
    for relative in order:
        data = MIMETYPE.encode("utf-8") if relative == "mimetype" else by_name[relative].read_bytes()
        name_bytes = relative.encode("utf-8")
        method = 0 if relative == "mimetype" else 8
        local, compressed, crc, dos_time, dos_date, data_length = _local_header(
            name_bytes, data, method
        )
        local_chunks.append(local)
        local_chunks.append(compressed)
        central_chunks.append(
            _central_header(method, crc, dos_time, dos_date, compressed, data_length, offset, name_bytes)
        )
        offset += len(local) + len(compressed)

    central_offset = offset
    central_size = sum(len(chunk) for chunk in central_chunks)
    eocd = bytearray(22)
    struct.pack_into(
        "<IHHHHIIH",
        eocd,
        0,
        0x06054B50,
        0,
        0,
        len(order),
        len(order),
        central_size,
        central_offset,
        0,
    )

    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"".join([*local_chunks, *central_chunks, bytes(eocd)]))
    return {"output_path": str(target), "entries": order}


def pack_source(source_dir: str) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".kdna", delete=False) as handle:
        tmp_path = handle.name
    try:
        pack(source_dir, tmp_path)
        return Path(tmp_path).read_bytes()
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def _verify_checksums(checksums: Dict[str, Any], layout: Layout, problems: List[str]) -> bool:
    valid = True
    digest_metadata_present = any(
        checksums.get(key) is not None
        for key in ("digest_profile", "digest_profile_version", "covered_entries")
    )
    if digest_metadata_present:
        for field in ("digest_profile", "digest_profile_version", "covered_entries"):
            if field not in checksums:
                problems.append(f"checksums: missing {field}")
                valid = False
        covered = checksums.get("covered_entries") or []
        if not isinstance(covered, list) or not covered:
            problems.append("checksums: covered_entries must be non-empty")
            valid = False
        for entry_name in covered:
            entry = layout.entries.get(entry_name)
            if entry is None:
                problems.append(f"checksums: covered entry {entry_name} is absent from the container")
                valid = False
                continue
            declared = (checksums.get("entries") or {}).get(entry_name)
            if not isinstance(declared, dict) or declared.get("value") is None:
                problems.append(f"checksums: missing entry digest for {entry_name}")
                valid = False
                continue
            actual_bare = hashlib.sha256(entry.data).hexdigest()
            declared_value = str(declared.get("value"))
            declared_bare = declared_value.removeprefix("sha256:")
            if declared_bare != actual_bare:
                problems.append(
                    f"checksums: {entry_name} digest does not match the actual entry bytes"
                )
                valid = False
        declared_set = checksums.get("entry_set_digest")
        if declared_set is not None:
            actual = compute_runtime_entry_set_digest(
                layout.entries["kdna.json"].data,
                layout.entries["payload.kdnab"].data,
            )
            if declared_set != actual:
                problems.append("checksums: entry_set_digest does not match computed value")
                valid = False
    return valid


def run_validate(layout: Layout) -> Dict[str, Any]:
    """Validate a legacy 0.1.0 container across format, schema, payload, and checksum gates."""
    result: Dict[str, Any] = {
        "format_valid": True,
        "schema_valid": True,
        "payload_valid": True,
        "checksums_valid": True,
        "load_contract_valid": True,
        "loader_compatible": True,
    }
    problems: List[str] = []

    for required in REQUIRED_DIR_ENTRIES:
        if required not in layout.entries:
            result["format_valid"] = False
            problems.append(f"format: missing required entry {required}")
    if layout.mimetype != MIMETYPE:
        result["format_valid"] = False
        problems.append(f"format: mimetype is not {MIMETYPE}")

    manifest = layout.manifest
    for field, replacement in REMOVED_ALIASES.items():
        if field in manifest:
            result["schema_valid"] = False
            problems.append(f"kdna.json: {field} is not allowed. Use {replacement}.")

    for req_field in ("format_version", "asset_id", "version", "title"):
        if not isinstance(manifest.get(req_field), str) or not manifest[req_field].strip():
            result["schema_valid"] = False
            problems.append(f"kdna.json: missing required string field '{req_field}'")

    compat = manifest.get("compatibility")
    if isinstance(compat, dict):
        if compat.get("profile") in LEGACY_PROFILES:
            result["schema_valid"] = False
            problems.append(
                f"kdna.json: compatibility.profile '{compat.get('profile')}' is legacy"
            )
        if not compat.get("profile_version"):
            result["schema_valid"] = False
            problems.append("kdna.json: compatibility.profile_version is required")
        if compat.get("min_loader_version") in {"1.0.0", "1.0"}:
            result["schema_valid"] = False
            problems.append("kdna.json: compatibility.min_loader_version is obsolete")

    lineage = manifest.get("lineage")
    if isinstance(lineage, dict):
        lin_type = lineage.get("type")
        if lin_type is not None and lin_type not in ALLOWED_LINEAGE_TYPES:
            result["schema_valid"] = False
            problems.append(
                f"kdna.json: lineage.type '{lin_type}' is not allowed (expected one of {sorted(ALLOWED_LINEAGE_TYPES)})"
            )

    authoring = manifest.get("authoring")
    if isinstance(authoring, dict) and isinstance(authoring.get("conformance"), dict):
        for field, replacement in REMOVED_ALIASES.items():
            if field in authoring["conformance"]:
                result["schema_valid"] = False
                problems.append(
                    f"kdna.json: authoring.conformance.{field} is not allowed. Use {replacement}."
                )

    payload = layout.payload
    if not isinstance(payload, dict):
        result["payload_valid"] = False
        problems.append("payload: not a CBOR object")
    else:
        payload_is_encrypted = bool(payload.get("profile") and payload.get("ciphertext"))
        encrypted_entries = (manifest.get("encryption") or {}).get("encrypted_entries")
        manifest_declares_encrypted = bool(
            (manifest.get("payload") or {}).get("encrypted")
            or (isinstance(encrypted_entries, list) and "payload.kdnab" in encrypted_entries)
        )
        if manifest_declares_encrypted and not payload_is_encrypted:
            result["payload_valid"] = False
            problems.append("payload: manifest declares encryption but payload.kdnab is not encrypted")
        if payload_is_encrypted and not manifest_declares_encrypted:
            result["payload_valid"] = False
            problems.append("payload: encrypted envelope missing manifest encryption declaration")
        if not payload_is_encrypted:
            if payload.get("profile") in LEGACY_PROFILES:
                result["payload_valid"] = False
                problems.append(f"payload: profile '{payload.get('profile')}' is legacy")
            if not payload.get("profile_version"):
                result["payload_valid"] = False
                problems.append("payload: profile_version is required")

    if "checksums.json" in layout.entries:
        checks = None
        try:
            checks = json.loads(layout.entries["checksums.json"].data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            result["checksums_valid"] = False
            problems.append(f"checksums: not valid JSON ({exc})")
        if isinstance(checks, dict):
            if not _verify_checksums(checks, layout, problems):
                result["checksums_valid"] = False

    load_contract = manifest.get("load_contract")
    if load_contract is not None and not isinstance(load_contract, dict):
        result["load_contract_valid"] = False
        problems.append("load_contract: must be an object")

    result["overall_valid"] = all(
        result[key]
        for key in (
            "format_valid",
            "schema_valid",
            "payload_valid",
            "checksums_valid",
            "load_contract_valid",
        )
    )
    result["problems"] = problems
    return result


def validate_file(path: str) -> Dict[str, Any]:
    return run_validate(read_layout_file(path))


def validate_bytes(data: bytes) -> Dict[str, Any]:
    return run_validate(read_layout(data))


def _compute_source_fingerprint(layout: Layout) -> str:
    digest = hashlib.sha256()
    for name in sorted(layout.entries):
        data = layout.entries[name].data
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def plan_load(
    data: bytes,
    *,
    has_password: bool = False,
    password: Optional[str] = None,
    entitlement: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    try:
        layout = read_layout(data)
    except KDNAFormatError as exc:
        return {
            "format_version": None,
            "asset": {},
            "access": None,
            "access_alias": None,
            "entitlement_profile": None,
            "state": "invalid",
            "required_action": "block",
            "can_load_now": False,
            "projection_policy": "none",
            "checks": {"overall_valid": False},
            "issues": [{"code": "KDNA_FORMAT_INVALID", "severity": "blocking", "message": str(exc)}],
            "source": {"kind": "packaged_bytes", "path": None},
        }

    validation = run_validate(layout)
    manifest = layout.manifest
    access = manifest.get("access") or "public"
    encryption = manifest.get("encryption") if isinstance(manifest.get("encryption"), dict) else {}
    encrypted = bool((manifest.get("payload") or {}).get("encrypted")) or bool(
        encryption.get("encrypted_entries")
    )

    entitlement_decl = manifest.get("entitlement") if isinstance(manifest.get("entitlement"), dict) else {}
    enc_profile = encryption.get("profile") if isinstance(encryption, dict) else None
    ent_profile = (
        entitlement_decl.get("profile")
        if isinstance(entitlement_decl.get("profile"), str)
        else (
            "password"
            if enc_profile in ("kdna.encryption.password", "kdna.encryption.password.scrypt")
            else ("password" if encrypted and access != "licensed" else None)
        )
    )

    plan: Dict[str, Any] = {
        "format_version": manifest.get("format_version"),
        "asset": {
            "asset_id": manifest.get("asset_id"),
            "asset_uid": manifest.get("asset_uid"),
            "title": manifest.get("title"),
            "version": manifest.get("version"),
            "judgment_version": manifest.get("judgment_version"),
        },
        "access": access if access in ALLOWED_ACCESS_MODES else None,
        "access_alias": None,
        "entitlement_profile": ent_profile,
        "state": "ready",
        "required_action": "none",
        "can_load_now": True,
        "projection_policy": "local",
        "input_fingerprint": {
            "has_password_input": bool(has_password or password),
            "entitlement_input": entitlement.get("status") if isinstance(entitlement, dict) else None,
            "source_fingerprint": _compute_source_fingerprint(layout),
        },
        "checks": {
            "format_valid": validation["format_valid"],
            "schema_valid": validation["schema_valid"],
            "payload_valid": validation["payload_valid"],
            "checksums_valid": validation["checksums_valid"],
            "load_contract_valid": validation["load_contract_valid"],
            "overall_valid": validation["overall_valid"],
        },
        "issues": [],
        "source": {"kind": layout.kind, "path": None},
    }

    if not validation["overall_valid"]:
        plan["state"] = "invalid"
        plan["required_action"] = "block"
        plan["can_load_now"] = False
        plan["projection_policy"] = "none"
        for problem in validation["problems"]:
            plan["issues"].append(
                {"code": "KDNA_VALIDATION_FAILED", "severity": "blocking", "message": problem}
            )
        return plan

    if access not in ALLOWED_ACCESS_MODES:
        plan["state"] = "invalid"
        plan["required_action"] = "block"
        plan["can_load_now"] = False
        plan["projection_policy"] = "none"
        plan["issues"].append(
            {"code": "KDNA_ACCESS_MODE_UNKNOWN", "severity": "blocking", "message": f'Unknown access "{access}".'}
        )
        return plan

    if access == "remote":
        plan["state"] = "needs_runtime"
        plan["required_action"] = "connect_runtime"
        plan["can_load_now"] = False
        plan["projection_policy"] = "remote"
        return plan

    if access == "licensed" and ent_profile != "password":
        plan["state"] = "needs_account"
        plan["required_action"] = "authenticate"
        plan["can_load_now"] = False
        plan["projection_policy"] = "none"
        plan["issues"].append(
            {
                "code": "KDNA_AUTH_ACCOUNT_REQUIRED",
                "severity": "blocking",
                "message": "Licensed asset requires an active entitlement.",
            }
        )
        return plan

    if encrypted:
        plan["state"] = "needs_password"
        plan["required_action"] = "provide_password"
        plan["can_load_now"] = False
        plan["projection_policy"] = "none"
        code = "KDNA_AUTH_PASSWORD_UNVERIFIED" if (has_password or password) else "KDNA_AUTH_PASSWORD_REQUIRED"
        plan["issues"].append(
            {
                "code": code,
                "severity": "blocking",
                "message": "Legacy encrypted 0.1.0 containers are retired; re-author or migrate to Container 0.6.0.",
            }
        )
        return plan

    return plan


def plan_load_file(path: str, **options: Any) -> Dict[str, Any]:
    return plan_load(Path(path).read_bytes(), **options)


def _normalize_text_list(items: Any) -> List[str]:
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, str) and item]


def _normalize_compact_axiom(axiom: Any) -> Optional[Dict[str, Any]]:
    if isinstance(axiom, str):
        return {
            "type": "axiom_applicability",
            "statement": axiom,
            "one_sentence": axiom,
            "applies_when": [],
            "does_not_apply_when": [],
            "failure_risk": None,
        }
    if not isinstance(axiom, dict):
        return None
    statement = (
        axiom.get("statement")
        or axiom.get("one_sentence")
        or axiom.get("full_statement")
        or axiom.get("id")
    )
    if not statement:
        return None
    one_sentence = axiom.get("one_sentence")
    if not one_sentence or str(one_sentence).startswith("<TBD"):
        one_sentence = (
            axiom.get("full_statement")
            if isinstance(axiom.get("full_statement"), str) and axiom["full_statement"]
            else statement
        )
    return {
        "type": "axiom_applicability",
        "id": axiom.get("id"),
        "statement": statement,
        "one_sentence": one_sentence,
        "applies_when": _normalize_text_list(axiom.get("applies_when")),
        "does_not_apply_when": _normalize_text_list(axiom.get("does_not_apply_when")),
        "failure_risk": axiom.get("failure_risk"),
    }


def _normalize_list(items: Any) -> List[Any]:
    out: List[Any] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                out.append({"type": "text", "text": item})
            elif isinstance(item, dict):
                out.append(copy.deepcopy(item))
    return out


def _project_content(payload: Dict[str, Any], profile: str, manifest: Dict[str, Any]) -> Dict[str, Any]:
    core = payload.get("core") or {}
    if profile == "index":
        return {
            "asset_id": manifest.get("asset_id"),
            "asset_uid": manifest.get("asset_uid"),
            "title": manifest.get("title"),
            "version": manifest.get("version"),
            "judgment_version": manifest.get("judgment_version"),
            "asset_type": manifest.get("asset_type"),
            "summary": manifest.get("summary"),
            "language": manifest.get("language"),
            "keywords": manifest.get("keywords") or [],
            "profiles_available": list((manifest.get("load_contract") or {}).get("profiles") or {}),
        }
    if profile == "compact":
        allowed_rel = {"from", "to", "via", "applies_when", "does_not_apply_when"}
        return {
            "highest_question": core.get("highest_question"),
            "worldview": list(core.get("worldview") or []),
            "value_order": list(core.get("value_order") or []),
            "judgment_role": (
                copy.deepcopy(core["judgment_role"])
                if isinstance(core.get("judgment_role"), dict)
                else None
            ),
            "axioms": [
                a for a in (_normalize_compact_axiom(x) for x in (core.get("axioms") or [])) if a is not None
            ],
            "boundaries": _normalize_list(core.get("boundaries")),
            "self_checks": [
                copy.deepcopy(x) for x in (payload.get("reasoning") or {}).get("self_check") or []
            ],
            "failure_modes": _normalize_list((payload.get("reasoning") or {}).get("failure_modes")),
            "patterns": _normalize_list(payload.get("patterns")),
            "core_structure": [
                {k: copy.deepcopy(rel[k]) for k in allowed_rel if k in rel}
                for rel in (core.get("core_structure") or [])
                if isinstance(rel, dict)
            ],
        }
    if profile == "scenario":
        return {"scenarios": payload.get("scenarios") or []}
    if profile == "full":
        return {"manifest": copy.deepcopy(manifest), "payload": copy.deepcopy(payload)}
    raise ValueError(f"unknown load profile: {profile}")


def _decrypt_legacy_password_entry(
    envelope: Dict[str, Any],
    *,
    entry_name: str,
    manifest: Dict[str, Any],
    password: Optional[str] = None,
) -> bytes:
    """Decrypt a legacy 0.1.0 password-protected entry (Argon2id or scrypt + AES-256-KW + AES-256-GCM)."""
    import base64
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.keywrap import aes_key_unwrap

    if not isinstance(envelope, dict):
        raise ValueError("encrypted entry must be a CBOR envelope object")
    profile = envelope.get("profile")
    if profile not in ("kdna.encryption.password", "kdna.encryption.password.scrypt"):
        raise ValueError(f"unsupported encrypted entry profile: {profile or 'unknown'}")
    if envelope.get("profile_version") != "0.1.0":
        raise ValueError(f"unsupported encrypted entry profile_version: {envelope.get('profile_version')}")
    if envelope.get("alg") != "AES-256-GCM" or envelope.get("key_wrapping") != "AES-256-KW":
        raise ValueError("unsupported encrypted entry alg or key_wrapping")
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")

    if profile == "kdna.encryption.password":
        if envelope.get("kdf") != "Argon2id":
            raise ValueError(f"unsupported encrypted entry kdf: {envelope.get('kdf')}")
        params = envelope.get("password_kdf") or {}
        salt_b64 = params.get("salt")
        if not isinstance(salt_b64, str) or not salt_b64:
            raise ValueError("salt is required for Argon2id")
        from argon2.low_level import Type as Argon2Type, hash_secret_raw

        kek = hash_secret_raw(
            password.encode("utf-8"),
            base64.b64decode(salt_b64),
            time_cost=int(params.get("iterations", 3)),
            memory_cost=int(params.get("memory_kib", 65536)),
            parallelism=int(params.get("parallelism", 4)),
            hash_len=32,
            type=Argon2Type.ID,
        )
    else:
        if envelope.get("kdf") != "scrypt-sha256":
            raise ValueError(f"unsupported encrypted entry kdf: {envelope.get('kdf')}")
        params = envelope.get("scrypt_params") or {}
        salt_b64 = params.get("salt")
        if not isinstance(salt_b64, str) or not salt_b64:
            raise ValueError("salt is required for scrypt")
        kek = hashlib.scrypt(
            password.encode("utf-8"),
            salt=base64.b64decode(salt_b64),
            n=int(params.get("N", 32768)),
            r=int(params.get("r", 8)),
            p=int(params.get("p", 1)),
            dklen=32,
            maxmem=128 * 1024 * 1024,
        )

    wrapped = None
    for slot in envelope.get("key_slots") or []:
        if isinstance(slot, dict) and slot.get("slot") == "password":
            wrapped = base64.b64decode(slot["wrapped_key"])
            break
    if wrapped is None:
        raise ValueError("password slot missing from envelope")
    try:
        cek = aes_key_unwrap(kek, wrapped)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("the password is incorrect (key unwrap failed)") from exc

    iv = base64.b64decode(envelope["iv"])
    tag = base64.b64decode(envelope["tag"])
    ciphertext = base64.b64decode(envelope["ciphertext"])
    aad = "\n".join(
        [
            profile,
            "0.1.0",
            str(manifest.get("asset_id") or ""),
            str(manifest.get("version") or ""),
            entry_name,
        ]
    ).encode("utf-8")
    try:
        return AESGCM(cek).decrypt(iv, ciphertext + tag, aad)
    except InvalidTag as exc:
        raise ValueError("the password is incorrect or the encrypted entry was tampered with") from exc


def load(
    data: bytes,
    profile: str = "compact",
    *,
    has_password: bool = False,
    password: Optional[str] = None,
    entitlement: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    plan = plan_load(data, has_password=has_password, password=password, entitlement=entitlement)
    load_may_verify_password = (
        bool(password)
        and plan["state"] == "needs_password"
        and any(
            issue.get("code") == "KDNA_AUTH_PASSWORD_UNVERIFIED"
            for issue in (plan.get("issues") or [])
        )
    )
    if plan["can_load_now"] is not True and not load_may_verify_password:
        raise ValueError(
            f"LoadPlan denied loading: state={plan['state']} required_action={plan['required_action']}"
        )
    layout = read_layout(data)
    manifest = layout.manifest
    payload = layout.payload
    if not isinstance(payload, dict):
        raise ValueError("payload is not a CBOR object")
    payload_meta = manifest.get("payload") or {}
    if payload_meta.get("encrypted"):
        if not password:
            raise ValueError("this asset is password-protected; a password is required to load it")
        plaintext = _decrypt_legacy_password_entry(
            payload,
            entry_name=str(payload_meta.get("path") or "payload.kdnab"),
            manifest=manifest,
            password=password,
        )
        decrypted = cbor2.loads(plaintext)
        if not isinstance(decrypted, dict):
            raise ValueError("decrypted payload is not a CBOR object")
        payload = decrypted

    entry_set_digest = compute_runtime_entry_set_digest(
        layout.entries["kdna.json"].data,
        layout.entries["payload.kdnab"].data,
    )
    return {
        "type": "kdna.runtime-capsule",
        "contract_version": RUNTIME_CAPSULE_CONTRACT_VERSION,
        "asset": {
            "asset_id": manifest.get("asset_id"),
            "asset_uid": manifest.get("asset_uid"),
            "version": manifest.get("version"),
            "judgment_version": manifest.get("judgment_version"),
        },
        "digests": {
            "profile": DIGEST_PROFILE,
            "profile_version": DIGEST_PROFILE_VERSION,
            "asset": {"value": _sha256(data), "basis": BASIS["asset"]},
            "runtime_entry_set": {"value": entry_set_digest, "basis": BASIS["runtime_entry_set"]},
        },
        "signature": {"state": "absent"},
        "access": manifest.get("access") or "public",
        "profile": profile,
        "context": _project_content(payload, profile, manifest),
        "trace": {
            "payload_encoding": (manifest.get("payload") or {}).get("encoding") or "cbor",
            "loaded_by": "kdna-legacy-container",
            "loaded_at": None,
            "input_kind": "packaged_bytes",
            "runtime_eligible": True,
            "schema_valid": True,
            "signature_state": "absent",
            "profile": profile,
        },
    }


def load_file(path: str, profile: str = "compact", **options: Any) -> Dict[str, Any]:
    return load(Path(path).read_bytes(), profile, **options)
