"""WF-42 后半：监听器归属判断**只有一份**（旧形状下本测试必红）。

读于 `ba3e55f4`：这份判断当时是**两份**——共享的
`coworker/tools/preview_runner.py:40 listener_owned_by`（lsof 在 `:51`、进程组比较在 `:56`）
与 `coworker/tools/project_preview.py:90 _owned_listener`（同名调用在 `:93`、同名比较在 `:97`）。
两份一旦有一边漂移（只在一处去掉 `env`、或把 `all()` 写成 `any()`），**仓库里没有任何门会发现**，
而后果是"我确认这个端口是我的"在项目路径与会话路径上给出**不同答案**。

本测试钉住的形状：项目路径不再自带副本，而是走同一个函数对象。
"""
from __future__ import annotations

import inspect

from coworker.tools import preview_runner, project_preview


def test_the_project_path_uses_the_one_shared_judgement():
    assert project_preview.listener_owned_by is preview_runner.listener_owned_by, (
        "项目路径必须用共享实现，而不是自带副本（旧形状：本断言红）"
    )
    assert "iTCP:" not in inspect.getsource(project_preview), (
        "project_preview 里不许再有自己的 lsof 调用（旧形状：本断言红）"
    )


def test_the_project_path_delegates_its_verdict(monkeypatch):
    """把共享那份换成哨兵：项目路径必须跟着变——它自己不留副本。"""
    monkeypatch.setattr(project_preview, "listener_owned_by", lambda proc, port: "SENTINEL")

    class _Proc:
        pid = 4242

        def poll(self):
            return None

    preview = project_preview.ProjectPreview.__new__(project_preview.ProjectPreview)
    preview.proc, preview.port = _Proc(), 4321
    assert preview._owned_listener() == "SENTINEL"
