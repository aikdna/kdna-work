"""A concurrent initial account refresh must not replace an issued naming lease."""
from types import SimpleNamespace
import threading
from unittest.mock import Mock

import pytest

from coworker import account_wall
from coworker.assistant_access import AssistantAccess
from coworker.super_assistant import AssistantIdentityError


@pytest.fixture
def access_state(tmp_path, monkeypatch):
    current = {"signed_in": True, "user_id": "account-a", "region": "overseas"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    manager = SimpleNamespace(data_dir=tmp_path, _engines={})
    return AssistantAccess(manager), current, manager


class InitialRefreshSchedule:
    """Preserve RLock exclusion and pause only after each first read lock exits."""

    def __init__(self):
        self.lock = threading.RLock()
        self.seen = set()
        self.both = threading.Barrier(2)
        self.release_second = threading.Event()

    def __enter__(self):
        self.lock.acquire()
        return self

    def __exit__(self, *unused):
        name = threading.current_thread().name
        initial = name in {"initial-context", "parallel-refresh"} and name not in self.seen
        if initial:
            self.seen.add(name)
        self.lock.release()
        if initial:
            self.both.wait(timeout=2)
            if name == "parallel-refresh":
                assert self.release_second.wait(2)


def test_concurrent_first_refresh_preserves_issued_naming_context(access_state):
    access, _, _ = access_state
    schedule = InitialRefreshSchedule()
    access._lock = schedule
    outputs, errors = {}, []
    first_finished = threading.Event()

    def first():
        try:
            outputs["context"] = access.context_for("account-a")
        except BaseException as error:
            errors.append(error)
        finally:
            first_finished.set()

    def second():
        try:
            outputs["subject"] = access.refresh()
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=first, name="initial-context"),
               threading.Thread(target=second, name="parallel-refresh")]
    for thread in threads:
        thread.start()
    try:
        assert first_finished.wait(2)
        assert not errors
        issued = access.authenticate(outputs["context"])
    finally:
        schedule.release_second.set()
        for thread in threads:
            thread.join(2)
    assert not errors and not any(thread.is_alive() for thread in threads)
    assert outputs["subject"] == "account-a"
    assert access.live(issued)
    assert access.authenticate(outputs["context"]) == issued
    identity = access.store.save(issued.subject, "Account acceptance")
    assert access.store.get(issued.subject) == identity


@pytest.mark.parametrize("action", ["account-switch", "logout", "process-shutdown"])
def test_real_transitions_revoke_old_context_and_notify_outside_lock(access_state, action):
    access, current, manager = access_state
    context = access.context_for("account-a")
    old = access.authenticate(context)
    epoch = access.runtime_epoch
    assistant_engine = SimpleNamespace(assistant_id="named-assistant", request_interrupt=Mock())
    ordinary_engine = SimpleNamespace(assistant_id="", request_interrupt=Mock())
    manager._engines.update(assistant=assistant_engine, ordinary=ordinary_engine)
    notifications = []

    def listener():
        acquired = threading.Event()

        def read_from_another_thread():
            with access._lock:
                acquired.set()

        worker = threading.Thread(target=read_from_another_thread)
        worker.start()
        worker.join(2)
        notifications.append(acquired.is_set())

    access.listen(listener)
    access.refresh()
    assert access.context == context and access.runtime_epoch is epoch
    assert not notifications
    if action == "account-switch":
        current["user_id"] = "account-b"
        access.refresh()
    elif action == "logout":
        current["signed_in"] = False
        access.refresh()
    else:
        access.invalidate(process_shutdown=True)
    assert not access.live(old)
    with pytest.raises(AssistantIdentityError, match="account_context_changed"):
        access.authenticate(context, refresh=False)
    assert access.runtime_epoch is not epoch
    assert access.process_shutdown is (action == "process-shutdown")
    assert notifications == [True]
    assistant_engine.request_interrupt.assert_called_once()
    ordinary_engine.request_interrupt.assert_not_called()
    if action == "account-switch":
        fresh = access.context_for("account-b")
        assert access.authenticate(fresh).subject == "account-b"
        assert fresh != context
    else:
        assert access.subject == access.context == ""
