"""W30 — 内建订阅者（builtin subscribers）。

这一个包就是"**在什么时机做点什么**"的家：每个模块定义 ``register(registry)``，
在里面 ``registry.subscribe(hook_point, name, handler)``。

**它解决什么**（顾问 W30 的问题陈述）：今天有三处**硬编码时机**——① 产物登记尾部写链
（`projects/service.py` 的 `_record_artifact`）／② 收口后自动派下一件（`manager.run_project_task` 尾部）／
③ 闸门脚本触发。每加一件"在某时机做点什么"就要**改一次核心流程**＝**补丁的形状**。
⇒ 本单把 ① 搬到事件层（见 `artifact_chain.py`），核心流程里不再内联"下一步做什么"。
"""
