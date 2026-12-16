# kdna work — KDNA 兼容性声明 (Compatibility Statement)

> 状态：**已验证兼容**（附证据与复现命令）
> 依据：上游 `aikdna/kdna` 协议仓库的 SPEC / CONFORMANCE 契约
> 任何人按本文档所列命令均可独立复现全部兼容性结果。

---

## 1. 声明范围

kdna work 面向 Container `0.6.0` 官方稳定工具链 **`@aikdna/kdna-cli@0.47.9`**（`@aikdna/kdna-core@0.37.17` / `@aikdna/kdna-read@0.13.11`，同时向前兼容显式绑定的 `0.47.10` / `0.47.11`）处理资产，并保留内置纯 Python 遗留 `0.1.0` 容器兼容适配器（原 `vendor/kdna-python-sdk` 已退场），对上游官方 fixture 集运行完整消费合同：
`inspect → validate → plan-load → load`，全部通过。

**声明（按上游 Public Claim Format）：**

> kdna work 已通过 KDNA Loader 兼容性测试（对官方 fixture 集）。
> This implementation has passed KDNA Loader compatibility tests against the
> official upstream fixture set.

| 坐标 | 值 |
|---|---|
| 实现 | kdna work (`@aikdna/kdna-cli@0.47.9` Container `0.6.0` compatible, explicit `0.47.10`/`0.47.11` compat + legacy 0.1.0 adapter) |
| 实现仓库提交 | 见 `kdna-conformance-last-run.json` |
| 上游协议仓库 | `github.com/aikdna/kdna` @ `32aa3ff` |
| SPEC 合同 | `format_version: 0.1.0` · `compatibility.profile_version: 0.1.0`（SPEC.md「stable current contract」）|
| 复现命令 | `python3 scripts/conformance_matrix.py` |
| 证据文件 | `kdna-conformance-last-run.json` |

---

## 2. 兼容性矩阵（fixture × 结果）

| Fixture | 预期行为 | 实测 | 判定 |
|---|---|---|---|
| `test_licensed_entry.kdna` | validate 通过；plan 停在授权门 `needs_account` | 一致 | ✅ |
| `test_protected_entry.kdna` | validate 通过；plan 停在授权门 `needs_password` | 一致 | ✅ |
| `test_conformance.kdna` | 拒绝（legacy mimetype，非打包布局）| 格式门拒绝 | ✅ |
| `test_conformance-with-authoring-digest.kdna` | 拒绝（同上）| 格式门拒绝 | ✅ |
| `container/invalid-bad-checksum` | pack 成功，validate 失败（checksum 不匹配）| 一致 | ✅ |
| `container/invalid-missing-manifest` | pack 拒绝（缺 `kdna.json`）| 一致 | ✅ |
| `container/invalid-missing-payload` | pack 拒绝（缺 `payload.kdnab`）| 一致 | ✅ |

**7/7 通过。**

---

## 3. 已知偏差（Known Deviations）

**无。** vendored Python SDK 已于 2026-08-03 与上游 `python-sdk` 重新同步
（`loader.py` 版本窗口 `>=0.36.0,<0.37.0`、`core/load.py` 无条件
`core_structure` 投影、测试同步），此前披露的两项本地化偏差已消除。
同步后 conformance 矩阵重跑仍为 7/7（见证据文件）。

---

## 4. 为什么拒绝两个 legacy fixture 是正确行为

`test_conformance.kdna` / `test_conformance-with-authoring-digest.kdna`
使用 **legacy mimetype**（`application/vnd.aikdna.kdna+zip`）与扁平布局，
早于打包 Runtime 合同。上游规范（`specs/container.md`）明确规定
`mimetype` 必须**恰好**为 `application/vnd.kdna.asset`；上游自己的
conformance harness 也从不消费这两个扁平文件。因此我们按规范拒绝，
而非伪装兼容——这正是「诚实能力」原则。

---

## 5. 复现

```bash
# 在 kdna work 仓库根目录
python3 scripts/conformance_matrix.py
# 或指定上游 checkout：
KDNA_UPSTREAM_PATH=/path/to/kdna python3 scripts/conformance_matrix.py
```

退出码 0 = 全部通过；生成/更新 `kdna-conformance-last-run.json`。

---

## 6. 边界声明（按上游 CONFORMANCE.md）

- 本兼容性证明**仅限于**所执行的 profile 与证据，不构成全局质量/信任等级。
- kdna work **不**要求用户解包 `.kdna` 作为常规路径（asset-first）。
- kdna work **不**把开发源目录当作规范可移植资产。
- kdna work **不**输出资产级质量/风险/信任/推荐/认证字段作为 Core 兼容性事实。

---

_由 `python3 scripts/conformance_matrix.py` 独立复现验证_
