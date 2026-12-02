# KDNA Work 图标素材与使用规则

本目录保存 **94 个 Lucide 原 SVG、1 个派生 sprite、12 类文件 tile 与 2 个 KDNA 紧凑变体**。它们是素材储备与预览；现有 [`Icon.tsx`](../../components/Icon.tsx) 的 54 个名称及实现保持不变。本次候选映射不表示已完成产品替换。

## 来源与许可

Lucide 固定到提交 [`500620a2e8123f8d1db191538886dc0c223f69a9`](https://github.com/lucide-icons/lucide/tree/500620a2e8123f8d1db191538886dc0c223f69a9)，原 SVG 按原字节保存。每个文件的上游地址和 SHA-256 见 [`lucide/catalog.json`](lucide/catalog.json)，实际文件快照见 [`inventory.json`](../visual-system/inventory.json)。[`sprite.svg`](lucide/sprite.svg) 是把外层 SVG 包装改为 symbol 的派生包，不能把它的哈希当作上游原件哈希。

[`lucide/LICENSE`](lucide/LICENSE) 完整保留 ISC，以及其中列出的 Feather 派生图标 MIT 文本。该文件 SHA-256 为 `b495047bd93a9b06913511076f504daba17d5bbeb3e0650f3bb53a4220329c57`。分发原件或派生图标时一并保留所需版权与许可文本；参见 [Lucide 许可说明](https://lucide.dev/license)。

文件 tile 和 KDNA 紧凑变体为本轮自绘。Work 标志沿用现有项目几何，见 [`work-mark.svg`](../visual-system/work-mark.svg)；它与 KDNA 文件身份图形分别识别产品和文件，不使用 Lucide 许可描述它们。

## 尺寸、颜色与交互

- Lucide 原件为 `24 × 24` 网格、`stroke-width="2"`、`currentColor`、圆头圆角。保留原件，未来产品 inline 适配统一沿用现有 `1.7` 描边；不要混合两种重量。
- 新用法的常用显示尺寸为 **16 / 20 / 24 px**，常规图标不小于 16 px。历史 12–15 px 用法并未因此自动修改，迁移时需单独实看。交互触达目标为 **44 × 44 px**，通过按钮容器实现，不把图形放大到 44 px。
- 图形使用主题的 `currentColor`，不要在原 SVG 烘焙浅色/深色。`<img>` 载入外部 SVG 不会直接继承父级颜色；需主题色时采用 inline SVG 或已验证的 mask，完整场景插画按自己的规则处理。
- 图标按钮须有可访问名称、键盘焦点和足够对比度；纯装饰 SVG 使用 `aria-hidden`。相同图形不在同一上下文承担互相冲突的动作。
- 文件身份、任务执行、权限和内容验证分别表达。勾、锁、盾、转圈等只有在真实状态支持时才可与文字一起使用，不能独立充当“可信”“已授权”或“已完成”的证据。
- 播放三角、暂停双竖、停止方块保留当前实心形，成组实看。品牌标志保持各自几何和已核使用规则，不强制改成 Lucide 线条风格。

未来适配示例只改变 inline 包装，图形节点来自已固定的原 SVG；以下 `children` 是本地可信的图形节点：

```tsx
function InlineWorkGlyph({ children, size = 16 }: {
  children: React.ReactNode;
  size?: 16 | 20 | 24;
}) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={1.7}
      strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" focusable="false">
      {children}
    </svg>
  );
}
// 按钮由外层提供 aria-label、焦点样式及 44 px 触达范围。
```

这段是适配范式，没有改动或接入现有组件。先在 16、20、24 px 与浅深主题检查辨识、对齐和状态，再做具体用法的迁移；不批量替换 Owner 已确认的图形。

## 54 个现有名称的语义映射

机器记录为 [`semantic-map.json`](semantic-map.json)，依据当前 `IconName` 联合类型和 switch 实现逐项整理。**候选 39 项，保留 15 项。** “保留”行列出的 Lucide ID 仅供对照，不能自动接线；空项表示本次下载集合没有合适对应物。

| 当前 IconName | 候选或对照 Lucide ID | 决策 | 语义与取舍 |
|---|---|---|---|
| `sparkle` | `sparkles` | 保留 | 保留现有单枚实心四角星；sparkles 是多星描边构图，不是等价替换。 |
| `logo` | — | 保留 | 保留 Work 既有环与三条径向胶囊几何；通用图标库不替代品牌标志。 |
| `sidebar` | `panel-left` | 候选 | 左侧栏切换，面板轮廓加左分隔线。 |
| `sidebarRight` | `panel-right` | 候选 | 右侧栏切换，保持与左侧栏的方向对应。 |
| `signOut` | `log-out` | 候选 | 退出当前账号；与关闭窗口区分。 |
| `chat` | `message-square` | 候选 | 会话入口或消息对象。 |
| `diamond` | — | 保留 | 当前为实心菱形；已下载集合没有等价字形。 |
| `book` | `book-open` | 保留 | 现有硬皮书是 Owner 选定的技能手册；展开书不替代已确认的识别。 |
| `search` | `search` | 候选 | 搜索入口或搜索动作，不表示已有匹配。 |
| `folder` | `folder` | 候选 | 文件夹或项目容器。 |
| `folderPlus` | `folder-plus` | 候选 | 创建文件夹或项目；须复查加号位置和小尺寸辨识。 |
| `plus` | `plus` | 候选 | 新增；按钮名称仍须说明新增什么。 |
| `clock` | `clock` | 候选 | 时间或历史入口；不单独说明运行状态。 |
| `sliders` | `settings-2` | 保留 | 现有两轨圆钮为 Owner 选择；settings-2 可作对照，三轨 sliders-horizontal 不替代。 |
| `gear` | — | 保留 | 集合中的 settings-2 是滑轨而非齿轮，保留现有齿轮。 |
| `inbox` | `inbox` | 候选 | 收件箱入口。 |
| `bell` | `bell` | 候选 | 通知入口；未读状态另行表达。 |
| `code` | `code` | 候选 | 代码对象或代码视图入口。 |
| `wrench` | `wrench` | 候选 | 工具或维护入口。 |
| `pencil` | `pencil` | 候选 | 编辑；不替代员工身份。 |
| `branch` | `git-branch` | 候选 | 分支或分叉；实际行为由文字和上下文确认。 |
| `arrowLeft` | `arrow-left` | 候选 | 返回上一级。 |
| `copy` | `copy` | 候选 | 复制；成功反馈来自实际复制结果。 |
| `refresh` | `refresh-cw` | 候选 | 刷新或重试，必须保留动作名称。 |
| `panelClose` | — | 保留 | 现有方向箭头表示收起面板；静态 panel-right 不等价。 |
| `panelOpen` | — | 保留 | 现有方向箭头表示展开面板；静态 panel-left 不等价。 |
| `plug` | `plug` | 候选 | 连接器入口或通用连接对象；不表示已连接成功。 |
| `audit` | `file-text` | 候选 | 审计记录入口，表达记录文件；不改成暗示已核验的勾选清单。 |
| `chevronRight` | `chevron-right` | 候选 | 展开或进入下一层，依实际控件语义使用。 |
| `chevronDown` | `chevron-down` | 候选 | 下拉或展开状态，依实际控件语义使用。 |
| `moreHorizontal` | `ellipsis` | 候选 | 更多操作；视觉适配时复查圆点在 16 px 的重量。 |
| `pin` | `pin` | 候选 | 固定；已固定状态另给名称或状态。 |
| `archive` | `archive` | 候选 | 归档；与删除和暂停区分。 |
| `trash` | `trash` | 候选 | 删除；控件文字说明删除对象。 |
| `shield` | `shield` | 保留 | 现有字形含勾，候选只有盾牌轮廓；先核使用位置语义，不能据图形宣称权限或内容已验证。 |
| `file` | `file-text` | 候选 | 带正文线条的普通文档；文件读取与验证状态另行显示。 |
| `fileCode` | `file-code` | 候选 | 代码文件；与单独代码操作入口区分。 |
| `image` | `image` | 候选 | 图像对象；文件 tile 使用独立文件身份系统。 |
| `table` | `table` | 候选 | 表格对象或视图。 |
| `mic` | `mic` | 候选 | 语音输入；录制状态来自真实事件。 |
| `stop` | `square` | 保留 | 保留实心方块，与暂停双竖和继续三角成组；outline square 只作语义对照。 |
| `pause` | `pause` | 保留 | 保留现有实心双竖，在小尺寸下与停止区分。 |
| `play` | `play` | 保留 | 保留现有实心三角，表示继续或恢复；不默认为播放媒体。 |
| `x` | `x` | 候选 | 关闭或取消，由控件名称说明实际动作。 |
| `list` | `list` | 候选 | 列出已打开视图；不是任务验收列表。 |
| `widen` | — | 保留 | 现有字形表示增加面板宽度；maximize 承诺占满空间，不能互换。 |
| `narrow` | — | 保留 | 现有字形表示减少面板宽度；minimize 不等价。 |
| `quote` | `quote` | 候选 | 引用消息；复查文字引用与标点的关系。 |
| `maximize` | `maximize` | 候选 | 最大化面板；与 widen 的有限增宽区分。 |
| `restore` | `minimize` | 候选 | 还原面板尺寸；接线时保留“还原”语义，不能变成最小化窗口。 |
| `download` | `download` | 候选 | 下载或取得更新；是否可用由真实版本状态决定。 |
| `phone` | `smartphone` | 候选 | 已配对设备来源；不暗示特定手机品牌。 |
| `person` | `user-round` | 保留 | Owner 已确认员工以人形加名称识别；保留当前头肩比例。 |
| `globe` | `globe` | 候选 | 网页或浏览器入口；球形加子午线。 |

## 文件身份与 KDNA

[`files/catalog.json`](files/catalog.json) 管理 `kdna / document / slides / spreadsheet / image / video / audio / pdf / code / data / archive / generic` 共 12 类文件 tile、扩展名及回退规则。大尺寸 tile 建议高度 48–128 px；未知扩展名显示通用文件和真实文件名。

KDNA 文件身份按 Owner 2026-10-04 反馈改为“折角文档＋共享环核与三杆”。文件轮廓说明载体，内部符号与品牌同源：16 px 使用 [`file-kdna-small.svg`](files/file-kdna-small.svg)，简化折角并单独加重内嵌符号；24 / 32 px 使用 [`file-kdna.svg`](files/file-kdna.svg)，保留折角；大图使用 tile。三者由仓根 `brand/system/build.py` 读取共同 `geometry.json` 生成，避免各画一份。它们仍是候选，文件身份不表示内容已核验或已获执行权限。旧本机检查目录的 `build_file_assets.py` 与 `build_system_gallery.py` 是历史生成证据，不再作为当前入口。

## 既有品牌与字体的证据边界

现有 [`connectors/registry.tsx`](../../connectors/registry.tsx) 包含 25 个 Simple Icons 导入、4 个历史内嵌路径、9 个自绘品牌简化形、3 个工具图形及一个中性回退。锁文件为 **Simple Icons 16.26.0**，本地安装包内的 `LICENSE.md` 与 `DISCLAIMER.md` 已读取并记入 inventory。包的 CC0-1.0 不表示每个品牌标志及商标使用均无条件获准；其 [官方免责声明](https://github.com/simple-icons/simple-icons/blob/develop/DISCLAIMER.md) 要求查看单个图标的许可、来源与品牌规则。

Slack、Salesforce、Outlook、Canva 的旧路径仅有代码中的 Simple Icons 9.x 来源说明；精确历史版本、原来源和当前使用依据仍待补齐。现有“按持有人请求移除”的注释本轮未逐项核实。9 个自绘简化形也不据此称为已核官方标志。

现有 [`providers/logos.ts`](../../providers/logos.ts) 引用 17 个本地 SVG，注释称来自 MIT-licensed lobe-icons；该目录没有配套许可文本。本轮已登记每个文件的 SHA，**精确上游版本、文件映射、MIT 文本及逐品牌使用规则待补齐**，不把代码注释提升为核验结果。本轮未新增或重绘这些第三方品牌素材。

已有 [`manrope-700.woff2`](../../fonts/manrope-700.woff2) 继续用于 wordmark，正文使用系统字体；本轮没有新增字体。该本地 WOFF2 的精确来源、版本和配套字体许可文件待补齐，不因家族名称推定其字节出处。

## 维护与核对

更新图形字节、名称、用途或来源时，同步对应 catalog、预览与 inventory；候选接线后再改 integration 字段。SHA-256 是文件一致性的证据，不能替代视觉检查、品牌规则核查或实际接线验证。原件与派生层分别维护；待核项具体列在 inventory，不笼统宣称已核或未获许可。
