"""Actual artifact commit versus account/stop revocation; no provider or write stub."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import os
import tempfile
import threading

import pytest

from test_assistant_project_admission import admit
from test_assistant_project_execution import project, start
from test_assistant_runtime import setup


def revoke(s):
    s.current['user_id'] = 'account-b'
    s.manager.assistant_access.refresh()
    s.current['user_id'] = 'account-a'
    s.ctx = s.manager.assistant_access.context_for('account-a')


def concurrent(action):
    errors = []
    def run():
        try:
            action()
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    thread.join(3)
    assert not thread.is_alive(), 'content preparation held the account lock'
    assert not errors, errors


@pytest.mark.parametrize('revoked', [False, True])
def test_actual_artifact_method_rechecks_original_permit(setup, monkeypatch, revoked):
    s = setup
    admitted = admit(s)
    original = s.manager._write_project_task_artifact
    def at_entry(*args, **kwargs):
        if revoked:
            concurrent(lambda: revoke(s))
        return original(*args, **kwargs)
    monkeypatch.setattr(s.manager, '_write_project_task_artifact', at_entry)
    async def run():
        return await start(s, admitted)
    result = asyncio.run(run())
    p = project(s, admitted)
    outputs = list((Path(p.workspace) / '.project-artifacts' / p.id).glob('*.md'))
    assert s.provider.calls == 1 and not s.hub.frames
    assert not s.manager._engines and not s.manager.assistant_project_runtime.jobs
    if revoked:
        assert not result['ok'] and not outputs and not p.artifacts
        assert p.tasks[0].status == p.tasks[0].runs[0]['status'] == 'interrupted'
    else:
        assert result['ok'] and len(outputs) == len(p.artifacts) == 1
        assert p.tasks[0].status == 'reported'


@pytest.mark.parametrize('boundary', ['staged-account', 'staged-stop', 'published-account', 'link-failure'])
def test_staging_and_atomic_publication_order_preserves_existing_files(setup, monkeypatch, boundary):
    s = setup
    admitted = admit(s)
    p = project(s, admitted)
    out_dir = Path(p.workspace) / '.project-artifacts' / p.id
    out_dir.mkdir(parents=True)
    old = out_dir / (admitted['task_id'] + '-v1.md')
    old.write_bytes(b'previous legitimate result, never delete or overwrite')
    old_bytes = old.read_bytes()
    runtime = s.manager.assistant_project_runtime
    if boundary.startswith('staged-'):
        original_mkstemp = tempfile.mkstemp
        original_fsync = os.fsync
        staged_fd = []
        def mkstemp(*args, **kwargs):
            fd, name = original_mkstemp(*args, **kwargs)
            if kwargs.get('prefix') == '.task-result-':
                staged_fd.append(fd)
            return fd, name
        def fsync(fd):
            original_fsync(fd)
            if staged_fd and fd == staged_fd[-1]:
                staged_fd.clear()
                # The original entry check already passed, and the complete file
                # was fsynced. Revocation must still finish without waiting for IO.
                assert len(list(out_dir.glob('.task-result-*.tmp'))) == 1
                assert list(out_dir.glob('*.md')) == [old]
                if boundary == 'staged-account':
                    concurrent(lambda: revoke(s))
                else:
                    concurrent(lambda: runtime.interrupt(runtime.jobs[p.id]))
        monkeypatch.setattr(tempfile, 'mkstemp', mkstemp)
        monkeypatch.setattr(os, 'fsync', fsync)
    elif boundary == 'published-account':
        original_publication = runtime.publication
        @contextmanager
        def publication(run):
            with original_publication(run):
                yield
            # This runs after the real atomic link and after its short lock scope.
            # Revocation does not authorize removing an already published result.
            assert len(list(out_dir.glob('*.md'))) == 2
            concurrent(lambda: revoke(s))
        monkeypatch.setattr(runtime, 'publication', publication)
    else:
        original_link = os.link
        def link(source, target, *args, **kwargs):
            if Path(source).name.startswith('.task-result-'):
                raise PermissionError('synthetic publication denial')
            return original_link(source, target, *args, **kwargs)
        monkeypatch.setattr(os, 'link', link)
    async def run():
        return await start(s, admitted)
    result = asyncio.run(run())
    p = project(s, admitted)
    assert not result['ok'] and p.tasks[0].status == 'interrupted'
    assert not p.artifacts and old.read_bytes() == old_bytes
    assert not list(out_dir.glob('.task-result-*.tmp'))
    outputs = list(out_dir.glob('*.md'))
    if boundary == 'published-account':
        assert len(outputs) == 2
        new = out_dir / (admitted['task_id'] + '-v2.md')
        assert new.read_text() == 'deterministic completed result'
    else:
        assert outputs == [old]
    assert s.provider.calls == 1 and not s.hub.frames
    assert not s.manager._engines and not runtime.jobs
