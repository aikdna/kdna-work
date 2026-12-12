"""B1c — first-run "run locally" REST surface.

One guided path from a fresh install to "judgment is working", entirely on the
user's machine:

    detect Ollama  ->  (guide install if absent)  ->  pull a recommended model
    (digest-pinned)  ->  apply the measured parameter profile  ->  activate the
    official sample judgment package  ->  run one visible judgment demo turn.

The recommendation list, the pinned digests and the parameter profile come from
``coworker.tools.ollama_setup`` (B1 J-Bench measurement — see that module's
docstring for the evidence coordinates). Mounted via a single
``register_local_setup_routes(app, manager)`` call, same pattern as the KDNA
routes, so the upstream diff stays one line.
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Optional

from ..kdna_injection import active_capsule_block
from .. import usage as _usage
from ..tools import ollama_setup as _setup
from ..tools import local_tier as _tier
from ..tools.kdna_activation import KdnaActivationStore
from .kdna_routes import install_sample_to

# The one question the demo turn asks. The sample asset's first axiom is the
# PRIVATE choice "事实准确性优先于表达流畅性" — a model without the injected
# capsule cannot know which side this judgment picks, so the answer visibly
# proves the injection is at work (the 耻辱柱 rule: the probe must be asymmetric).
_DEMO_PROMPT = (
    "评审一篇内容时，如果事实准确性和表达流畅性发生冲突，你的判断标准选哪一边？"
    "请用一两句话直接回答，并说明依据。"
)

#: 17q — the smoke question. Unlike the demo above it needs **no** judgment asset, because
#: "the local tier works at all" and "KDNA injection works" are two different claims and a
#: user who only wants the first should not have to activate anything (decision R9 keeps
#: KDNA contact parked; the local tier must stand on its own).
_SMOKE_PROMPT = "用一句话说明你现在能做什么。"


def register_local_setup_routes(app, manager) -> None:
    """Attach the local-run setup endpoints (called once from create_app)."""

    _pull = _setup.PullManager()
    _activation_stores: dict[str, KdnaActivationStore] = {}

    def _ws() -> Optional[str]:
        return manager.current_workspace

    def _base_url() -> str:
        profile = manager.secrets.get("provider:ollama") or {}
        return _setup.normalize_base_url(profile.get("base_url"))

    def _activation() -> Optional[KdnaActivationStore]:
        ws = _ws()
        if not ws:
            return None
        store = _activation_stores.get(ws)
        if store is None:
            store = KdnaActivationStore(ws)
            _activation_stores[ws] = store
        return store

    # ------------------------------------------------------------------ #
    # GET /v1/local-setup/status — one snapshot for the whole setup UI
    # ------------------------------------------------------------------ #
    @app.get("/v1/local-setup/status")
    def local_setup_status() -> dict[str, Any]:
        base = _base_url()
        snap = _setup.detect(base)
        installed = {m["name"]: m for m in snap["models"]}
        recommended = []
        for rec in _setup.RECOMMENDED_MODELS:
            live = installed.get(rec["name"]) or {}
            recommended.append(
                {
                    **{
                        k: rec[k]
                        for k in (
                            "name",
                            "role",
                            "label_zh",
                            "label_en",
                            "size_gb",
                            "manifest_digest",
                            "verdict",
                        )
                    },
                    "installed": rec["name"] in installed,
                    "digest": live.get("digest"),
                    "digest_match": live.get("digest_match"),
                }
            )
        store = _activation()
        activation = store.status() if store else {"ok": False, "error": "no workspace"}
        # 17q — the machine itself, the tier table, and the verdict. Every reading carries
        # the command it came from (see `local_tier.probe_hardware`), so "16 GB / 40 GB
        # free" in the UI is checkable with `sysctl -n hw.memsize` and `df -k`.
        capability = _tier.summary_for_ui()
        return {
            "ok": True,
            **snap,
            "recommended": recommended,
            "param_profile": _setup.PARAM_PROFILE,
            "param_profile_source": _setup.PARAM_PROFILE_SOURCE,
            "activation": activation,
            "default_model": manager.model,
            "hardware": capability["hardware"],
            "tiers": capability["tiers"],
            "recommendation": capability["recommendation"],
            "floors": capability["floors"],
        }

    # ------------------------------------------------------------------ #
    # GET /v1/local-setup/provenance?model=… — license / quantization / live digest
    # ------------------------------------------------------------------ #
    @app.get("/v1/local-setup/provenance")
    def local_setup_provenance(model: str = "", fetch: int = 1) -> dict[str, Any]:
        """What is about to be installed, read from the registry itself.

        The GUI shows the license name and the source link, and the `verified` flag says
        whether those bytes were actually read back from the registry in this call.
        """
        if not model:
            return {"ok": False, "error": "missing 'model' query"}
        if _setup.recommended_model(model) is None:
            return {"ok": False, "error": f"model not on the recommended list: {model}"}
        return {"ok": True, **_setup.provenance(model, fetch=bool(fetch))}

    # ------------------------------------------------------------------ #
    # POST /v1/local-setup/pull — start a digest-pinned pull (recommended list only)
    # ------------------------------------------------------------------ #
    @app.post("/v1/local-setup/pull")
    def local_setup_pull(body: dict[str, Any]) -> dict[str, Any]:
        model = (body or {}).get("model", "")
        if not _setup.server_alive(_base_url()):
            return {"ok": False, "error": "Ollama server not reachable"}
        # 17q — the honest gate, before a single byte moves: if this machine cannot hold
        # the model (RAM floor or the disk headroom), refuse with the named reason and the
        # next step instead of starting a download that ends in a full disk. An already
        # installed model is not re-graded — it is sitting there, working.
        installed = {m["name"] for m in _setup.list_installed(_base_url())}
        gate = _setup.pull_preflight(model, installed=model in installed)
        if not gate["ok"]:
            return {
                "ok": False,
                "started": False,
                "code": gate["code"],
                "error": gate["detail"],
                "next_step": gate["next_step"],
                "fit": gate["verdict"],
            }
        _pull.set_base_url(_base_url())
        return _pull.start(model)

    # ------------------------------------------------------------------ #
    # POST /v1/local-setup/delete — one click, and the disk comes back
    # ------------------------------------------------------------------ #
    @app.post("/v1/local-setup/delete")
    def local_setup_delete(body: dict[str, Any]) -> dict[str, Any]:
        model = (body or {}).get("model", "")
        if not model:
            return {"ok": False, "error": "missing 'model'"}
        if _setup.recommended_model(model) is None:
            return {"ok": False, "error": f"model not on the recommended list: {model}"}
        result = _setup.delete_model(model, base_url=_base_url())
        if not result.get("ok"):
            return {"ok": False, "error": result.get("detail") or result.get("code"), **result}
        # A deleted model must not stay selected: drop it from the selectable list, and
        # re-point the default at another local model only when one is still installed.
        try:
            manager.remove_model(f"ollama:{model}")  # type: ignore[attr-defined]
        except Exception:
            pass
        return {"ok": True, **result}

    # ------------------------------------------------------------------ #
    # POST /v1/local-setup/smoke — "it works": one sentence, real numbers, no KDNA needed
    # ------------------------------------------------------------------ #
    @app.post("/v1/local-setup/smoke")
    def local_setup_smoke(body: dict[str, Any]) -> dict[str, Any]:
        model = (body or {}).get("model") or ""
        bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
        if not bare or _setup.recommended_model(bare) is None:
            bare = ""
            if (manager.model or "").startswith("ollama:"):
                bare = manager.model.split(":", 1)[1]
            if not bare:
                for m in _setup.list_installed(_base_url()):
                    if m.get("recommended"):
                        bare = m["name"]
                        break
        if not bare:
            return {"ok": False, "error": "no local model installed yet"}
        provider = getattr(manager, "provider", None)
        if provider is None:  # pragma: no cover — the manager always builds one
            return {"ok": False, "error": "no provider configured"}
        # Metered through the same chokepoint as every other engine call (阶段 0② · P0-2):
        # the smoke turn is a real model call and must land on the ledger like any other.
        import time as _time

        started = _time.monotonic()
        try:
            with _usage.scope(purpose=_usage.PURPOSE_LOCAL_SETUP, scope=str(_ws() or "")):
                turn = provider.complete(
                    model=f"ollama:{bare}",
                    messages=[{"role": "user", "content": _SMOKE_PROMPT}],
                )
        except Exception as exc:
            return {"ok": False, "error": f"smoke turn failed: {exc}"}
        elapsed_ms = int((_time.monotonic() - started) * 1000)
        usage = getattr(turn, "usage", None)
        # `TokenUsage` normalizes every provider to `input` / `output` (base.py) — `output`
        # is the completion side, i.e. what the tokens/s number is about. Never guessed:
        # absent usage stays absent.
        completion_tokens = getattr(usage, "output", None) if usage else None
        return {
            "ok": True,
            "model": f"ollama:{bare}",
            "prompt": _SMOKE_PROMPT,
            "reply": turn.text or "",
            "latency_ms": elapsed_ms,
            "completion_tokens": completion_tokens,
            "tokens_per_s": (
                round(completion_tokens / (elapsed_ms / 1000), 1)
                if completion_tokens and elapsed_ms
                else None
            ),
            "usage_reported": usage is not None,
            "param_profile": _setup.PARAM_PROFILE,
        }

    # ------------------------------------------------------------------ #
    # GET /v1/local-setup/pull/progress?model=… — pollable pull state
    # ------------------------------------------------------------------ #
    @app.get("/v1/local-setup/pull/progress")
    def local_setup_pull_progress(model: str = "") -> dict[str, Any]:
        if not model:
            return {"ok": False, "error": "missing 'model' query"}
        return {"ok": True, **_pull.status(model)}

    # ------------------------------------------------------------------ #
    # POST /v1/local-setup/finish — wire the model + activate the official pack
    #   body: {model, confirmed: true}
    #   `confirmed` MUST be true — activation is never silent (KDNA contract).
    # ------------------------------------------------------------------ #
    @app.post("/v1/local-setup/finish")
    def local_setup_finish(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        model = body.get("model", "")
        rec = _setup.recommended_model(model)
        if rec is None:
            return {"ok": False, "error": f"model not on the recommended list: {model}"}
        if not bool(body.get("confirmed")):
            return {"ok": False, "error": "finish requires explicit confirmed:true"}
        ws = _ws()
        if not ws:
            return {"ok": False, "error": "no workspace configured"}
        base = _base_url()
        if not _setup.server_alive(base):
            return {"ok": False, "error": "Ollama server not reachable"}
        installed = {m["name"]: m for m in _setup.list_installed(base)}
        if model not in installed:
            return {"ok": False, "error": f"model not installed yet: {model}"}

        # 17q — the digest gate runs BEFORE any side effect. A pull whose bytes do not match
        # the measured digest must not become the default model, must not activate a judgment
        # pack, and must not write a receipt: the parameter profile, the size estimate and the
        # J-Bench verdict were all measured on the pinned bytes, so accepting different bytes
        # silently would turn "we measured this" into "we measured something". The caller lifts
        # it by naming the acknowledgment, and that fact lands in the receipt.
        # (Measured: an earlier draft had this check beside the receipt — i.e. after the model
        # had already been made default and the pack activated. The e2e that asserts "a
        # mismatched model must not become the default" is what caught it.)
        if installed[model].get("digest_match") is False and not bool(
            body.get("accept_digest_mismatch")
        ):
            digest = installed[model].get("digest")
            return {
                "ok": False,
                "code": "digest_mismatch",
                "error": (
                    "the pulled bytes do not match the measured digest "
                    f"({digest} vs {rec['manifest_digest']}) — upstream may have re-tagged "
                    "the model"
                ),
                "digest": digest,
                "pinned_digest": rec["manifest_digest"],
                "next_step": (
                    "重新拉取，或显式确认接受未测量的版本（accept_digest_mismatch: true）——"
                    "接受后会在回执里具名记录。"
                ),
            }

        # 1. persist the provider profile + rebuild any cached client
        profile = dict(manager.secrets.get("provider:ollama") or {})
        profile["base_url"] = base
        manager.secrets.put("provider:ollama", profile)
        try:
            manager.provider.invalidate("ollama")
        except Exception:
            pass

        # 2. make the local model the selectable + default model
        manager.add_model(f"ollama:{model}")
        manager.set_default_model(f"ollama:{model}")

        # 3. install + activate the official sample judgment package
        sample = install_sample_to(ws)
        if not sample.get("ok"):
            return sample
        store = _activation()
        assert store is not None
        activated = store.activate(sample["path"], confirmed=True)
        if not activated.get("ok"):
            return activated
        record = activated["activation"]

        # 4. evidence receipt — reproducible record of what was wired
        digest = installed[model].get("digest")
        receipt = {
            "finished_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "model": model,
            "model_digest": digest,
            "digest_match": installed[model].get("digest_match"),
            "digest_mismatch_accepted": bool(body.get("accept_digest_mismatch")),
            "param_profile": _setup.PARAM_PROFILE,
            "param_profile_source": _setup.PARAM_PROFILE_SOURCE,
            "asset": sample["path"],
            "asset_id": record.get("asset_id"),
        }
        try:
            receipt_dir = Path(ws) / ".coworker"
            receipt_dir.mkdir(parents=True, exist_ok=True)
            (receipt_dir / "local-setup-receipt.json").write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass  # the receipt is evidence sugar — never fail the flow over it

        return {
            "ok": True,
            "model": f"ollama:{model}",
            "asset": sample["path"],
            "activation": record,
            "receipt": receipt,
        }

    # ------------------------------------------------------------------ #
    # POST /v1/local-setup/demo — one visible "judgment is working" turn
    #   Runs the active capsule (compact small-tier rendering) + the asymmetric
    #   demo question against the local model with the measured param profile.
    # ------------------------------------------------------------------ #
    @app.post("/v1/local-setup/demo")
    def local_setup_demo(body: dict[str, Any]) -> dict[str, Any]:
        ws = _ws()
        if not ws:
            return {"ok": False, "error": "no workspace configured"}
        import inspect

        sig = inspect.signature(active_capsule_block)
        accepts_query = "query" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        block = (
            active_capsule_block(ws, compact=True, query=_DEMO_PROMPT)
            if accepts_query
            else active_capsule_block(ws, compact=True)
        )
        if not block:
            return {"ok": False, "error": "no active judgment asset — finish setup first"}
        model = (body or {}).get("model") or ""
        # Never send a non-local model to Ollama (a stale pre-setup default like
        # `gpt-5.6-sol` 404s there): fall back to the model finish actually wired
        # (the receipt), then to the manager default when that is a local model.
        _bare_check = model.split(":", 1)[1] if model.startswith("ollama:") else model
        if not (model.startswith("ollama:") or _setup.recommended_model(_bare_check)):
            model = ""
            try:
                receipt = json.loads(
                    (Path(ws) / ".coworker" / "local-setup-receipt.json").read_text(
                        encoding="utf-8"
                    )
                )
                if isinstance(receipt.get("model"), str):
                    model = f"ollama:{receipt['model']}"
            except Exception:
                pass
            if not model and (manager.model or "").startswith("ollama:"):
                model = manager.model
        bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
        if not bare:
            return {"ok": False, "error": "no local model selected"}
        messages = [
            {"role": "system", "content": block},
            {"role": "user", "content": _DEMO_PROMPT},
        ]
        # Metering (阶段 0② · audit fix 2026-09-19 P0-2): this endpoint used to build its own
        # `OllamaProvider` and call `complete()` directly, so the demo spent real local-model
        # tokens off the ledger (probe measured +0 rows while the same call through the router
        # measured +1). It now goes through the manager's provider — the single metered
        # chokepoint every engine, title call, compaction and subagent already uses. The
        # router builds the same native `ollama` client from the `provider:ollama` profile
        # (`base_url` included) and strips the `ollama:` prefix, so the measured B1 parameter
        # profile is unchanged; only the accounting is.
        provider = getattr(manager, "provider", None)
        if provider is None:  # pragma: no cover — the manager always builds one
            return {"ok": False, "error": "no provider configured"}
        try:
            with _usage.scope(purpose=_usage.PURPOSE_LOCAL_SETUP, scope=str(ws)):
                turn = provider.complete(model=f"ollama:{bare}", messages=messages)
        except Exception as exc:
            return {"ok": False, "error": f"demo turn failed: {exc}"}
        return {
            "ok": True,
            "model": model,
            "prompt": _DEMO_PROMPT,
            "reply": turn.text or "",
            "injection": {
                "rendering": "compact",
                "chars": len(block),
            },
            "param_profile": _setup.PARAM_PROFILE,
        }
