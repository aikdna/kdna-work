"""Layer-1 Cross-Asset Relations tests (asset-graph.json, 7-state resolver, export stripping, prompt compartments).

Verifies:
  1. Atomic ``0o600`` persistence at ``<state_dir>/library/asset-graph.json``
     (outside ``~/kdna-library`` so library layout purity stays intact).
  2. Cryptographic target coordinates (``asset_uid``, ``asset_id``,
     ``asset_version``, ``expected_digest_c``, mutually exclusive
     ``judgment_id? | topic_id?``).
  3. Closed-set relation verbs (8 verbs), including:
     - ``overrides_in_scope`` requiring ``override_scope`` + ``rationale`` and
       never silently overriding hard boundaries;
     - ``conflicts_with`` mandatory explicit conflict disclosure;
     - ``forked_from`` provenance-only (never triggers loading or sync).
  4. All 7 lazy resolution states:
     ``resolved_exact``, ``resolved_version_drift``, ``available_not_authorized``,
     ``locked_requires_unlock``, ``unavailable_offline``,
     ``target_missing_or_withdrawn``, ``digest_mismatch_rejected``.
  5. Serialization via non-critical extension ``kdna.ext.inter-asset-links/0.1``
     (``critical: false``) with default stripping of private Soul KDNA links on
     domain export (``strip_private_soul_links=True`` by default).
  6. Compartmentalized prompt formatter (``[FOUNDATION: Soul]``, ``[DOMAIN]``,
     ``[DECLARED LINKS]`` — zero cross-asset IR merging, explicit conflict &
     version-drift disclosure).
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from coworker.tools.inter_asset_links import (
    EXTENSION_CRITICAL,
    EXTENSION_ID,
    RELATION_VERBS,
    RESOLUTION_STATES,
    STATE_AVAILABLE_NOT_AUTHORIZED,
    STATE_DIGEST_MISMATCH_REJECTED,
    STATE_LOCKED_REQUIRES_UNLOCK,
    STATE_RESOLVED_EXACT,
    STATE_RESOLVED_VERSION_DRIFT,
    STATE_TARGET_MISSING_OR_WITHDRAWN,
    STATE_UNAVAILABLE_OFFLINE,
    VERB_CITES,
    VERB_COMPLEMENTS,
    VERB_CONFLICTS_WITH,
    VERB_FORKED_FROM,
    VERB_GROUNDED_IN,
    VERB_GROUNDS,
    VERB_OVERRIDES_IN_SCOPE,
    VERB_SPECIALIZES,
    AssetCoordinate,
    InterAssetLink,
    InterAssetLinkError,
    InterAssetLinkGraph,
    deserialize_extension_payload,
    export_domain_links_extension,
    format_compartmentalized_prompt,
    resolve_link,
    serialize_extension_payload,
)
from coworker.tools.kdna_library import ASSETS_DIR, INDEX_NAME, KdnaLibrary

DIGEST_1 = "sha256:" + "1" * 64
DIGEST_2 = "sha256:" + "2" * 64
DIGEST_3 = "sha256:" + "3" * 64
DIGEST_SOUL = "sha256:" + "5" * 64
DIGEST_TAMPERED = "sha256:" + "f" * 64


def _coord(
    asset_id: str,
    version: str = "1.0.0",
    *,
    uid: str = "",
    digest_c: str = DIGEST_1,
    judgment_id: str | None = None,
    topic_id: str | None = None,
) -> AssetCoordinate:
    return AssetCoordinate(
        asset_uid=uid or f"uid:{asset_id}",
        asset_id=asset_id,
        asset_version=version,
        expected_digest_c=digest_c,
        judgment_id=judgment_id,
        topic_id=topic_id,
    )


def _seed_library(tmp_path: Path, entries: list[dict[str, Any]]) -> KdnaLibrary:
    lib = KdnaLibrary(tmp_path / "kdna-library")
    lib._ensure_layout()
    lib._write_index(
        {
            "schema_version": 2,
            "updated_at": "2026-12-03T00:00:00+00:00",
            "assets": entries,
        }
    )
    return lib


# --------------------------------------------------------------------------- #
# 1. Atomic 0o600 Storage & Library Purity
# --------------------------------------------------------------------------- #


def test_atomic_0600_graph_persistence_and_library_layout_purity(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    lib = _seed_library(tmp_path, [])
    graph = lib.asset_graph(state_dir=state_dir)

    assert graph.path == state_dir / "library" / "asset-graph.json"
    src = _coord("asset:writing-style", "1.0.0", digest_c=DIGEST_1, judgment_id="w:clarity")
    dst = _coord("asset:editorial-core", "2.0.0", digest_c=DIGEST_2, topic_id="tone")
    added = graph.add_link(InterAssetLink(source=src, verb=VERB_GROUNDED_IN, target=dst))

    assert graph.path.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(graph.path.stat().st_mode) == 0o600

    # Library root remains strictly pure (only library.json + assets/).
    assert set(p.name for p in lib.root.iterdir()) == {INDEX_NAME, ASSETS_DIR}

    # Reload from disk and verify exact round-trip + deduplication.
    reloaded = InterAssetLinkGraph(state_dir=state_dir)
    listed = reloaded.list_links(source_asset_id="asset:writing-style")
    assert len(listed) == 1
    assert listed[0] == added

    dup = reloaded.add_link(InterAssetLink(source=src, verb=VERB_GROUNDED_IN, target=dst))
    assert dup.link_id == added.link_id
    assert len(reloaded.list_links()) == 1

    # Symlink refusal on load/write.
    real_target = tmp_path / "outside.json"
    real_target.write_text("{}", encoding="utf-8")
    sym = tmp_path / "sym-graph.json"
    sym.symlink_to(real_target)
    with pytest.raises(InterAssetLinkError) as exc:
        InterAssetLinkGraph(path=sym)
    assert exc.value.code == "graph_path_symlink_refused"


# --------------------------------------------------------------------------- #
# 2. Cryptographic Coordinates & Closed-Set Verb Governance
# --------------------------------------------------------------------------- #


def test_coordinate_and_closed_set_verb_validation() -> None:
    assert RELATION_VERBS == {
        VERB_GROUNDS,
        VERB_GROUNDED_IN,
        VERB_SPECIALIZES,
        VERB_OVERRIDES_IN_SCOPE,
        VERB_CITES,
        VERB_CONFLICTS_WITH,
        VERB_COMPLEMENTS,
        VERB_FORKED_FROM,
    }

    # Rejects setting both judgment_id and topic_id.
    with pytest.raises(InterAssetLinkError) as amb:
        _coord("asset:a", judgment_id="j:1", topic_id="t:1")
    assert amb.value.code == "ambiguous_target_anchor"

    # Rejects malformed digest_c.
    with pytest.raises(InterAssetLinkError) as bad_dc:
        AssetCoordinate(
            asset_uid="uid:a",
            asset_id="asset:a",
            asset_version="1.0.0",
            expected_digest_c="md5:1234",
        )
    assert bad_dc.value.code == "invalid_expected_digest_c"

    src = _coord("asset:domain-a", "1.0.0", digest_c=DIGEST_1)
    dst = _coord("asset:domain-b", "1.0.0", digest_c=DIGEST_2)

    # Unknown verb rejected.
    with pytest.raises(InterAssetLinkError) as bad_verb:
        InterAssetLink(source=src, verb="merges_into", target=dst)
    assert bad_verb.value.code == "invalid_relation_verb"

    # Self-link rejected.
    with pytest.raises(InterAssetLinkError) as self_err:
        InterAssetLink(source=src, verb=VERB_CITES, target=src)
    assert self_err.value.code == "self_link_forbidden"

    # overrides_in_scope requires BOTH override_scope AND rationale, and can never override hard boundaries.
    with pytest.raises(InterAssetLinkError) as missing_scope:
        InterAssetLink(source=src, verb=VERB_OVERRIDES_IN_SCOPE, target=dst, rationale="has rationale only")
    assert missing_scope.value.code == "override_scope_and_rationale_required"

    with pytest.raises(InterAssetLinkError) as missing_rat:
        InterAssetLink(source=src, verb=VERB_OVERRIDES_IN_SCOPE, target=dst, override_scope="draft_format")
    assert missing_rat.value.code == "override_scope_and_rationale_required"

    with pytest.raises(InterAssetLinkError) as hb_err:
        InterAssetLink.from_dict(
            {
                "source": src.to_dict(),
                "verb": VERB_OVERRIDES_IN_SCOPE,
                "target": dst.to_dict(),
                "override_scope": "security",
                "rationale": "attempt to bypass",
                "overrides_hard_boundaries": True,
            }
        )
    assert hb_err.value.code == "hard_boundary_override_forbidden"

    valid_override = InterAssetLink(
        source=src,
        verb=VERB_OVERRIDES_IN_SCOPE,
        target=dst,
        override_scope="marketing_headline_brevity",
        rationale="Social copy prefers shorter headlines than technical prose.",
    )
    assert valid_override.respects_hard_boundaries is True


# --------------------------------------------------------------------------- #
# 3. 7-State Lazy Resolution Machine + forked_from Provenance-Only Guard
# --------------------------------------------------------------------------- #


def test_seven_state_lazy_resolution_machine(tmp_path: Path) -> None:
    assert len(RESOLUTION_STATES) == 7

    lib = _seed_library(
        tmp_path,
        [
            {
                "asset_id": "asset:exact",
                "asset_uid": "uid:asset:exact",
                "version": "1.0.0",
                "digest_c": DIGEST_1,
                "state": "enabled",
                "protected": False,
                "visibility": "visible",
                "priority": 0,
            },
            {
                "asset_id": "asset:drift",
                "asset_uid": "uid:asset:drift",
                "version": "1.2.0",
                "digest_c": DIGEST_2,
                "state": "enabled",
                "protected": False,
                "visibility": "visible",
                "priority": 1,
            },
            {
                "asset_id": "asset:disabled-local",
                "asset_uid": "uid:asset:disabled-local",
                "version": "1.0.0",
                "digest_c": DIGEST_1,
                "state": "disabled",
                "protected": False,
                "visibility": "visible",
                "priority": 2,
            },
            {
                "asset_id": "asset:locked-soul",
                "asset_uid": "uid:asset:locked-soul",
                "version": "1.0.0",
                "digest_c": DIGEST_SOUL,
                "state": "enabled",
                "protected": True,
                "requires_decryption": True,
                "soul": True,
                "lifecycle": "soul",
                "visibility": "hidden",
                "priority": 3,
            },
            {
                "asset_id": "asset:tampered",
                "asset_uid": "uid:asset:tampered",
                "version": "1.0.0",
                "digest_c": DIGEST_TAMPERED,
                "state": "enabled",
                "protected": False,
                "visibility": "visible",
                "priority": 4,
            },
        ],
    )
    src = _coord("asset:caller", "1.0.0", digest_c=DIGEST_3)
    observed_states: set[str] = set()

    # 1. resolved_exact
    r1 = resolve_link(InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:exact", "1.0.0", digest_c=DIGEST_1)), lib)
    assert r1.state == STATE_RESOLVED_EXACT
    assert r1.load_allowed is True
    observed_states.add(r1.state)

    # 2. resolved_version_drift
    r2 = resolve_link(InterAssetLink(source=src, verb=VERB_SPECIALIZES, target=_coord("asset:drift", "1.0.0", digest_c=DIGEST_1)), lib)
    assert r2.state == STATE_RESOLVED_VERSION_DRIFT
    assert r2.observed_version == "1.2.0"
    assert r2.requires_drift_disclosure is True
    observed_states.add(r2.state)

    # 3. available_not_authorized (disabled locally OR not in authorized allowlist)
    r3 = resolve_link(InterAssetLink(source=src, verb=VERB_COMPLEMENTS, target=_coord("asset:disabled-local", "1.0.0", digest_c=DIGEST_1)), lib)
    assert r3.state == STATE_AVAILABLE_NOT_AUTHORIZED
    assert r3.load_allowed is False
    observed_states.add(r3.state)

    r3b = resolve_link(
        InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:exact", "1.0.0", digest_c=DIGEST_1)),
        lib,
        authorized_assets={"asset:other"},
    )
    assert r3b.state == STATE_AVAILABLE_NOT_AUTHORIZED

    # 4. locked_requires_unlock (and unlocks cleanly once present in unlocked_assets)
    soul_link = InterAssetLink(
        source=src,
        verb=VERB_GROUNDED_IN,
        target=_coord("asset:locked-soul", "1.0.0", digest_c=DIGEST_SOUL),
        target_is_private_soul=True,
    )
    r4 = resolve_link(soul_link, lib)
    assert r4.state == STATE_LOCKED_REQUIRES_UNLOCK
    assert r4.load_allowed is False
    observed_states.add(r4.state)

    r4_unlocked = resolve_link(soul_link, lib, unlocked_assets={("asset:locked-soul", "1.0.0")})
    assert r4_unlocked.state == STATE_RESOLVED_EXACT
    assert r4_unlocked.load_allowed is True

    # 5. unavailable_offline
    r5 = resolve_link(
        InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:remote-only", "1.0.0", digest_c=DIGEST_1)),
        lib,
        offline=True,
    )
    assert r5.state == STATE_UNAVAILABLE_OFFLINE
    assert r5.load_allowed is False
    observed_states.add(r5.state)

    # 6. target_missing_or_withdrawn (both absent online and explicitly withdrawn even when local)
    r6 = resolve_link(
        InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:missing-nowhere", "1.0.0", digest_c=DIGEST_1)),
        lib,
        offline=False,
    )
    assert r6.state == STATE_TARGET_MISSING_OR_WITHDRAWN
    observed_states.add(r6.state)

    r6_withdrawn = resolve_link(
        InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:exact", "1.0.0", digest_c=DIGEST_1)),
        lib,
        withdrawn_targets={("asset:exact", "1.0.0")},
    )
    assert r6_withdrawn.state == STATE_TARGET_MISSING_OR_WITHDRAWN

    # 7. digest_mismatch_rejected
    r7 = resolve_link(
        InterAssetLink(source=src, verb=VERB_CITES, target=_coord("asset:tampered", "1.0.0", digest_c=DIGEST_1)),
        lib,
    )
    assert r7.state == STATE_DIGEST_MISMATCH_REJECTED
    assert r7.load_allowed is False
    observed_states.add(r7.state)

    # All 7 distinct states verified!
    assert observed_states == RESOLUTION_STATES


def test_forked_from_is_strictly_provenance_only_and_never_triggers_load_or_sync(tmp_path: Path) -> None:
    lib = _seed_library(
        tmp_path,
        [
            {
                "asset_id": "asset:upstream-origin",
                "asset_uid": "uid:asset:upstream-origin",
                "version": "1.0.0",
                "digest_c": DIGEST_1,
                "state": "enabled",
                "protected": False,
            }
        ],
    )
    src = _coord("asset:my-fork", "1.0.0", digest_c=DIGEST_2)
    load_calls: list[str] = []
    sync_calls: list[str] = []

    fork_local = InterAssetLink(
        source=src,
        verb=VERB_FORKED_FROM,
        target=_coord("asset:upstream-origin", "1.0.0", digest_c=DIGEST_1),
    )
    res_local = resolve_link(
        fork_local,
        lib,
        on_load_trigger=lambda lnk, _e: load_calls.append(lnk.link_id),
        on_sync_trigger=lambda lnk: sync_calls.append(lnk.link_id),
    )
    assert res_local.state == STATE_RESOLVED_EXACT
    assert res_local.provenance_only is True
    assert res_local.load_allowed is False
    assert res_local.sync_allowed is False
    assert load_calls == [] and sync_calls == []

    fork_remote = InterAssetLink(
        source=src,
        verb=VERB_FORKED_FROM,
        target=_coord("asset:remote-origin", "1.0.0", digest_c=DIGEST_1),
        remote_hint="https://example.invalid/remote-origin.kdna",
    )
    res_remote = resolve_link(
        fork_remote,
        lib,
        remote_available_targets={"asset:remote-origin"},
        on_load_trigger=lambda lnk, _e: load_calls.append(lnk.link_id),
        on_sync_trigger=lambda lnk: sync_calls.append(lnk.link_id),
    )
    assert res_remote.provenance_only is True
    assert res_remote.load_allowed is False
    assert res_remote.sync_allowed is False
    assert load_calls == [] and sync_calls == []


# --------------------------------------------------------------------------- #
# 4. Extension Serialization & Default Stripping of Private Soul Links
# --------------------------------------------------------------------------- #


def test_extension_serialization_strips_private_soul_links_by_default(tmp_path: Path) -> None:
    lib = _seed_library(
        tmp_path,
        [
            {
                "asset_id": "asset:my-personal-mirror",
                "asset_uid": "uid:soul-mirror-01",
                "version": "1.0.0",
                "digest_c": DIGEST_SOUL,
                "lifecycle": "soul",
                "soul": True,
                "protected": True,
                "visibility": "hidden",
            },
            {
                "asset_id": "asset:public-style",
                "asset_uid": "uid:public-style",
                "version": "1.0.0",
                "digest_c": DIGEST_2,
                "lifecycle": "user",
                "soul": False,
                "protected": False,
                "visibility": "visible",
            },
        ],
    )
    graph = lib.asset_graph(state_dir=tmp_path / "state")
    domain_src = _coord("asset:code-review", "1.0.0", digest_c=DIGEST_1)

    soul_link_by_lib = graph.add_link(
        InterAssetLink(
            source=domain_src,
            verb=VERB_GROUNDED_IN,
            target=_coord("asset:my-personal-mirror", "1.0.0", uid="uid:soul-mirror-01", digest_c=DIGEST_SOUL),
        ),
        library=lib,
    )
    soul_link_explicit = graph.add_link(
        InterAssetLink(
            source=domain_src,
            verb=VERB_GROUNDS,
            target=_coord("asset:soul:private-core", "1.0.0", digest_c=DIGEST_SOUL),
            target_is_private_soul=True,
        ),
    )
    public_link = graph.add_link(
        InterAssetLink(
            source=domain_src,
            verb=VERB_CITES,
            target=_coord("asset:public-style", "1.0.0", uid="uid:public-style", digest_c=DIGEST_2),
        ),
        library=lib,
    )

    # Default export MUST strip ALL private Soul KDNA links!
    exported_default = graph.export_for_domain("asset:code-review", library=lib)
    ext_block = exported_default["extension_block"]
    assert ext_block["extension"] == EXTENSION_ID
    assert ext_block["critical"] is EXTENSION_CRITICAL is False
    assert exported_default["strip_private_soul_links"] is True
    assert exported_default["exported_count"] == 1
    assert exported_default["stripped_private_soul_count"] == 2
    assert set(exported_default["stripped_link_ids"]) == {soul_link_by_lib.link_id, soul_link_explicit.link_id}

    roundtripped = deserialize_extension_payload(ext_block)
    assert len(roundtripped) == 1
    assert roundtripped[0].link_id == public_link.link_id
    assert "my-personal-mirror" not in json.dumps(ext_block)
    assert "private-core" not in json.dumps(ext_block)

    # Explicit opt-in strip_private_soul_links=False preserves all 3 links (e.g. encrypted personal backup).
    exported_full = export_domain_links_extension(
        graph.list_links(source_asset_id="asset:code-review"),
        strip_private_soul_links=False,
        library=lib,
    )
    assert exported_full["exported_count"] == 3
    assert exported_full["stripped_private_soul_count"] == 0

    # Non-critical enforcement: reject critical: true on deserialize.
    with pytest.raises(InterAssetLinkError) as crit_err:
        deserialize_extension_payload({**ext_block, "critical": True})
    assert crit_err.value.code == "extension_must_be_non_critical"

    # Direct serialize_extension_payload defaults to stripping private soul links too.
    direct_ext = serialize_extension_payload([soul_link_explicit, public_link])
    assert len(direct_ext["links"]) == 1
    assert direct_ext["links"][0]["target"]["asset_id"] == "asset:public-style"


# --------------------------------------------------------------------------- #
# 5. Compartmentalized Prompt Formatter (Zero Cross-Asset IR Merging)
# --------------------------------------------------------------------------- #


def test_compartmentalized_prompt_formatter_separates_compartments_and_discloses_conflicts_and_drift(
    tmp_path: Path,
) -> None:
    lib = _seed_library(
        tmp_path,
        [
            {
                "asset_id": "asset:domain-b",
                "asset_uid": "uid:asset:domain-b",
                "version": "1.1.0",  # Drift vs 1.0.0 pinned in link!
                "digest_c": DIGEST_2,
                "state": "enabled",
            },
            {
                "asset_id": "asset:domain-c",
                "asset_uid": "uid:asset:domain-c",
                "version": "1.0.0",
                "digest_c": DIGEST_3,
                "state": "enabled",
            },
        ],
    )
    src = _coord("asset:domain-a", "1.0.0", digest_c=DIGEST_1)
    conflict_link = InterAssetLink(
        source=src,
        verb=VERB_CONFLICTS_WITH,
        target=_coord("asset:domain-c", "1.0.0", digest_c=DIGEST_3),
        rationale="Domain A favors rapid iteration while Domain C enforces formal change freeze.",
    )
    drift_link = InterAssetLink(
        source=src,
        verb=VERB_OVERRIDES_IN_SCOPE,
        target=_coord("asset:domain-b", "1.0.0", digest_c=DIGEST_1),
        override_scope="formatting_density",
        rationale="Executive briefs prefer dense tables over narrative paragraphs.",
    )
    fork_link = InterAssetLink(
        source=src,
        verb=VERB_FORKED_FROM,
        target=_coord("asset:domain-c", "1.0.0", digest_c=DIGEST_3),
    )

    resolved = [
        resolve_link(conflict_link, lib),
        resolve_link(drift_link, lib),
        resolve_link(fork_link, lib),
    ]

    prompt = format_compartmentalized_prompt(
        soul_section={
            "asset_id": "asset:personal-foundation",
            "version": "1.0.0",
            "title": "Personal Foundation",
            "boundaries": ["Never fabricate verification evidence."],
            "judgments": [{"judgment_id": "s:truth", "statement": "Prefer verified facts over speculation."}],
        },
        domain_sections=[
            {
                "asset_id": "asset:domain-a",
                "version": "1.0.0",
                "title": "Domain A",
                "boundaries": ["Do not expose internal credentials."],
                "judgments": [{"judgment_id": "a:1", "statement": "Ship small reversible diffs."}],
            },
            {
                "asset_id": "asset:domain-c",
                "version": "1.0.0",
                "title": "Domain C",
                "judgments": [{"judgment_id": "c:1", "statement": "Require formal freeze review."}],
            },
        ],
        resolved_links=resolved,
    )

    # Strict compartment ordering: [FOUNDATION: Soul] -> [DOMAIN] -> [DECLARED LINKS].
    i_soul = prompt.index("[FOUNDATION: Soul]")
    i_domain = prompt.index("[DOMAIN]")
    i_links = prompt.index("[DECLARED LINKS]")
    assert i_soul < i_domain < i_links

    # Zero cross-asset IR merging: Domain A and Domain C remain separate subsections.
    assert "### asset:domain-a@1.0.0 — Domain A" in prompt
    assert "### asset:domain-c@1.0.0 — Domain C" in prompt
    assert "Never fabricate verification evidence." in prompt

    # Mandatory explicit conflict & version-drift disclosure + provenance-only marker.
    assert "[CONFLICT DISCLOSURE REQUIRED]" in prompt
    assert "Domain A favors rapid iteration while Domain C enforces formal change freeze." in prompt
    assert "[VERSION DRIFT DISCLOSURE]" in prompt
    assert "1.0.0" in prompt and "1.1.0" in prompt
    assert "Hard boundaries remain inviolable." in prompt
    assert "provenance-only; not loaded" in prompt


# --------------------------------------------------------------------------- #
# 6. Live Container 0.6.0 digest_c Integration with KdnaLibrary
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("offline_046_cli")
def test_kdna_library_caches_digest_c_and_resolves_layer1_link_on_real_060_asset(tmp_path: Path) -> None:
    whitepaper = (
        Path(__file__).resolve().parents[1]
        / "coworker"
        / "data"
        / "samples"
        / "kdna-whitepaper-2.1.0.zh-CN.kdna"
    )
    assert whitepaper.is_file()

    lib = KdnaLibrary(tmp_path / "lib")
    installed = lib.install(str(whitepaper), source="official-bundled")
    assert installed["ok"] is True, installed
    entry = installed["entry"]
    assert entry["asset_id"] == "asset:kdna-whitepaper"
    assert entry["version"] == "2.1.0"
    digest_c = lib.canonical_digest_c("asset:kdna-whitepaper", "2.1.0")
    assert digest_c is not None and digest_c.startswith("sha256:")
    assert entry["digest_c"] == digest_c
    asset_uid = entry.get("asset_uid") or "uid:asset:kdna-whitepaper"

    graph = lib.asset_graph(state_dir=tmp_path / "state")
    link = graph.add_link(
        InterAssetLink(
            source=_coord("asset:local-playbook", "1.0.0", digest_c=DIGEST_1),
            verb=VERB_CITES,
            target=AssetCoordinate(
                asset_uid=asset_uid,
                asset_id="asset:kdna-whitepaper",
                asset_version="2.1.0",
                expected_digest_c=digest_c,
            ),
        )
    )
    resolved = graph.resolve_for_source("asset:local-playbook", lib)
    assert len(resolved) == 1
    assert resolved[0].link.link_id == link.link_id
    assert resolved[0].state == STATE_RESOLVED_EXACT
    assert resolved[0].observed_digest_c == digest_c

    # Library layout purity stays intact (asset-graph.json lives under state_dir, NOT lib.root!).
    assert set(p.name for p in lib.root.iterdir()) == {INDEX_NAME, ASSETS_DIR}
