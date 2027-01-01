# Reopen a judgment-guided code review · 复开一份带判断出处的审查记录

## English

In this example, you read two judgments from the public Code Review System, apply them to a synthetic change, and reopen the Markdown file made by Work. The local fixture checks that the selected judgments reached the model interface. It returns a fixed response and a file-write request.

1. [Run KDNA Work from source](../../../README.md#run-from-source). In a third terminal, start the [optional local fixture](#local-fixture--本地示例服务) if you want to replay the screenshots with no model download or API key.
2. Switch to **KDNA → KDNA Library**. Under **Other real assets**, open **Import from local path** and enter the absolute path to [Code Review System 1.0.2](../../../kdna-work/tests/fixtures/native-060-samples/kdna-code-review-system-1.0.2.zh-CN.kdna) in your checkout.
3. Open the **Judgments** tab and select **#01**. Read the approval rule and its boundaries, then expand **Evidence and sources** for the author’s explanation and references. Item **#19** specifies the fresh test evidence needed to accept a fix. [Public asset release](https://github.com/aikdna/kdna-assets/releases/tag/kdna-code-review-system-1.0.2)
4. Switch to **Work → New task**, open the judgment picker, and select the Code Review System at **1.0.2**. Explicitly select **#01** (`judgment:approve-on-net-code-health-improvement`) and **#19** (`judgment:fresh-verification-evidence-before-completion-claims`). Confirm both and send the [example prompt](#example-prompt--示例任务). If you see a write approval, allow the single write to `review-notes.md`.
5. Refresh the browser or reopen the task. Click **Open saved copy** on `review-notes.md` to see the saved Markdown. Open **Turn evidence** for the asset version and judgment ID, then reopen that version in the library to read the author’s original judgment and sources.

## 简体中文

这次示例用公开《代码审查》判断系统的两条判断核对一个虚构改动，并复开 Work 写出的 Markdown。本地示例服务会核对选中的两条判断是否送达模型接口，然后返回固定内容和写文件请求。

1. [从源码启动 KDNA Work](../../../README.zh-CN.md#从源码运行)。如果希望免下载模型、免配置 API Key 复现截图，可在第三个终端启动[本地示例服务](#local-fixture--本地示例服务)。
2. 打开 **KDNA → KDNA 库 → 其他真实资产 → 从本机路径导入**，填入检出目录中[《代码审查》判断系统 1.0.2](../../../kdna-work/tests/fixtures/native-060-samples/kdna-code-review-system-1.0.2.zh-CN.kdna) 的绝对路径。
3. 在**判断**页打开第 **#01** 条，阅读批准条件和适用边界，再展开**依据与来源**看作者原话与参考资料。第 **#19** 条可用来核对接受修复所需的实跑证据。 [公开资产版本](https://github.com/aikdna/kdna-assets/releases/tag/kdna-code-review-system-1.0.2)
4. 打开 **Work → 新任务**，在判断选择中选中《代码审查》判断系统 **1.0.2**，分别勾选 **#01**（`judgment:approve-on-net-code-health-improvement`）和 **#19**（`judgment:fresh-verification-evidence-before-completion-claims`）。确认两条后发送[示例任务](#example-prompt--示例任务)。如果弹出写入授权，允许这一次写入 `review-notes.md`。
5. 刷新浏览器或重新打开任务，点 **打开保存稿** 复开 Markdown。点 **本轮依据** 查资产版本和判断编号，再沿同一版本回到库中打开原条目，核对作者原话和出处。

![Reader showing where judgment #01 came from](judgment-provenance.png)

![Reopened review-notes.md with the saved answer and task attribution](reopened-work-file.png)

## Two outcomes from the same asset · 同一原件的两种结论

Both reviews use the public Code Review System **1.0.2** and the same proposed fix for a crash on an empty list. The older module’s naming stays outside the scope of the change. The walkthrough above uses a fixed local reply to verify the import, write approval, and reopen flow. The table below records two actual DeepSeek Flash runs in a development build with sample scenario inputs.

两次评审使用同一份公开《代码审查》判断系统 **1.0.2**，评审的是同一个空清单崩溃修复。旧模块的命名问题在改动范围之外。上面的本地复现用固定响应验证导入、单次写入授权和文件复开。下表记录开发版中使用 DeepSeek Flash 与示例场景跑出的实际结果。

| Evidence supplied · 提供的证据 | Markdown review after reload · 刷新后复开的结论 |
| --- | --- |
| The description says the fix and regression test are complete. · 题设只陈述已修复、已加回归测试。 | **Request changes · 退回补证。** The report asks for the failure-before/fix-after run and the final commit’s suite result. · 报告要求补交先红后绿及最终提交的测试记录。 [View the result · 查看结果](deepseek-review-needs-evidence.png) |
| The scenario supplies independently checked records of the old test failing, the new test passing, and the final suite passing. · 题设给出经独立核验的旧提交失败、新提交通过和最终套件通过记录。 | **Approve · 批准。** The report maps the three records to the approval conditions and treats the untouched naming issue as a follow-up. · 报告将三项记录对应到批准条件，旧命名单独列作后续建议。 [View the result · 查看结果](deepseek-review-verified.png) |

Use the same asset to compare the conditions in **#01** and **#19** with the two decisions. The test records in both scenarios are sample walkthrough inputs. [Original asset](../../../kdna-work/tests/fixtures/native-060-samples/kdna-code-review-system-1.0.2.zh-CN.kdna)

可以用同一份原件对照 **#01** 的批准条件、**#19** 的证据门槛和两份成果的结论。两次评审中的测试记录均为示例场景设定。 [查看判断原件](../../../kdna-work/tests/fixtures/native-060-samples/kdna-code-review-system-1.0.2.zh-CN.kdna)

We kept the DeepSeek Flash model, task instructions, and selected judgments identical and changed only the evidence block. The read trace recorded the same **#01** and **#19** in both runs. Work saved both reports and reopened them byte-for-byte.

对照中保持模型、任务说明和判断选择一致，只改证据包。两次读取记录都显示 **#01** 和 **#19**，两份报告均写入工作区并原样复开。

## Example prompt · 示例任务

```text
代码审查示例

用本次选中的判断核对一条虚构改动。改动修复空清单崩溃，旧模块的名称保持原样。
下面是示例场景中已独立核验的测试记录：
- E1：同一条空清单回归测试在修复前的提交上失败，复现了崩溃。
- E2：该回归测试在修复后的最终提交上通过。
- E3：最终提交完整回归套件 48 项全部通过。
把审查结论、证据编号和一条适用边界写到 review-notes.md。请注明测试记录来自示例场景。全程使用本地工作区。
```

## Local fixture · 本地示例服务

Start the fixture from the repository root and keep it running. It listens on loopback and implements the small Ollama API surface used by this walkthrough. The replay screenshots use this fixture. You can also run the walkthrough with your own tool-capable model and sufficient context.

在仓库根目录启动示例服务并保持运行。它仅绑定回环地址，提供示例所需的 Ollama 接口。本地复现部分的截图来自这次固定响应测试。你也可以选用支持工具调用且上下文足够的模型。

```bash
python3 docs/examples/code-review/ollama_fixture.py
```

Run the following in another terminal from the repository root after the source server is ready. It configures the fixture model in this checkout’s local state. The loopback sidecar token is read from disk and kept out of terminal output. Refresh the browser before creating the task. Use port 8765 or supply the source server’s custom port.

源码侧车启动后，在仓库根目录的另一个终端运行以下配置。它只修改上手步骤所用的本地状态，读取本机令牌时不输出内容。配置后刷新浏览器。若源码侧车使用了自定义端口，将 8765 换成对应端口。

```bash
python3 - 8765 <<'PY'
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen

port = int(sys.argv[1])
token = Path(f".build/local-state/sidecar-{port}.token").read_text().strip()
model = "ollama:kdna-review-example"
settings = [
    ("providers", {"name": "ollama", "fields": {"base_url": "http://127.0.0.1:11435"}}),
    ("settings/models/add", {"model": model}),
    ("settings/default-model", {"model": model}),
    ("settings/compaction/context-window", {"model": model, "tokens": 65_536}),
    ("settings/memory", {"enabled": False}),
]
for route, data in settings:
    request = Request(
        f"http://127.0.0.1:{port}/v1/{route}",
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "x-kdna-work-token": token},
    )
    with urlopen(request, timeout=10) as response:
        if not json.load(response).get("ok"):
            raise SystemExit(f"Could not apply fixture setting: {route}")
print("Local code-review fixture is configured.")
PY
```
