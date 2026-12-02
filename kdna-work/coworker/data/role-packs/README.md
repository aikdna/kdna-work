# 随仓的岗位包（role packs）

一个岗位包 = **一个目录 + 一份清单**（`role.json`）。契约：[`docs/role-pack-1.md`](../../../../docs/role-pack-1.md)。

这里的包是**示例**：形状与红线按契约来，内容是样例，不是产品承诺。装它们：

```bash
COWORKER_STATE_DIR=$(mktemp -d) kdna-work-projects role-pack-install \
  --from kdna-work/coworker/data/role-packs/field-research
```

（CLI 入口是 `python -m coworker.projects`；`role-packs` 列出本地岗位库，
`role-pack-uninstall --id <pack>` 卸载 = **归档不删**。）

**注意**：同目录的 `../packs/` 是**另一件事**——那是 KDNA 判断资产包
（`coworker/tools/kdna_packs.py` 读的 `data/packs/*.json`）。岗位包里的
`judgment_asset_slots` 是**空的槽位**（R9）：只留位置、不装任何 KDNA 内容。
