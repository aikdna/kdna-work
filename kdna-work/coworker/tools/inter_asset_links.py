"""Layer-1 Cross-Asset Relations for KDNA Work.

Provides a local, non-intrusive cross-asset link graph stored atomically
(``0o600``) at ``<state_dir>/library/asset-graph.json`` — deliberately outside
``~/kdna-library`` so the pure ``.kdna`` + ``library.json`` layout remains
Drive-syncable without extra files.

Core contracts:

* **Cryptographic target coordinate** — every link binds
  ``{ asset_uid, asset_id, asset_version, expected_digest_c, judgment_id? | topic_id? }``
  using the canonical content digest ``digest_c`` cached in ``library.json``.
* **Closed-set relation verbs** — strictly ``grounds``, ``grounded_in``,
  ``specializes``, ``overrides_in_scope`` (requires ``override_scope`` +
  ``rationale``; never silently overrides hard boundaries), ``cites``,
  ``conflicts_with`` (mandatory explicit conflict surfacing), ``complements``,
  and ``forked_from`` (provenance-only; never triggers loading or sync).
* **7-state lazy resolution machine** — ``resolved_exact``,
  ``resolved_version_drift``, ``available_not_authorized``,
  ``locked_requires_unlock``, ``unavailable_offline``,
  ``target_missing_or_withdrawn``, ``digest_mismatch_rejected``.
* **Non-critical extension serialization** — serializes via
  ``kdna.ext.inter-asset-links/0.1`` (``critical: false``), stripping private
  Soul KDNA links by default (``strip_private_soul_links=True``) whenever a
  domain ``.kdna`` is exported or shared.
* **Compartmentalized prompt formatting** — emits isolated
  ``[FOUNDATION: Soul]``, ``[DOMAIN]``, and ``[DECLARED LINKS]`` compartments
  with zero cross-asset IR merging and mandatory disclosure of
  ``conflicts_with`` and ``resolved_version_drift``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import stat
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

EXTENSION_ID = "kdna.ext.inter-asset-links/0.1"
EXTENSION_CRITICAL = False
GRAPH_SCHEMA_VERSION = 1
GRAPH_FILENAME = "asset-graph.json"

# -- Closed-set relation verbs ------------------------------------------------

VERB_GROUNDS = "grounds"
VERB_GROUNDED_IN = "grounded_in"
VERB_SPECIALIZES = "specializes"
VERB_OVERRIDES_IN_SCOPE = "overrides_in_scope"
VERB_CITES = "cites"
VERB_CONFLICTS_WITH = "conflicts_with"
VERB_COMPLEMENTS = "complements"
VERB_FORKED_FROM = "forked_from"

RELATION_VERBS = frozenset(
    {
        VERB_GROUNDS,
        VERB_GROUNDED_IN,
        VERB_SPECIALIZES,
        VERB_OVERRIDES_IN_SCOPE,
        VERB_CITES,
        VERB_CONFLICTS_WITH,
        VERB_COMPLEMENTS,
        VERB_FORKED_FROM,
    }
)

#: Provenance-only verbs that must NEVER trigger automatic loading, unlock, or sync.
PROVENANCE_ONLY_VERBS = frozenset({VERB_FORKED_FROM})

# -- 7-state lazy resolution machine ------------------------------------------

STATE_RESOLVED_EXACT = "resolved_exact"
STATE_RESOLVED_VERSION_DRIFT = "resolved_version_drift"
STATE_AVAILABLE_NOT_AUTHORIZED = "available_not_authorized"
STATE_LOCKED_REQUIRES_UNLOCK = "locked_requires_unlock"
STATE_UNAVAILABLE_OFFLINE = "unavailable_offline"
STATE_TARGET_MISSING_OR_WITHDRAWN = "target_missing_or_withdrawn"
STATE_DIGEST_MISMATCH_REJECTED = "digest_mismatch_rejected"

RESOLUTION_STATES = frozenset(
    {
        STATE_RESOLVED_EXACT,
        STATE_RESOLVED_VERSION_DRIFT,
        STATE_AVAILABLE_NOT_AUTHORIZED,
        STATE_LOCKED_REQUIRES_UNLOCK,
        STATE_UNAVAILABLE_OFFLINE,
        STATE_TARGET_MISSING_OR_WITHDRAWN,
        STATE_DIGEST_MISMATCH_REJECTED,
    }
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_DIGEST_C_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_PRIVATE_SOUL_ID_MARKERS = (":soul:", "asset:soul", "kdna:soul", "soul_kdna", "personal-soul")

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


class InterAssetLinkError(ValueError):
    """Raised when a cross-asset link, coordinate, or extension payload is invalid."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_required(value: Any, *, field_name: str, max_len: int = 256) -> str:
    if not isinstance(value, str):
        raise InterAssetLinkError(f"invalid_{field_name}", f"{field_name} must be a non-empty string")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise InterAssetLinkError(
            f"invalid_{field_name}",
            f"{field_name} must be a clean non-empty string (<= {max_len} chars)",
        )
    return cleaned


def _clean_optional(value: Any, *, field_name: str, max_len: int = 256) -> Optional[str]:
    if value is None or value == "":
        return None
    return _clean_required(value, field_name=field_name, max_len=max_len)


def _validate_digest_c(value: Any, *, field_name: str = "expected_digest_c") -> str:
    if not isinstance(value, str):
        raise InterAssetLinkError(
            f"invalid_{field_name}",
            f"{field_name} must be a sha256:<64-hex> canonical content digest",
        )
    normalized = value.strip().lower()
    if not _DIGEST_C_RE.fullmatch(normalized):
        raise InterAssetLinkError(
            f"invalid_{field_name}",
            f"{field_name} must match sha256:<64 lowercase hex> (got {value!r})",
        )
    return normalized


def _validate_version(value: Any, *, field_name: str = "asset_version") -> str:
    cleaned = _clean_required(value, field_name=field_name, max_len=64)
    if not _VERSION_RE.fullmatch(cleaned) or cleaned in (".", ".."):
        raise InterAssetLinkError(
            f"invalid_{field_name}",
            f"{field_name} is not a valid version coordinate: {value!r}",
        )
    return cleaned


def default_graph_path(state_dir: Optional[str | Path] = None) -> Path:
    """Resolve ``<state_dir>/library/asset-graph.json`` (outside ``~/kdna-library``)."""
    if state_dir is not None and str(state_dir):
        base = Path(state_dir).expanduser()
    else:
        env_state = os.environ.get("COWORKER_STATE_DIR", "").strip()
        base = Path(env_state).expanduser() if env_state else Path.home() / ".kdnawork"
    return base / "library" / GRAPH_FILENAME


def _write_atomic_0600(path: Path, text: str) -> None:
    """Write ``text`` atomically with strict ``0o600`` permissions and symlink refusal."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    if path.is_symlink():
        raise InterAssetLinkError(
            "graph_path_symlink_refused",
            "asset-graph.json path must not be a symlink",
        )
    data = text.encode("utf-8")
    tmp = parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY
    fd = os.open(str(tmp), flags, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        if os.name == "posix" and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.fsync(fd)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.close(fd)
    try:
        os.replace(tmp, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class AssetCoordinate:
    """Cryptographic target (or source) coordinate for a Layer-1 cross-asset link."""

    asset_uid: str
    asset_id: str
    asset_version: str
    expected_digest_c: str
    judgment_id: Optional[str] = None
    topic_id: Optional[str] = None

    def __post_init__(self) -> None:
        uid = _clean_required(self.asset_uid, field_name="asset_uid", max_len=256)
        aid = _clean_required(self.asset_id, field_name="asset_id", max_len=256)
        ver = _validate_version(self.asset_version, field_name="asset_version")
        digest_c = _validate_digest_c(self.expected_digest_c, field_name="expected_digest_c")
        jid = _clean_optional(self.judgment_id, field_name="judgment_id", max_len=256)
        tid = _clean_optional(self.topic_id, field_name="topic_id", max_len=256)
        if jid is not None and tid is not None:
            raise InterAssetLinkError(
                "ambiguous_target_anchor",
                "a coordinate may specify judgment_id OR topic_id, never both",
            )
        object.__setattr__(self, "asset_uid", uid)
        object.__setattr__(self, "asset_id", aid)
        object.__setattr__(self, "asset_version", ver)
        object.__setattr__(self, "expected_digest_c", digest_c)
        object.__setattr__(self, "judgment_id", jid)
        object.__setattr__(self, "topic_id", tid)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "asset_uid": self.asset_uid,
            "asset_id": self.asset_id,
            "asset_version": self.asset_version,
            "expected_digest_c": self.expected_digest_c,
        }
        if self.judgment_id is not None:
            out["judgment_id"] = self.judgment_id
        if self.topic_id is not None:
            out["topic_id"] = self.topic_id
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "AssetCoordinate":
        if not isinstance(raw, Mapping):
            raise InterAssetLinkError("invalid_coordinate", "coordinate must be a mapping")
        return cls(
            asset_uid=raw.get("asset_uid", ""),
            asset_id=raw.get("asset_id", ""),
            asset_version=raw.get("asset_version") or raw.get("version") or "",
            expected_digest_c=raw.get("expected_digest_c") or raw.get("digest_c") or "",
            judgment_id=raw.get("judgment_id"),
            topic_id=raw.get("topic_id"),
        )

    def short_label(self) -> str:
        base = f"{self.asset_id}@{self.asset_version}"
        if self.judgment_id:
            return f"{base}#{self.judgment_id}"
        if self.topic_id:
            return f"{base}#topic:{self.topic_id}"
        return base


@dataclass(frozen=True)
class InterAssetLink:
    """One validated Layer-1 directed relation between two KDNA assets."""

    source: AssetCoordinate
    verb: str
    target: AssetCoordinate
    link_id: str = ""
    override_scope: Optional[str] = None
    rationale: Optional[str] = None
    target_is_private_soul: bool = False
    created_at: str = ""
    remote_hint: Optional[str] = None
    respects_hard_boundaries: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.source, AssetCoordinate):
            raise InterAssetLinkError("invalid_source", "source must be an AssetCoordinate")
        if not isinstance(self.target, AssetCoordinate):
            raise InterAssetLinkError("invalid_target", "target must be an AssetCoordinate")
        verb = str(self.verb or "").strip()
        if verb not in RELATION_VERBS:
            raise InterAssetLinkError(
                "invalid_relation_verb",
                f"verb must be one of {sorted(RELATION_VERBS)} (got {verb!r})",
            )
        if self.source == self.target:
            raise InterAssetLinkError(
                "self_link_forbidden",
                "a link cannot target the exact same source coordinate",
            )
        if not isinstance(self.respects_hard_boundaries, bool) or not self.respects_hard_boundaries:
            raise InterAssetLinkError(
                "hard_boundary_override_forbidden",
                "inter-asset links can never silently override hard boundaries",
            )

        scope = _clean_optional(self.override_scope, field_name="override_scope", max_len=512)
        rationale = _clean_optional(self.rationale, field_name="rationale", max_len=1024)
        if verb == VERB_OVERRIDES_IN_SCOPE:
            if not scope or not rationale:
                raise InterAssetLinkError(
                    "override_scope_and_rationale_required",
                    "overrides_in_scope requires both non-empty override_scope and rationale",
                )
        elif scope is not None:
            raise InterAssetLinkError(
                "unexpected_override_scope",
                f"override_scope is only valid for {VERB_OVERRIDES_IN_SCOPE!r}",
            )

        if not isinstance(self.target_is_private_soul, bool):
            raise InterAssetLinkError(
                "invalid_target_is_private_soul",
                "target_is_private_soul must be a boolean",
            )

        lid = (
            _clean_required(self.link_id, field_name="link_id", max_len=128)
            if self.link_id
            else f"lnk_{uuid.uuid4().hex[:16]}"
        )
        created = (
            _clean_required(self.created_at, field_name="created_at", max_len=64)
            if self.created_at
            else _now_iso()
        )
        hint = _clean_optional(self.remote_hint, field_name="remote_hint", max_len=512)

        object.__setattr__(self, "verb", verb)
        object.__setattr__(self, "override_scope", scope)
        object.__setattr__(self, "rationale", rationale)
        object.__setattr__(self, "link_id", lid)
        object.__setattr__(self, "created_at", created)
        object.__setattr__(self, "remote_hint", hint)
        object.__setattr__(self, "respects_hard_boundaries", True)

    @property
    def is_provenance_only(self) -> bool:
        return self.verb in PROVENANCE_ONLY_VERBS

    @property
    def requires_conflict_surfacing(self) -> bool:
        return self.verb == VERB_CONFLICTS_WITH

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "link_id": self.link_id,
            "source": self.source.to_dict(),
            "verb": self.verb,
            "target": self.target.to_dict(),
            "respects_hard_boundaries": True,
            "target_is_private_soul": self.target_is_private_soul,
            "created_at": self.created_at,
        }
        if self.override_scope is not None:
            out["override_scope"] = self.override_scope
        if self.rationale is not None:
            out["rationale"] = self.rationale
        if self.remote_hint is not None:
            out["remote_hint"] = self.remote_hint
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "InterAssetLink":
        if not isinstance(raw, Mapping):
            raise InterAssetLinkError("invalid_link", "link entry must be a mapping")
        if raw.get("overrides_hard_boundaries") is True or raw.get("respects_hard_boundaries") is False:
            raise InterAssetLinkError(
                "hard_boundary_override_forbidden",
                "inter-asset links can never override hard boundaries",
            )
        return cls(
            link_id=str(raw.get("link_id") or ""),
            source=AssetCoordinate.from_dict(raw.get("source") or {}),
            verb=str(raw.get("verb") or ""),
            target=AssetCoordinate.from_dict(raw.get("target") or {}),
            override_scope=raw.get("override_scope"),
            rationale=raw.get("rationale"),
            target_is_private_soul=bool(raw.get("target_is_private_soul", False)),
            created_at=str(raw.get("created_at") or ""),
            remote_hint=raw.get("remote_hint"),
            respects_hard_boundaries=True,
        )


def is_private_soul_link(
    link: InterAssetLink,
    *,
    soul_asset_ids: Optional[Iterable[str]] = None,
    soul_asset_uids: Optional[Iterable[str]] = None,
    library: Optional[Any] = None,
) -> bool:
    """Identify whether ``link`` points to a private Soul KDNA asset."""
    if link.target_is_private_soul:
        return True
    target_aid = link.target.asset_id
    target_uid = link.target.asset_uid
    if soul_asset_ids and target_aid in set(soul_asset_ids):
        return True
    if soul_asset_uids and target_uid in set(soul_asset_uids):
        return True
    low_aid = target_aid.lower()
    if any(marker in low_aid for marker in _PRIVATE_SOUL_ID_MARKERS):
        return True
    if library is not None and hasattr(library, "assets"):
        try:
            entries = library.assets(include_disabled=True, include_hidden=True)
        except TypeError:
            entries = library.assets(include_disabled=True)
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            if not (entry.get("soul") or entry.get("lifecycle") == "soul"):
                continue
            if (
                entry.get("asset_id") == target_aid
                or (entry.get("asset_uid") and entry.get("asset_uid") == target_uid)
            ):
                return True
    return False


# -- 7-state lazy resolution machine ------------------------------------------


@dataclass(frozen=True)
class LinkResolution:
    """Outcome of lazily resolving one :class:`InterAssetLink`."""

    link: InterAssetLink
    state: str
    reason: str
    observed_version: Optional[str] = None
    observed_digest_c: Optional[str] = None
    observed_entry: Optional[dict[str, Any]] = None
    load_allowed: bool = False
    sync_allowed: bool = False
    provenance_only: bool = False
    requires_conflict_disclosure: bool = False
    requires_drift_disclosure: bool = False

    def __post_init__(self) -> None:
        if self.state not in RESOLUTION_STATES:
            raise InterAssetLinkError(
                "invalid_resolution_state",
                f"state must be one of {sorted(RESOLUTION_STATES)} (got {self.state!r})",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "link_id": self.link.link_id,
            "source": self.link.source.to_dict(),
            "verb": self.link.verb,
            "target": self.link.target.to_dict(),
            "state": self.state,
            "reason": self.reason,
            "observed_version": self.observed_version,
            "observed_digest_c": self.observed_digest_c,
            "load_allowed": self.load_allowed,
            "sync_allowed": self.sync_allowed,
            "provenance_only": self.provenance_only,
            "requires_conflict_disclosure": self.requires_conflict_disclosure,
            "requires_drift_disclosure": self.requires_drift_disclosure,
        }


def _matches_target_set(
    target_set: Optional[Iterable[Any]],
    *,
    asset_id: str,
    asset_version: str,
    asset_uid: Optional[str] = None,
) -> bool:
    if target_set is None:
        return False
    for item in target_set:
        if isinstance(item, tuple) and len(item) == 2:
            if item[0] == asset_id and item[1] == asset_version:
                return True
        elif isinstance(item, str):
            if item in (asset_id, f"{asset_id}@{asset_version}"):
                return True
            if asset_uid and item == asset_uid:
                return True
    return False


def _entry_digest_c(
    entry: Mapping[str, Any],
    digest_c_provider: Optional[Callable[[Mapping[str, Any]], Optional[str]]] = None,
) -> Optional[str]:
    cached = entry.get("digest_c")
    if isinstance(cached, str) and _DIGEST_C_RE.fullmatch(cached.strip().lower()):
        return cached.strip().lower()
    protection = entry.get("protection")
    if isinstance(protection, Mapping):
        inspect_doc = protection.get("inspect")
        if isinstance(inspect_doc, Mapping):
            c_val = inspect_doc.get("C")
            if isinstance(c_val, Mapping):
                obs = c_val.get("observed") or c_val.get("digest")
                if isinstance(obs, str) and _DIGEST_C_RE.fullmatch(obs.strip().lower()):
                    return obs.strip().lower()
            elif isinstance(c_val, str) and _DIGEST_C_RE.fullmatch(c_val.strip().lower()):
                return c_val.strip().lower()
    if digest_c_provider is not None:
        supplied = digest_c_provider(entry)
        if isinstance(supplied, str) and _DIGEST_C_RE.fullmatch(supplied.strip().lower()):
            return supplied.strip().lower()
    return None


def resolve_link(
    link: InterAssetLink,
    library: Any,
    *,
    authorized_assets: Optional[Iterable[Any]] = None,
    unlocked_assets: Optional[Iterable[Any]] = None,
    withdrawn_targets: Optional[Iterable[Any]] = None,
    remote_available_targets: Optional[Iterable[Any]] = None,
    offline: bool = False,
    digest_c_provider: Optional[Callable[[Mapping[str, Any]], Optional[str]]] = None,
    on_load_trigger: Optional[Callable[[InterAssetLink, Mapping[str, Any]], Any]] = None,
    on_sync_trigger: Optional[Callable[[InterAssetLink], Any]] = None,
) -> LinkResolution:
    """Lazily resolve ``link`` into one of the 7 resolution states.

    Invariants:
    * ``forked_from`` is strictly provenance-only: it NEVER calls
      ``on_load_trigger`` or ``on_sync_trigger`` and always returns
      ``load_allowed=False``, ``sync_allowed=False``, ``provenance_only=True``.
    * Cryptographic ``expected_digest_c`` mismatch on an exact coordinate
      always fails closed with ``digest_mismatch_rejected``.
    * Protected assets not present in ``unlocked_assets`` return
      ``locked_requires_unlock`` without attempting decryption.
    """
    target = link.target
    provenance_only = link.is_provenance_only
    needs_conflict = link.requires_conflict_surfacing

    def _result(
        state: str,
        reason: str,
        *,
        observed_version: Optional[str] = None,
        observed_digest_c: Optional[str] = None,
        observed_entry: Optional[Mapping[str, Any]] = None,
        can_load: bool = False,
        can_sync: bool = False,
    ) -> LinkResolution:
        eff_load = False if provenance_only else can_load
        eff_sync = False if provenance_only else can_sync
        if eff_load and on_load_trigger is not None and observed_entry is not None:
            on_load_trigger(link, observed_entry)
        if eff_sync and on_sync_trigger is not None:
            on_sync_trigger(link)
        return LinkResolution(
            link=link,
            state=state,
            reason=reason,
            observed_version=observed_version,
            observed_digest_c=observed_digest_c,
            observed_entry=copy.deepcopy(dict(observed_entry)) if observed_entry else None,
            load_allowed=eff_load,
            sync_allowed=eff_sync,
            provenance_only=provenance_only,
            requires_conflict_disclosure=needs_conflict,
            requires_drift_disclosure=(state == STATE_RESOLVED_VERSION_DRIFT),
        )

    # 1. Explicitly withdrawn targets always resolve to target_missing_or_withdrawn.
    if _matches_target_set(
        withdrawn_targets,
        asset_id=target.asset_id,
        asset_version=target.asset_version,
        asset_uid=target.asset_uid,
    ):
        return _result(
            STATE_TARGET_MISSING_OR_WITHDRAWN,
            f"target {target.short_label()} has been withdrawn",
        )

    # 2. Collect local library candidates (including hidden/protected discovery metadata).
    entries: list[dict[str, Any]] = []
    if library is not None:
        if hasattr(library, "resolve_by_coordinate"):
            entries = list(
                library.resolve_by_coordinate(
                    asset_id=target.asset_id,
                    asset_uid=target.asset_uid,
                    include_hidden=True,
                )
            )
        elif hasattr(library, "assets"):
            try:
                all_rows = library.assets(include_disabled=True, include_hidden=True)
            except TypeError:
                all_rows = library.assets(include_disabled=True)
            for row in all_rows:
                if not isinstance(row, Mapping):
                    continue
                if row.get("asset_id") == target.asset_id or (
                    row.get("asset_uid") and row.get("asset_uid") == target.asset_uid
                ):
                    entries.append(dict(row))

    exact_entry: Optional[dict[str, Any]] = None
    drift_candidates: list[dict[str, Any]] = []
    for row in entries:
        if row.get("asset_id") == target.asset_id and row.get("version") == target.asset_version:
            exact_entry = row
        elif row.get("asset_id") == target.asset_id or (
            row.get("asset_uid") and row.get("asset_uid") == target.asset_uid
        ):
            drift_candidates.append(row)

    # 3. Exact version present locally.
    if exact_entry is not None:
        entry_uid = exact_entry.get("asset_uid")
        if entry_uid and str(entry_uid) != target.asset_uid:
            return _result(
                STATE_DIGEST_MISMATCH_REJECTED,
                f"asset_uid mismatch for {target.asset_id}@{target.asset_version}: "
                f"expected {target.asset_uid}, observed {entry_uid}",
                observed_version=str(exact_entry.get("version") or ""),
                observed_digest_c=_entry_digest_c(exact_entry, digest_c_provider),
                observed_entry=exact_entry,
            )

        observed_dc = _entry_digest_c(exact_entry, digest_c_provider)
        if observed_dc is None or observed_dc != target.expected_digest_c:
            return _result(
                STATE_DIGEST_MISMATCH_REJECTED,
                f"digest_c mismatch for {target.asset_id}@{target.asset_version}: "
                f"expected {target.expected_digest_c}, observed {observed_dc or '<missing>'}",
                observed_version=str(exact_entry.get("version") or ""),
                observed_digest_c=observed_dc,
                observed_entry=exact_entry,
            )

        is_locked = bool(exact_entry.get("protected") or exact_entry.get("requires_decryption"))
        if is_locked and not _matches_target_set(
            unlocked_assets,
            asset_id=target.asset_id,
            asset_version=target.asset_version,
            asset_uid=target.asset_uid,
        ):
            return _result(
                STATE_LOCKED_REQUIRES_UNLOCK,
                f"protected target {target.short_label()} requires explicit unlock before use",
                observed_version=str(exact_entry.get("version") or ""),
                observed_digest_c=observed_dc,
                observed_entry=exact_entry,
            )

        disabled_or_cleaned = exact_entry.get("state") in ("disabled", "cleaned")
        not_in_allowlist = authorized_assets is not None and not _matches_target_set(
            authorized_assets,
            asset_id=target.asset_id,
            asset_version=target.asset_version,
            asset_uid=target.asset_uid,
        )
        if disabled_or_cleaned or not_in_allowlist:
            return _result(
                STATE_AVAILABLE_NOT_AUTHORIZED,
                f"target {target.short_label()} is installed locally but not authorized for this task",
                observed_version=str(exact_entry.get("version") or ""),
                observed_digest_c=observed_dc,
                observed_entry=exact_entry,
            )

        return _result(
            STATE_RESOLVED_EXACT,
            f"exact coordinate and digest_c verified for {target.short_label()}",
            observed_version=str(exact_entry.get("version") or ""),
            observed_digest_c=observed_dc,
            observed_entry=exact_entry,
            can_load=True,
        )

    # 4. Different version of the same asset installed locally -> drift / lock / auth checks.
    if drift_candidates:
        # Prefer matching asset_uid, enabled state, and lowest priority number.
        drift_candidates.sort(
            key=lambda row: (
                0 if row.get("asset_uid") == target.asset_uid else 1,
                0 if row.get("state") == "enabled" else 1,
                int(row.get("priority") or 0),
                str(row.get("version") or ""),
            )
        )
        candidate = drift_candidates[0]
        obs_ver = str(candidate.get("version") or "")
        obs_dc = _entry_digest_c(candidate, digest_c_provider)
        cand_uid = str(candidate.get("asset_uid") or "")

        if cand_uid and cand_uid != target.asset_uid:
            return _result(
                STATE_DIGEST_MISMATCH_REJECTED,
                f"asset_uid mismatch for {target.asset_id}: expected {target.asset_uid}, observed {cand_uid}",
                observed_version=obs_ver,
                observed_digest_c=obs_dc,
                observed_entry=candidate,
            )

        is_locked = bool(candidate.get("protected") or candidate.get("requires_decryption"))
        if is_locked and not _matches_target_set(
            unlocked_assets,
            asset_id=str(candidate.get("asset_id") or ""),
            asset_version=obs_ver,
            asset_uid=cand_uid or target.asset_uid,
        ):
            return _result(
                STATE_LOCKED_REQUIRES_UNLOCK,
                f"installed version {target.asset_id}@{obs_ver} is protected and requires unlock",
                observed_version=obs_ver,
                observed_digest_c=obs_dc,
                observed_entry=candidate,
            )

        disabled_or_cleaned = candidate.get("state") in ("disabled", "cleaned")
        not_in_allowlist = authorized_assets is not None and not _matches_target_set(
            authorized_assets,
            asset_id=str(candidate.get("asset_id") or ""),
            asset_version=obs_ver,
            asset_uid=cand_uid or target.asset_uid,
        )
        if disabled_or_cleaned or not_in_allowlist:
            return _result(
                STATE_AVAILABLE_NOT_AUTHORIZED,
                f"installed version {target.asset_id}@{obs_ver} is not authorized for this task",
                observed_version=obs_ver,
                observed_digest_c=obs_dc,
                observed_entry=candidate,
            )

        return _result(
            STATE_RESOLVED_VERSION_DRIFT,
            f"version drift for {target.asset_id}: link pinned {target.asset_version}, "
            f"local library holds {obs_ver}",
            observed_version=obs_ver,
            observed_digest_c=obs_dc,
            observed_entry=candidate,
            can_load=True,
        )

    # 5. Not installed locally: check offline / remote availability / missing.
    known_remote = _matches_target_set(
        remote_available_targets,
        asset_id=target.asset_id,
        asset_version=target.asset_version,
        asset_uid=target.asset_uid,
    )
    if offline:
        return _result(
            STATE_UNAVAILABLE_OFFLINE,
            f"target {target.short_label()} is not installed locally and network resolution is offline",
            can_sync=False,
        )
    if known_remote or link.remote_hint:
        return _result(
            STATE_AVAILABLE_NOT_AUTHORIZED,
            f"target {target.short_label()} is available remotely but not locally installed/authorized",
            can_sync=not provenance_only,
        )
    return _result(
        STATE_TARGET_MISSING_OR_WITHDRAWN,
        f"target {target.short_label()} is not present in the local library or known catalogs",
    )


# -- Serialization via non-critical extension kdna.ext.inter-asset-links/0.1 --


def serialize_extension_payload(
    links: Sequence[InterAssetLink],
    *,
    strip_private_soul_links: bool = True,
    soul_asset_ids: Optional[Iterable[str]] = None,
    soul_asset_uids: Optional[Iterable[str]] = None,
    library: Optional[Any] = None,
) -> dict[str, Any]:
    """Serialize links into the non-critical ``kdna.ext.inter-asset-links/0.1`` extension block.

    By default (``strip_private_soul_links=True``), any link targeting a private
    Soul KDNA asset is stripped before exporting/sharing a domain ``.kdna``.
    """
    exported: list[dict[str, Any]] = []
    for link in links:
        if strip_private_soul_links and is_private_soul_link(
            link,
            soul_asset_ids=soul_asset_ids,
            soul_asset_uids=soul_asset_uids,
            library=library,
        ):
            continue
        exported.append(link.to_dict())
    return {
        "extension": EXTENSION_ID,
        "critical": EXTENSION_CRITICAL,
        "links": exported,
    }


def export_domain_links_extension(
    links: Sequence[InterAssetLink],
    *,
    strip_private_soul_links: bool = True,
    soul_asset_ids: Optional[Iterable[str]] = None,
    soul_asset_uids: Optional[Iterable[str]] = None,
    library: Optional[Any] = None,
) -> dict[str, Any]:
    """Export domain ``.kdna`` link extension with audit counts of stripped private Soul links."""
    kept: list[InterAssetLink] = []
    stripped_ids: list[str] = []
    for link in links:
        if strip_private_soul_links and is_private_soul_link(
            link,
            soul_asset_ids=soul_asset_ids,
            soul_asset_uids=soul_asset_uids,
            library=library,
        ):
            stripped_ids.append(link.link_id)
            continue
        kept.append(link)
    return {
        "extension_block": {
            "extension": EXTENSION_ID,
            "critical": EXTENSION_CRITICAL,
            "links": [lnk.to_dict() for lnk in kept],
        },
        "exported_count": len(kept),
        "stripped_private_soul_count": len(stripped_ids),
        "stripped_link_ids": stripped_ids,
        "strip_private_soul_links": strip_private_soul_links,
    }


def deserialize_extension_payload(ext_block: Mapping[str, Any]) -> list[InterAssetLink]:
    """Validate and deserialize a ``kdna.ext.inter-asset-links/0.1`` extension block."""
    if not isinstance(ext_block, Mapping):
        raise InterAssetLinkError("invalid_extension_block", "extension payload must be a mapping")
    if ext_block.get("extension") != EXTENSION_ID:
        raise InterAssetLinkError(
            "unsupported_extension_id",
            f"expected extension {EXTENSION_ID!r}, got {ext_block.get('extension')!r}",
        )
    if ext_block.get("critical") is not False:
        raise InterAssetLinkError(
            "extension_must_be_non_critical",
            f"{EXTENSION_ID} must declare critical: false",
        )
    raw_links = ext_block.get("links")
    if not isinstance(raw_links, list):
        raise InterAssetLinkError("invalid_extension_links", "extension links must be a list")
    return [InterAssetLink.from_dict(item) for item in raw_links]


# -- Compartmentalized Prompt Formatter (zero cross-asset IR merging) ---------


def _format_asset_compartment_entry(entry: Mapping[str, Any]) -> list[str]:
    asset_id = str(entry.get("asset_id") or "unknown")
    version = str(entry.get("version") or entry.get("asset_version") or "")
    title = str(entry.get("title") or "").strip()
    header = f"### {asset_id}" + (f"@{version}" if version else "")
    if title:
        header += f" — {title}"
    lines = [header]
    boundaries = [str(b).strip() for b in (entry.get("boundaries") or []) if str(b).strip()]
    if boundaries:
        lines.append("Hard Boundaries (inviolable):")
        for b in boundaries:
            lines.append(f"- {b}")
    judgments = entry.get("judgments") or []
    if judgments:
        lines.append("Judgments:")
        for item in judgments:
            if isinstance(item, Mapping):
                jid = str(item.get("judgment_id") or item.get("id") or "").strip()
                stmt = str(
                    item.get("statement")
                    or item.get("one_sentence")
                    or item.get("text")
                    or item.get("focus")
                    or ""
                ).strip()
                if stmt:
                    prefix = f"[{jid}] " if jid else ""
                    lines.append(f"- {prefix}{stmt}")
            elif isinstance(item, str) and item.strip():
                lines.append(f"- {item.strip()}")
    return lines


def format_compartmentalized_prompt(
    *,
    soul_section: Optional[Mapping[str, Any]] = None,
    domain_sections: Sequence[Mapping[str, Any]] = (),
    resolved_links: Sequence[LinkResolution] = (),
) -> str:
    """Render strictly compartmentalized prompt context with zero cross-asset IR merging.

    Sections emitted in fixed precedence order:

    1. ``[FOUNDATION: Soul]`` — personal foundation & hard boundaries (inviolable);
    2. ``[DOMAIN]`` — each domain asset in its own isolated subsection;
    3. ``[DECLARED LINKS]`` — declared links and lazy resolution disclosures,
       including mandatory ``[CONFLICT]`` surfacing for ``conflicts_with`` and
       ``[VERSION DRIFT]`` surfacing for ``resolved_version_drift``.
    """
    blocks: list[str] = []

    if soul_section is not None:
        soul_lines = [
            "[FOUNDATION: Soul]",
            "Scope: Personal cognitive foundation. Hard boundaries below cannot be silently overridden by any domain asset or overrides_in_scope link.",
        ]
        soul_lines.extend(_format_asset_compartment_entry(soul_section))
        blocks.append("\n".join(soul_lines))

    domain_lines = [
        "[DOMAIN]",
        "Scope: Isolated domain judgment assets (never merged into a single cross-asset IR).",
    ]
    if domain_sections:
        for idx, section in enumerate(domain_sections):
            if idx > 0:
                domain_lines.append("")
            domain_lines.extend(_format_asset_compartment_entry(section))
    else:
        domain_lines.append("(no domain assets loaded)")
    blocks.append("\n".join(domain_lines))

    link_lines = ["[DECLARED LINKS]"]
    if resolved_links:
        for res in resolved_links:
            lnk = res.link
            tags: list[str] = [f"state={res.state}"]
            if res.provenance_only:
                tags.append("provenance-only; not loaded")
            if res.requires_conflict_disclosure:
                tags.insert(0, "CONFLICT")
            if res.requires_drift_disclosure:
                tags.insert(0, "VERSION DRIFT")
            if res.state == STATE_DIGEST_MISMATCH_REJECTED:
                tags.insert(0, "INTEGRITY REJECTED")

            line = (
                f"- {lnk.source.short_label()} --[{lnk.verb}]--> {lnk.target.short_label()} "
                f"({'; '.join(tags)})"
            )
            link_lines.append(line)

            if lnk.verb == VERB_CONFLICTS_WITH:
                rationale = lnk.rationale or "Declared conflict between assets."
                link_lines.append(
                    f"  [CONFLICT DISCLOSURE REQUIRED] Surface this conflict explicitly to the user "
                    f"instead of silently choosing one side. Rationale: {rationale}"
                )
            if res.state == STATE_RESOLVED_VERSION_DRIFT:
                link_lines.append(
                    f"  [VERSION DRIFT DISCLOSURE] Link pinned {lnk.target.asset_version} "
                    f"({lnk.target.expected_digest_c}), but local library holds "
                    f"{res.observed_version or 'unknown'} ({res.observed_digest_c or 'unknown'})."
                )
            if lnk.verb == VERB_OVERRIDES_IN_SCOPE:
                link_lines.append(
                    f"  Override scope: {lnk.override_scope} | Rationale: {lnk.rationale} "
                    "(Hard boundaries remain inviolable.)"
                )
            if res.state == STATE_DIGEST_MISMATCH_REJECTED:
                link_lines.append(
                    f"  [INTEGRITY REJECTED] Target content was NOT loaded: {res.reason}"
                )
            elif res.state in (
                STATE_LOCKED_REQUIRES_UNLOCK,
                STATE_AVAILABLE_NOT_AUTHORIZED,
                STATE_UNAVAILABLE_OFFLINE,
                STATE_TARGET_MISSING_OR_WITHDRAWN,
            ):
                link_lines.append(f"  Status detail: {res.reason}")
    else:
        link_lines.append("(no declared inter-asset links)")
    blocks.append("\n".join(link_lines))

    return "\n\n".join(blocks)


# -- Atomic 0o600 Graph Store (<state_dir>/library/asset-graph.json) ----------


class InterAssetLinkGraph:
    """Thread-safe Layer-1 cross-asset link graph stored atomically at ``0o600``."""

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        state_dir: Optional[str | Path] = None,
    ) -> None:
        self.path = Path(path).expanduser() if path is not None else default_graph_path(state_dir)
        self._lock = threading.RLock()
        self._links: dict[str, InterAssetLink] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        if self.path.is_symlink():
            raise InterAssetLinkError(
                "graph_path_symlink_refused",
                "asset-graph.json path must not be a symlink",
            )
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InterAssetLinkError("graph_corrupt", f"cannot read asset-graph.json: {exc}") from exc
        if not isinstance(raw, dict) or raw.get("schema_version") != GRAPH_SCHEMA_VERSION:
            raise InterAssetLinkError("graph_corrupt", "asset-graph.json has invalid schema_version")
        raw_links = raw.get("links")
        if not isinstance(raw_links, list):
            raise InterAssetLinkError("graph_corrupt", "asset-graph.json links must be a list")
        loaded: dict[str, InterAssetLink] = {}
        for row in raw_links:
            link = InterAssetLink.from_dict(row)
            loaded[link.link_id] = link
        self._links = loaded

    def _save(self) -> None:
        payload = {
            "schema_version": GRAPH_SCHEMA_VERSION,
            "extension": EXTENSION_ID,
            "critical": EXTENSION_CRITICAL,
            "updated_at": _now_iso(),
            "links": [lnk.to_dict() for lnk in self._sorted_links()],
        }
        _write_atomic_0600(
            self.path,
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        )

    def _sorted_links(self) -> list[InterAssetLink]:
        return sorted(
            self._links.values(),
            key=lambda l: (l.source.asset_id, l.source.asset_version, l.verb, l.target.asset_id, l.link_id),
        )

    def add_link(
        self,
        link: InterAssetLink | Mapping[str, Any],
        *,
        library: Optional[Any] = None,
    ) -> InterAssetLink:
        """Validate, deduplicate, and atomically persist one link at ``0o600``."""
        parsed = link if isinstance(link, InterAssetLink) else InterAssetLink.from_dict(link)
        # Auto-mark private Soul target if detected from library metadata.
        if not parsed.target_is_private_soul and library is not None and is_private_soul_link(parsed, library=library):
            parsed = InterAssetLink(
                link_id=parsed.link_id,
                source=parsed.source,
                verb=parsed.verb,
                target=parsed.target,
                override_scope=parsed.override_scope,
                rationale=parsed.rationale,
                target_is_private_soul=True,
                created_at=parsed.created_at,
                remote_hint=parsed.remote_hint,
                respects_hard_boundaries=True,
            )
        with self._lock:
            for existing in self._links.values():
                if (
                    existing.source == parsed.source
                    and existing.verb == parsed.verb
                    and existing.target == parsed.target
                ):
                    return existing
            self._links[parsed.link_id] = parsed
            self._save()
            return parsed

    def remove_link(self, link_id: str) -> bool:
        with self._lock:
            removed = self._links.pop(str(link_id or ""), None) is not None
            if removed:
                self._save()
            return removed

    def get(self, link_id: str) -> Optional[InterAssetLink]:
        with self._lock:
            return self._links.get(str(link_id or ""))

    def list_links(
        self,
        *,
        source_asset_id: Optional[str] = None,
        source_version: Optional[str] = None,
        target_asset_id: Optional[str] = None,
        verb: Optional[str] = None,
    ) -> list[InterAssetLink]:
        with self._lock:
            rows = self._sorted_links()
        out: list[InterAssetLink] = []
        for lnk in rows:
            if source_asset_id and lnk.source.asset_id != source_asset_id:
                continue
            if source_version and lnk.source.asset_version != source_version:
                continue
            if target_asset_id and lnk.target.asset_id != target_asset_id:
                continue
            if verb and lnk.verb != verb:
                continue
            out.append(lnk)
        return out

    def resolve_for_source(
        self,
        source_asset_id: str,
        library: Any,
        *,
        source_version: Optional[str] = None,
        **resolve_kwargs: Any,
    ) -> list[LinkResolution]:
        """Lazily resolve all outgoing links for ``source_asset_id``."""
        links = self.list_links(source_asset_id=source_asset_id, source_version=source_version)
        return [resolve_link(lnk, library, **resolve_kwargs) for lnk in links]

    def export_for_domain(
        self,
        source_asset_id: str,
        *,
        source_version: Optional[str] = None,
        strip_private_soul_links: bool = True,
        soul_asset_ids: Optional[Iterable[str]] = None,
        soul_asset_uids: Optional[Iterable[str]] = None,
        library: Optional[Any] = None,
    ) -> dict[str, Any]:
        """Export a domain asset's links as ``kdna.ext.inter-asset-links/0.1``, stripping Soul links by default."""
        links = self.list_links(source_asset_id=source_asset_id, source_version=source_version)
        return export_domain_links_extension(
            links,
            strip_private_soul_links=strip_private_soul_links,
            soul_asset_ids=soul_asset_ids,
            soul_asset_uids=soul_asset_uids,
            library=library,
        )

    def import_extension(
        self,
        ext_block: Mapping[str, Any],
        *,
        library: Optional[Any] = None,
    ) -> list[InterAssetLink]:
        """Import links from a ``kdna.ext.inter-asset-links/0.1`` extension block."""
        parsed = deserialize_extension_payload(ext_block)
        return [self.add_link(lnk, library=library) for lnk in parsed]


__all__ = [
    "EXTENSION_CRITICAL",
    "EXTENSION_ID",
    "GRAPH_FILENAME",
    "GRAPH_SCHEMA_VERSION",
    "PROVENANCE_ONLY_VERBS",
    "RELATION_VERBS",
    "RESOLUTION_STATES",
    "STATE_AVAILABLE_NOT_AUTHORIZED",
    "STATE_DIGEST_MISMATCH_REJECTED",
    "STATE_LOCKED_REQUIRES_UNLOCK",
    "STATE_RESOLVED_EXACT",
    "STATE_RESOLVED_VERSION_DRIFT",
    "STATE_TARGET_MISSING_OR_WITHDRAWN",
    "STATE_UNAVAILABLE_OFFLINE",
    "VERB_CITES",
    "VERB_COMPLEMENTS",
    "VERB_CONFLICTS_WITH",
    "VERB_FORKED_FROM",
    "VERB_GROUNDED_IN",
    "VERB_GROUNDS",
    "VERB_OVERRIDES_IN_SCOPE",
    "VERB_SPECIALIZES",
    "AssetCoordinate",
    "InterAssetLink",
    "InterAssetLinkError",
    "InterAssetLinkGraph",
    "LinkResolution",
    "default_graph_path",
    "deserialize_extension_payload",
    "export_domain_links_extension",
    "format_compartmentalized_prompt",
    "is_private_soul_link",
    "resolve_link",
    "serialize_extension_payload",
]
