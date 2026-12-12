"""The desktop's encrypted edge, wired to the device registry: one object, two directions.

Everything phase 8 adds on this side is here, so the rest of the runtime learns exactly two facts:
"content-bearing frames leave sealed, if an operator turned it on" and "content-bearing frames that
arrive sealed are opened before the ordinary gates see them". Nothing else in the codebase has to
know what HPKE is.

Two deliberate non-behaviours:

* **Nothing happens in plain mode.** The key ring is built lazily, so a plain-mode desktop never
  generates an edge key, never reads ``KDNWORK_EDGE_MODE`` twice, and leaves every phase-1..7
  assertion exactly where it was. ``seal_content`` returns its input unchanged; ``open_inbound``
  refuses sealed frames by name rather than pretending to read them.
* **A device without a published edge key is not a sealing target.** Pairing is where the phone
  hands over its edge bundle (the ``public_key`` slot has existed since phase 2, and the phone used
  to send an empty string into it). A device that paired before phase 8 -- or on a build that does
  not publish one -- gets an honest, named "no peer key yet" instead of a frame sealed to a key
  nobody has.
"""

from __future__ import annotations

import inspect
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from . import crypto
from .handoff import (
    MaterialHandoffEnvelope,
    MaterialHandoffTracker,
    parse_material_handoff,
)
from .identity_store import (
    default_identity_store_path,
    load_or_create_identity_seed,
    rotate_identity_seed,
)
from .keys import EDGE_DEFAULT_WINDOW_SECONDS, EdgeKeyError, EdgeKeyRing, edge_window_covers_ttl
from .mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED, edge_mode, sealed_enabled
from .pairing import (
    PairingInviteBundle,
    build_pairing_invite_bundle,
    build_welcome_identity_inner,
)
from .provenance import (
    FrozenTaskJudgmentSnapshot,
    TaskJudgmentIsolationRegistry,
    TaskJudgmentProvenance,
    attach_provenance_to_direct_body,
    attach_provenance_to_relay_completion,
    build_judgment_provenance,
)
from .receipts import (
    AskUserConsumptionReceipt,
    sign_ask_user_receipt,
    verify_ask_user_receipt,
)
from .sealed import (
    CODE_EDGE_KEY_RETIRED,
    CODE_EDGE_UNAUTHENTICATED,
    DIRECTION_TO_DESKTOP,
    DIRECTION_TO_DEVICE,
    SealedRefused,
    check_sealed_frame,
    open_content_frame,
    party_from_ring,
    seal_content_frame,
)
from .wire import (
    CONTENT_KINDS,
    ENVELOPE_FIELD,
    ENVELOPE_SEALED,
    b64u_decode,
    b64u_encode,
    is_sealed,
)

#: The queue TTL the key window must cover. The relay's answer queue is the longest-lived thing a
#: frame can sit in (72 h), so that is the number the startup check compares against.
DEFAULT_QUEUE_TTL_SECONDS = 72 * 3600.0

#: The prefix of the value a phone publishes in the pairing hint's ``public_key`` slot. The slot
#: predates phase 8 and used to carry an empty string; a prefixed value is unambiguously the edge
#: bundle, and an unprefixed one is left alone (no reinterpretation of old data).
EDGE_BUNDLE_PREFIX = "edge1"

#: The refusal the desktop reports when it has no sealed frame to send.
CODE_EDGE_PEER_KEY_MISSING = "edge_peer_key_missing"


def encode_bundle(identity_public: bytes, dh_public: bytes) -> str:
    """The pairing slot's value: this device's edge identity and its current DH key."""
    return f"{EDGE_BUNDLE_PREFIX}:{b64u_encode(identity_public)}:{b64u_encode(dh_public)}"


def decode_bundle(text: Any) -> Optional[tuple[bytes, bytes]]:
    """Parse a pairing slot value, or ``None`` when it is not an edge bundle."""
    parts = str(text or "").split(":")
    if len(parts) != 3 or parts[0] != EDGE_BUNDLE_PREFIX:
        return None
    try:
        identity = b64u_decode(parts[1])
        dh = b64u_decode(parts[2])
    except Exception:  # noqa: BLE001 -- a malformed bundle is "not a bundle", never a crash
        return None
    if len(identity) != 32 or len(dh) != 32:
        return None
    return identity, dh


class EdgeService:
    """The desktop's edge: a lazily built key ring, plus the two frame directions."""

    def __init__(
        self,
        *,
        registry: Any,
        clock: Callable[[], float] = time.time,
        mode: Optional[str] = None,
        window_seconds: float = EDGE_DEFAULT_WINDOW_SECONDS,
        queue_ttl_seconds: float = DEFAULT_QUEUE_TTL_SECONDS,
        identity_store_path: Optional[str | Path] = None,
        task_provenance_path: Optional[str | Path] = None,
    ) -> None:
        self.registry = registry
        self._clock = clock
        self._mode = edge_mode(mode)
        self._window = float(window_seconds)
        self._queue_ttl = float(queue_ttl_seconds)
        if identity_store_path is None:
            self._identity_store_path = default_identity_store_path(registry)
        elif str(identity_store_path):
            self._identity_store_path = Path(identity_store_path).expanduser()
        else:
            self._identity_store_path = None
        self._ring_lock = threading.RLock()
        self._ring: Optional[EdgeKeyRing] = None
        self._task_provenance = TaskJudgmentIsolationRegistry(path=task_provenance_path)
        self._handoffs = MaterialHandoffTracker()
        self.last_refusal = ""
        if self._mode == EDGE_MODE_SEALED:
            self._check_window_covers_ttl()

    # -- mode and the ring -------------------------------------------------------
    def _check_window_covers_ttl(self) -> None:
        """Refuse a configuration that would queue ciphertext nobody can open (2.4-3)."""
        if edge_window_covers_ttl(self._window, self._queue_ttl) and crypto.available():
            return
        if not crypto.available():
            raise EdgeKeyError(
                "edge_crypto_unavailable",
                f"sealed 模式需要 HPKE 实现（{crypto.HPKE_REQUIREMENT}）；未安装时不得进入",
            )
        raise EdgeKeyError(
            "edge_window_shorter_than_ttl",
            f"边缘密钥窗口 {self._window:.0f}s 短于队列 TTL {self._queue_ttl:.0f}s："
            "队列里会留下谁也解不开的密文",
        )

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def enabled(self) -> bool:
        return self._mode == EDGE_MODE_SEALED

    @property
    def identity_store_path(self) -> Optional[Path]:
        """Where the stable Ed25519 identity seed is stored when sealed mode builds the ring."""
        return self._identity_store_path

    @property
    def ring(self) -> EdgeKeyRing:
        """The key ring. Built on first use, so plain mode never mints a key."""
        with self._ring_lock:
            if self._ring is None:
                identity_ikm: Optional[bytes] = None
                if self.enabled and self._identity_store_path is not None:
                    identity_ikm = load_or_create_identity_seed(self._identity_store_path)
                self._ring = EdgeKeyRing(
                    identity_ikm=identity_ikm,
                    clock=self._clock,
                    window_seconds=self._window,
                )
            return self._ring

    def rotate_identity(self) -> str:
        """Explicitly rotate the desktop Ed25519 identity seed and rebuild the ring.

        A no-op in plain mode (returns ``""`` without touching disk).
        """
        if not self.enabled:
            return ""
        with self._ring_lock:
            identity_ikm: Optional[bytes] = None
            if self._identity_store_path is not None:
                identity_ikm = rotate_identity_seed(self._identity_store_path)
            self._ring = EdgeKeyRing(
                identity_ikm=identity_ikm,
                clock=self._clock,
                window_seconds=self._window,
            )
            return self._ring.fingerprint()

    @property
    def ring_created(self) -> bool:
        """Whether any edge key material has been minted in this process yet."""
        return self._ring is not None

    @property
    def window_seconds(self) -> float:
        return self._window

    def fingerprint(self) -> str:
        """The short string the owner can compare between the desktop and the phone."""
        return self.ring.fingerprint() if self.enabled else ""

    # -- desktop -> phone --------------------------------------------------------
    def peer_bundle(self, device_id: str) -> Optional[tuple[bytes, bytes]]:
        """A device's published edge bundle, or ``None`` when it has not published one."""
        device = self.registry.get(str(device_id or ""))
        if device is None:
            return None
        return decode_bundle(getattr(device, "public_key", ""))

    def seal_content(self, frame: dict[str, Any], device_id: str) -> Optional[dict[str, Any]]:
        """Seal one desktop -> phone frame, or ``None`` when the peer has no published key yet.

        In plain mode this is the identity function -- the caller's frame goes out untouched.
        """
        if not self.enabled:
            return frame
        kind = str(frame.get("kind") or "")
        if kind not in CONTENT_KINDS:
            return frame
        bundle = self.peer_bundle(device_id)
        if bundle is None:
            self.last_refusal = (
                f"{CODE_EDGE_PEER_KEY_MISSING}: 设备 {device_id} 尚未公布边缘密钥"
                "（阶段 8 之前配对的设备需重新配对）"
            )
            return None
        _identity, peer_dh = bundle
        item = frame.get("item") if isinstance(frame.get("item"), dict) else {}
        item_id = str(item.get("item_id") or "")
        revision = item.get("revision")
        route: dict[str, Any] = {
            "provider": str(frame.get("provider") or ""),
            "kind": kind,
            "device_id": str(device_id or ""),
            "item_id": item_id,
            "collapse_key": str(item.get("collapse_key") or f"item:{item_id}"),
        }
        if isinstance(revision, int) and not isinstance(revision, bool):
            route["revision"] = revision
        try:
            sealed = seal_content_frame(
                dict(frame),
                route,
                party=party_from_ring(self.ring, signer_id=self.ring.fingerprint()),
                recipient_public=peer_dh,
                direction=DIRECTION_TO_DEVICE,
                include_identity=True,
            )
        except SealedRefused as exc:
            self.last_refusal = f"{exc.code}: {exc.reason}"
            return None
        self.last_refusal = ""
        return sealed

    # -- phone -> desktop --------------------------------------------------------
    def open_inbound(self, frame: Any) -> Optional[dict[str, Any]]:
        """Open one phone -> desktop sealed frame.

        Returns the inner frame. Raises :class:`SealedRefused` with a named code when the frame is
        refused, and returns ``None`` when the frame is not sealed at all (the caller keeps its
        ordinary path).
        """
        if not is_sealed(frame):
            return None
        if not self.enabled:
            raise SealedRefused(
                "field_not_allowed",
                f"本机 {EDGE_MODE_ENV}={EDGE_MODE_PLAIN}：不接受 {ENVELOPE_SEALED} 封缄帧，"
                "也不回落到按明文读它",
            )
        ok, code, reason = check_sealed_frame(frame, require_identity=False)
        if not ok:
            raise SealedRefused(code, reason)
        device_id = str(frame.get("device_id") or "")
        device = self.registry.get(device_id)
        if device is None:
            raise SealedRefused("unknown_device", f"设备 {device_id or '(空)'} 不在本机名册里")
        if str(getattr(device, "state", "")) != "active":
            raise SealedRefused(
                "device_revoked", f"设备 {device_id} 已撤销：边缘密钥同时作废，排队的密文一并丢弃"
            )
        bundle = decode_bundle(getattr(device, "public_key", ""))
        if bundle is None:
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED,
                f"设备 {device_id} 配对时未公布边缘密钥：无法验证封缄帧的签发者",
            )
        identity, _dh = bundle
        inner = open_content_frame(
            frame,
            ring=self.ring,
            direction=DIRECTION_TO_DESKTOP,
            now=float(self._clock()),
            peer_identity=identity,
        )
        self._assert_route_agrees(frame, inner, device_id)
        return inner

    @staticmethod
    def _assert_route_agrees(frame: dict[str, Any], inner: dict[str, Any], device_id: str) -> None:
        """The routing block and the sealed payload must agree, or the frame is refused.

        Both copies are authenticated (the block is inside the AAD, the payload inside the tag), so
        this is not a second gate but a consistency check: it makes "route one device's ciphertext
        to another" impossible even for a sender that meant it.
        """
        if str(inner.get("device_id") or "") != device_id:
            raise SealedRefused(
                CODE_EDGE_UNAUTHENTICATED, "路由块的 device_id 与密文载荷内的不一致"
            )
        for name in ("item_id", "revision", "client_nonce", "device_token"):
            if name not in frame:
                continue
            if inner.get(name) != frame.get(name):
                raise SealedRefused(
                    CODE_EDGE_UNAUTHENTICATED, f"路由块的 {name} 与密文载荷内的不一致"
                )

    # -- reads -------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """The public read surface: mode, suite, fingerprint, windows. Never key material."""
        view: dict[str, Any] = {
            "edge_mode": self._mode,
            "suite": crypto.suite_identifier(),
            "crypto_available": crypto.available(),
            "window_seconds": self._window,
            "queue_ttl_seconds": self._queue_ttl,
            "last_refusal": self.last_refusal,
        }
        if self.enabled:
            view["ring"] = self.ring.public_document()
        return view

    def rotate(self, *, window_seconds: Optional[float] = None) -> str:
        """Rotate the epoch keys; returns the new primary's id. A no-op in plain mode."""
        if not self.enabled:
            return ""
        return self.ring.rotate(window_seconds=window_seconds).epoch

    def retire(self, epoch: str) -> bool:
        """Close one epoch's window early."""
        if not self.enabled:
            return False
        return self.ring.retire(epoch)

    # -- mobile companion interop (pairing, welcome, receipts, provenance, handoff) --

    @property
    def task_provenance(self) -> TaskJudgmentIsolationRegistry:
        """Dispatch-time task judgment snapshot registry (mid-task isolation)."""
        return self._task_provenance

    @property
    def handoffs(self) -> MaterialHandoffTracker:
        """Structured material-handoff tracker (monotonic revisions, zero stale attachments)."""
        return self._handoffs

    def build_pairing_invite(
        self,
        *,
        relay_url: str,
        account_id: str,
        pairing_id: str,
        code: str,
        expires_at: str = "",
        expires_in: Optional[int] = None,
        desktop_url: str = "",
        desktop_tls_spki_sha256: str = "",
        lan_listener: Any = None,
    ) -> PairingInviteBundle:
        """Bundle all 4 pairing fields plus ``desktop_fingerprint`` (and optional pinned LAN HTTPS) for invite/QR copy."""
        if lan_listener is not None and not (desktop_url and desktop_tls_spki_sha256):
            listener_url = str(getattr(lan_listener, "base_url", "") or "").strip()
            listener_spki = str(
                getattr(lan_listener, "desktop_tls_spki_sha256", "")
                or getattr(lan_listener, "tls_spki_sha256", "")
                or ""
            ).strip()
            if listener_url and listener_spki:
                desktop_url = desktop_url or listener_url
                desktop_tls_spki_sha256 = desktop_tls_spki_sha256 or listener_spki
        return build_pairing_invite_bundle(
            relay_url=relay_url,
            account_id=account_id,
            pairing_id=pairing_id,
            code=code,
            desktop_fingerprint=self.fingerprint(),
            expires_at=expires_at,
            expires_in=expires_in,
            desktop_url=desktop_url,
            desktop_tls_spki_sha256=desktop_tls_spki_sha256,
            require_fingerprint=self.enabled,
        )

    def build_welcome_identity_frame(
        self,
        device_id: str,
        *,
        pairing_id: str,
        account_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """Build a signed, HPKE-sealed welcome/identity frame for a newly approved mobile device.

        Immediately announces the desktop's Ed25519 identity (``kds``), active
        X25519 epoch (``kdh`` / ``epoch`` / ``epoch_until``), and binding
        signature (``ksig``) so the mobile companion pins desktop identity upon
        pairing approval instead of waiting for a desktop question.
        """
        if not self.enabled:
            self.last_refusal = "edge_plain_mode: welcome identity frame requires sealed mode"
            return None
        primary = self.ring.primary
        epoch_until = int(primary.retire_at or (self.ring.now() + self.ring.window_seconds))
        inner = build_welcome_identity_inner(
            device_id=device_id,
            pairing_id=pairing_id,
            desktop_fingerprint=self.fingerprint(),
            epoch=primary.epoch,
            epoch_until=epoch_until,
            account_id=account_id,
        )
        return self.seal_content(inner, device_id)

    async def push_welcome_identity_frame(
        self,
        device_id: str,
        *,
        pairing_id: str,
        send_frame: Callable[[dict[str, Any]], Any],
        account_id: str = "",
    ) -> dict[str, Any]:
        """Proactively build and push the signed welcome/identity frame upon pairing approval."""
        frame = self.build_welcome_identity_frame(
            device_id, pairing_id=pairing_id, account_id=account_id
        )
        if frame is None or not is_sealed(frame):
            return {
                "ok": False,
                "status": "unavailable",
                "reason": self.last_refusal or "welcome identity frame unavailable",
                "device_id": str(device_id or ""),
                "pairing_id": str(pairing_id or ""),
                "frame": None,
            }
        sent_result = send_frame(frame)
        if inspect.isawaitable(sent_result):
            sent_result = await sent_result
        delivered = bool(sent_result) if isinstance(sent_result, bool) else True
        return {
            "ok": delivered,
            "status": "sent" if delivered else "pending",
            "device_id": str(device_id or ""),
            "pairing_id": str(pairing_id or ""),
            "desktop_fingerprint": self.fingerprint(),
            "epoch": str(frame.get("epoch") or ""),
            "frame": frame,
        }

    def issue_ask_user_receipt(
        self,
        *,
        question_id: str,
        revision: int,
        session_id: str,
        client_request_id: str,
        outcome: str,
        consumed_at: str = "",
    ) -> AskUserConsumptionReceipt:
        """Sign an ``ask_user`` consumption receipt with this desktop's Ed25519 identity."""
        if not self.enabled:
            raise EdgeKeyError(
                "edge_sealed_required",
                "signed ask_user consumption receipts require sealed edge mode",
            )
        return sign_ask_user_receipt(
            identity_ikm=self.ring.identity_private_ikm(),
            question_id=question_id,
            revision=revision,
            session_id=session_id,
            client_request_id=client_request_id,
            outcome=outcome,
            consumed_at=consumed_at,
        )

    def verify_ask_user_receipt(
        self, receipt: Mapping[str, Any] | AskUserConsumptionReceipt
    ) -> tuple[bool, str, str]:
        """Verify an ``ask_user`` consumption receipt against this desktop's identity."""
        if not self.enabled:
            return False, "edge_sealed_required", "sealed mode is not enabled"
        return verify_ask_user_receipt(
            receipt,
            expected_identity_public=self.ring.identity_public,
            expected_fingerprint=self.fingerprint(),
        )

    def freeze_task_judgment(
        self,
        task_id: str,
        *,
        session_id: str,
        phone_selection: Optional[Mapping[str, Any]] = None,
        workspace_active: Optional[Mapping[str, Any]] = None,
        frozen_at: str = "",
    ) -> FrozenTaskJudgmentSnapshot:
        """Freeze a task's judgment provenance at mobile dispatch (isolated from mid-task switches)."""
        return self._task_provenance.freeze_at_dispatch(
            task_id,
            session_id=session_id,
            phone_selection=phone_selection,
            workspace_active=workspace_active,
            frozen_at=frozen_at,
        )

    def seal_task_completion_frame(
        self,
        frame: Mapping[str, Any],
        device_id: str,
        *,
        task_id: str = "",
        provenance: Optional[TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any]] = None,
        current_workspace_active: Optional[Mapping[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        """Attach structured non-legacy ``judgment_provenance`` and seal a completion frame."""
        resolved: TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any]
        if provenance is not None:
            resolved = provenance
        elif task_id:
            resolved = self._task_provenance.resolve_for_task(
                task_id, current_workspace_active=current_workspace_active
            )
        else:
            resolved = build_judgment_provenance(workspace_active=current_workspace_active)
        enriched = attach_provenance_to_relay_completion(frame, resolved)
        return self.seal_content(enriched, device_id)

    def enrich_direct_body_response(
        self,
        response_payload: Mapping[str, Any],
        *,
        task_id: str = "",
        provenance: Optional[TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any]] = None,
        current_workspace_active: Optional[Mapping[str, Any]] = None,
        include_judgment_compat: bool = False,
    ) -> dict[str, Any]:
        """Attach structured non-legacy ``judgment_provenance`` to a direct-body response."""
        resolved: TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any]
        if provenance is not None:
            resolved = provenance
        elif task_id:
            frozen = self._task_provenance.get(task_id)
            resolved = (
                frozen
                if frozen is not None
                else build_judgment_provenance(workspace_active=current_workspace_active)
            )
        else:
            resolved = build_judgment_provenance(workspace_active=current_workspace_active)
        return attach_provenance_to_direct_body(
            response_payload,
            resolved,
            include_judgment_compat=include_judgment_compat,
        )

    def accept_material_handoff(
        self,
        raw: MaterialHandoffEnvelope | Mapping[str, Any],
        *,
        conversation_attachments: Optional[Iterable[str]] = None,
    ) -> dict[str, Any]:
        """Validate and reconcile a structured material handoff without retaining superseded sources."""
        return self._handoffs.accept(
            raw, conversation_attachments=conversation_attachments
        )

    def open_material_handoff(
        self,
        frame: Any,
        *,
        conversation_attachments: Optional[Iterable[str]] = None,
    ) -> dict[str, Any]:
        """Open a sealed mobile frame containing a structured material handoff and reconcile it."""
        inner = self.open_inbound(frame)
        if inner is None:
            inner = frame if isinstance(frame, dict) else None
        if not isinstance(inner, dict):
            raise SealedRefused("malformed_frame", "material handoff frame must be a JSON object")
        raw_handoff = inner.get("material_handoff")
        if raw_handoff is None and isinstance(inner.get("resolution"), str):
            import json as _json

            try:
                parsed_res = _json.loads(inner["resolution"])
            except ValueError:
                parsed_res = None
            if isinstance(parsed_res, dict) and isinstance(parsed_res.get("material_handoff"), dict):
                raw_handoff = parsed_res["material_handoff"]
        if not isinstance(raw_handoff, Mapping):
            raise SealedRefused("malformed_frame", "frame does not carry a material_handoff payload")
        envelope = parse_material_handoff(raw_handoff)
        return self.accept_material_handoff(
            envelope, conversation_attachments=conversation_attachments
        )


__all__ = [
    "CODE_EDGE_KEY_RETIRED",
    "CODE_EDGE_PEER_KEY_MISSING",
    "CODE_EDGE_UNAUTHENTICATED",
    "DEFAULT_QUEUE_TTL_SECONDS",
    "EDGE_BUNDLE_PREFIX",
    "EDGE_MODE_SEALED",
    "EdgeService",
    "decode_bundle",
    "encode_bundle",
    "sealed_enabled",
]
