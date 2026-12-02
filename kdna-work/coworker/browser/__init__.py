"""17e 共享浏览器会话 —— **人与 agent 用同一个浏览器面**（引擎侧）。

这一层要回答的问题只有一个：agent 在浏览器里干活的时候，人**看得见**、能**接管**、
能**交还**；而不是"agent 偷偷开一个你看不到的浏览器"。

两个模块：

* :mod:`coworker.browser.cdp` —— 真浏览器的 CDP 驱动（一个浏览器进程，两个客户端可同时
  附到**同一个 target**）。
* :mod:`coworker.browser.session` —— 人在回路的状态机（``agent-driving`` /
  ``human-driving`` / ``paused`` / ``closed``）、事件流（形状与 B4 项目事件流一致）、
  以及**每一个出网/动作都要过的既有权限漏斗**。

边界：本包**不新造工具名**，也不新造权限规则。"打开新地址"用的就是既有的
``browser_open_url``（``risk.py`` 里的 ``egress``），"会改变外部世界的操作"用的就是既有的
``browser_click`` / ``browser_type`` / ``browser_select`` / ``browser_upload_file``
（连接器登记表里的 ``write`` → 需批准）。副作用在**既有漏斗**里判，本包只负责"不许绕过"。
"""

from .cdp import (
    BROWSER_UNAVAILABLE,
    CdpConnection,
    CdpError,
    Chromium,
    PageSession,
    find_chromium,
    launch_shared_browser,
)
from .session import (
    INTENT_POLICY,
    IntentPolicy,
    BrowserEventKind,
    BrowserSessionError,
    SessionEvent,
    SessionRefusal,
    SessionState,
    SharedBrowserSession,
    event_shape_matches_project_stream,
)

__all__ = [
    "BROWSER_UNAVAILABLE",
    "BrowserEventKind",
    "BrowserSessionError",
    "CdpConnection",
    "CdpError",
    "Chromium",
    "INTENT_POLICY",
    "IntentPolicy",
    "PageSession",
    "SessionEvent",
    "SessionRefusal",
    "SessionState",
    "SharedBrowserSession",
    "event_shape_matches_project_stream",
    "find_chromium",
    "launch_shared_browser",
]
