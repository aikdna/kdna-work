"""**W16 · 交付记录的链式封存**（顾问清单 §五 W16，2026-09-27）。

产物登记处（`ProjectService._record_artifact`）**旁挂**一条**链式记录**：每登记一件产物就追加一行

    {"n": 1, "project_id": …, "task_id": …, "artifact_id": …, "path": …, "sha256": …,
     "at": <秒>, "prev_hash": "<上一行的 hash>", "hash": "<本行的 hash>"}

`hash = sha256(prev_hash + "\\n" + canonical_json(本行除 `hash` 外的字段))` ⇒ 第 n 行的
`prev_hash` **必须**等于第 n−1 行的 `hash`（首行 `prev_hash` 为空串）。

**纪律**：这份链是**旁挂的新文件**——`不动执行逻辑、不改既有载荷形状`（项目模型里的
`roles / tasks / artifacts` 一字未动，链文件只多一个 `.artifacts.chain.jsonl`）。

校验：`python -m coworker.projects.artifact_chain --verify <chain 文件>`（退出码 0＝绿、非 0＝红）；
手工改一条记录的**正文** ⇒ 它的 `hash` 与正文对不上 ⇒ **报红**（见 `--verify` 的三种问题）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

CHAIN_SUFFIX = ".artifacts.chain.jsonl"
GENESIS = ""


def chain_path_for(project_root: str | Path, project_id: str) -> Path:
    """链文件的落点：**产物登记处旁边**——`<project_root>/<project_id>.artifacts.chain.jsonl`。"""
    root = Path(project_root)
    return root / f"{project_id}{CHAIN_SUFFIX}"


def _canonical(body: dict[str, Any]) -> str:
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def record_hash(prev_hash: str, body: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + "\n" + _canonical(body)).encode("utf-8")).hexdigest()


def read_chain(path: str | Path) -> list[dict[str, Any]]:
    file = Path(path)
    if not file.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


@contextmanager
def _chain_lock(file: Path):
    # Separate from ProjectStore.execution_lock: old report/review/fork callers
    # may already own that lock. All chain writers share this short OS lock.
    import fcntl

    file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(file) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        # A project/member claim may be held by the caller. Contention must be
        # reported as incomplete audit, not turn into an unbounded finalizer wait.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _check_rows(rows: list[dict[str, Any]]) -> None:
    previous, ids = GENESIS, set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError("artifact_chain_invalid")
        body = {key: value for key, value in row.items() if key not in {"prev_hash", "hash"}}
        if (row.get("n") != index or row.get("prev_hash") != previous
                or row.get("hash") != record_hash(previous, body) or row.get("artifact_id") in ids):
            raise ValueError("artifact_chain_invalid")
        ids.add(row.get("artifact_id"))
        previous = row["hash"]


def contains_record(path: str | Path, *, project_id: str, task_id: str, artifact_id: str,
                    artifact_path: str, sha256: str) -> bool:
    """Check exact readable rows. Durability also requires the append receipt.

    A failed fsync can leave readable bytes; callers must not substitute this
    predicate for the current notification's successful durable append.
    """
    with _chain_lock(Path(path)):
        rows = read_chain(path)
        _check_rows(rows)
        expected = {"project_id": project_id, "task_id": task_id, "artifact_id": artifact_id,
                    "path": artifact_path, "sha256": sha256}
        return any(all(row.get(key) == value for key, value in expected.items()) for row in rows)


def _sync_chain(file: Path) -> None:
    """Also run for an existing ID: an earlier flush may have failed its fsync."""
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(file.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def append_record(path: str | Path, *, project_id: str, task_id: str, artifact_id: str,
                  artifact_path: str, sha256: str, at: float | None = None) -> dict[str, Any]:
    """追加一条记录（**链式**：把上一行的 `hash` 写成本行的 `prev_hash`）。"""
    file = Path(path)
    with _chain_lock(file):
        rows = read_chain(file)
        _check_rows(rows)
        expected = {"project_id": project_id, "task_id": task_id, "artifact_id": artifact_id,
                    "path": artifact_path, "sha256": sha256}
        for existing in rows:
            if existing.get("artifact_id") == artifact_id:
                if any(existing.get(key) != value for key, value in expected.items()):
                    raise ValueError("artifact_chain_identity_conflict")
                _sync_chain(file)
                return existing
        prev_hash = str(rows[-1]["hash"]) if rows else GENESIS
        body: dict[str, Any] = {"n": len(rows) + 1, **expected,
                                "at": float(at if at is not None else time.time())}
        row = {**body, "prev_hash": prev_hash, "hash": record_hash(prev_hash, body)}
        fd = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        _sync_chain(file)
        return row


def verify_chain(path: str | Path, *, check_files: bool = True) -> list[str]:
    """逐条校验：**第 n 条的 `hash` ＝ 第 n+1 条的 `prev_hash`**，且每条自身的 hash 与正文相符；
    并（默认）**重算产物文件摘要**与登记值比对。

    返回**问题清单**（空 ⇒ 绿）：
      ① 条目 n 的 hash 与正文对不上（＝**记录**被改过）；② 第 n+1 条的 `prev_hash` ≠ 第 n 条的 `hash`（＝链断）；
      ③ 序号不连续；④ **产物内容与登记摘要不符**（＝**产物文件**被换过——V2 指出的证明边界：只验链只能证明
      "记录被改过"，证明不了"产物没被换"）；⑤ **产物文件不在了**（逐字报"产物文件不在：<路径>"）。
    """
    problems: list[str] = []
    rows = read_chain(path)
    if not rows:
        return [f"{Path(path)}：链文件不存在或为空"]
    prev = GENESIS
    for index, row in enumerate(rows, start=1):
        body = {key: value for key, value in row.items() if key not in {"prev_hash", "hash"}}
        if row.get("n") != index:
            problems.append(f"第 {index} 条：序号不连续（n={row.get('n')!r}）")
        if str(row.get("prev_hash", "")) != prev:
            problems.append(f"第 {index} 条：prev_hash 不等于上一条的 hash（链断了）")
        if str(row.get("hash", "")) != record_hash(prev, body):
            problems.append(f"第 {index} 条：hash 与正文对不上（这条记录被改过）")
        # **第 32 回合（V2 的证明边界）**：重算**产物文件**的 sha256，与登记值比对。
        registered = str(row.get("sha256", "") or "")
        artifact = Path(str(row.get("path", "") or ""))
        if check_files and registered:
            if not artifact.is_file():
                problems.append(f"第 {index} 条：产物文件不在：{artifact}")
            else:
                actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
                if actual != registered:
                    problems.append(f"第 {index} 条：产物内容与登记摘要不符（{artifact}：登记 {registered[:12]}… 实读 {actual[:12]}…）")
        prev = str(row.get("hash", ""))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W16 交付记录链校验")
    parser.add_argument("--verify", required=True, help="链文件路径（*.artifacts.chain.jsonl）")
    parser.add_argument("--no-files", action="store_true", help="只验链、不重算产物文件摘要")
    args = parser.parse_args(argv)
    problems = verify_chain(args.verify, check_files=not args.no_files)
    if problems:
        for problem in problems:
            print(f"CHAIN FAILED: {problem}")
        return 1
    print(f"CHAIN OK: {args.verify}（逐条 prev_hash == 上一条 hash）")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
