"""Ephemeral desktop authority for one selected judgment on a companion task."""

from __future__ import annotations

import time
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..devices import Device
from ..providers import ProviderClient, ProviderRouter
from ..task_judgment import KdnaTaskBindingError, resolve_target_model
from ..tasks import TASK_SOURCE_MOBILE, TaskRecord

AUTHORIZATION_LIFETIME = 300


def has_mobile_judgment_authorization(task: TaskRecord) -> bool:
    return task.source == TASK_SOURCE_MOBILE and bool((task.judgment_binding or {}).get("protected_authorization"))


def workspace_identity(workspace: str) -> tuple[int, int]:
    folder = Path(workspace)
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("the authorized workspace is no longer available")
    stat = folder.stat()
    return stat.st_dev, stat.st_ino


class MobileJudgmentProvider(ProviderClient):
    """Restrict the authorized live prompt to the model named in its receipt."""

    def __init__(self, provider: ProviderClient, target_provider: str, target_model: str) -> None:
        self._provider = provider
        self._target = target_provider, target_model
        self._router = isinstance(provider, ProviderRouter)

    def _request(self, model: str, settings: dict[str, Any]) -> str:
        if resolve_target_model(model, default_provider=getattr(self._provider, "_default", "openai")) != self._target:
            raise KdnaTaskBindingError("KDNA_TASK_PROTECTED_TARGET_MISMATCH", "The authorized model changed.")
        if self._router:
            settings["allow_fallback"] = False
            settings["cache_prompt"] = False
            return ":".join(self._target)
        return model

    def capabilities(self, model: str):
        return self._provider.capabilities(model)

    def complete(self, *, model: str, messages, tools=None, **settings):
        return self._provider.complete(model=self._request(model, settings), messages=messages, tools=tools, **settings)

    def stream(self, *, model: str, messages, tools=None, **settings):
        return self._provider.stream(model=self._request(model, settings), messages=messages, tools=tools, **settings)


@dataclass(frozen=True)
class MobileJudgmentAuthorization:
    permit_id: str
    device: Device
    text: str
    workspace: str
    workspace_key: tuple[int, int]
    binding: dict[str, Any]
    account_epoch: object
    expires_at: datetime
    deadline: float
    _prepared: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def issue(
        cls, device: Device, text: str, workspace: str, workspace_key: tuple[int, int],
        binding: dict[str, Any], account_epoch: object, prepared: dict[str, Any],
    ) -> MobileJudgmentAuthorization:
        return cls(
            uuid4().hex, copy(device), text, workspace, workspace_key, binding, account_epoch,
            datetime.now(timezone.utc) + timedelta(seconds=AUTHORIZATION_LIFETIME),
            time.monotonic() + AUTHORIZATION_LIFETIME, prepared,
        )

    def is_expired(self) -> bool:
        return time.monotonic() >= self.deadline

    def discard(self) -> None:
        self._prepared.clear()

    def take_context(self) -> dict[str, Any]:
        context = self._prepared.copy()
        self.discard()
        return context

    def view(self) -> dict[str, Any]:
        selection = self.binding["selection"]
        authorization = self.binding["protected_authorization"]
        return {
            "permit_id": self.permit_id,
            "device_id": self.device.device_id,
            "device_name": self.device.display_name,
            "text": self.text,
            "workspace": self.workspace,
            "expires_at": self.expires_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "selection": {**selection, "judgment_ids": list(selection["judgment_ids"])},
            "target_provider": authorization["target_provider"],
            "target_model": authorization["target_model"],
        }
