# KDNAWORK Judgment — Animation System Parameters

KDNAWORK 运行状态动画系统的可编辑源文件与参数说明。所有动画均由同一套几何常量（Judgment Core = (348,510)，三条径向胶囊）驱动，运动中心永远是核心，Logo 静态形态与最终落点始终保持原版几何。

## 文件角色

| 文件 | 用途 | 循环时长 |
|---|---|---|
| `kdnawork-judgment.html` | 完整生命周期：静止 → 波纹加载 → 摆动 → 黄色判断环 → 恢复 | 7.2s |
| `kdnawork-working.html` | 无限工作态：波纹 + 摆动，永不选中、永不停止（AI 持续思考时） | 6.0s（无缝循环） |
| `kdnawork-judgment-fast.html` | 3s 完整生命周期（开机画面 / 快速场景） | 3.0s |
| `kdnawork-judgment.gif` | 完整版渲染产物（1000×1000, 30fps, 无限循环） | 7.2s |
| `kdnawork-working.gif` | 工作态渲染产物 | 6.0s（无缝） |
| `kdnawork-judgment-fast.gif` | 快速版渲染产物 | 3.0s |
| `kdnawork-judgment-frame0.png` | 完整版第一帧（= 原版 Logo） | — |
| `kdnawork-logo-static.png` | 品牌静态 Logo（细环版） | — |

## 软件集成方式（重要）

**不要在软件里用 GIF 承载"等待-完成"流程。** GIF 是固定长度产物，无法悬停等待再续播。正确方式：把 `kdnawork-judgment.html` 的 `renderAt(t)` 作为运行时状态机，t 是唯一控制量：

- **工作态（AI 思考中）**：把 t 循环在加载窗口内 —— 即 `t = 加载起始 + (t % 加载窗口长度)`，等效于 `kdnawork-working.html` 的行为。波纹继续、圆环继续摆动，永不进入黄色。
- **完成态（任务结束）**：t 正常推进，越过判断窗口，动画自动走完"停顿 → 黄色圆环 → 恢复"。
- **空闲态**：t 停在 0，展示原版 Logo。

若宿主环境无法运行 JS（开机引导、README、设计稿、社交平台），才使用预制 GIF。

## 核心常量（kdnawork-judgment.html 顶部）

### 几何（勿随意改动，改动静物态与原版不符）
| 常量 | 值 | 说明 |
|---|---|---|
| `CORE` | `[348, 510]` | Judgment Core 圆心，所有运动的中心 |
| `RING_R` | `63` | 波纹小球所在半径（环带中线） |
| `BALL_N` | `12` | 波纹小球数量 |
| `BASE_R` / `AMP` | `8.5` / `3.5` | 小球基础半径 / 波纹幅度 |
| 胶囊轴向量 | `UA/UB/UI` | 由端点差分推导，静止态逐像素还原原版 |

### 时间线（秒，全部在 renderAt 内可调）
| 阶段 | 窗口 | 说明 |
|---|---|---|
| 静止 | 0 – 0.35 | 原版 Logo |
| 溶解 | 0.35 – 1.05 | 实体环渐隐、小球浮现（交错 0.05s/球） |
| 加载 | 1.05 – 4.45 | 波纹行进（加速 0.5s → 匀速 → 减速）+ 圆环摆动 |
| 波纹幅度 | 0.45–1.10 爬升；4.45–4.90 衰减 | `ampF` |
| 摆动 | 0.35 起；4.00–4.85 相位归位 | `swayPhase`（归位到 sin=−1/3，速度平滑归零，避免收尾加速） |
| 判断停顿 | 4.90 – 5.05 | 全静止 |
| 黄色环 | 5.05 起（与小球消失/实体环浮现同步）；6.35–6.65 恢复 | `yellowF`，颜色 `#FFC107` |
| 静止收尾 | 6.65 – 7.2 | 原版 Logo |

### 摆动
| 常量 | 值 | 说明 |
|---|---|---|
| `SWAY_L` / `SWAY_R` | `-100` / `200` | 非对称摆动范围（右=左×2），环心 x ∈ [248, 548]，保证任何元素不出背景圆 |
| `SWAY_PERIOD` | `3.2` | 摆动周期 |
| 近端跟随 | 径向射线 | 胶囊轴始终指向环心、与环心保持原始间隙 `D_IN/D_A/D_B`（160/168/168） |

### 其他
- 波纹速度：`WW = 2π/1.25`（0.8 圈/秒）；呼吸幅度 ±15%、周期 2s
- 黄色：`#FFC107`；背景 `#211613`；字形 `#FFFFFF`

## kdnawork-working.html 参数
- `SWAY_PERIOD = 3.0`、`WAVE_LAPS_PER_S = 0.5`、`BREATH_PERIOD = 2.0`、`T = 6.0` —— **四个常量两两整除 T，保证无缝循环**（改动时须保持整数圈）。
- 无黄色、无实体环、无静止段。

## kdnawork-judgment-fast.html 参数
- 全部时间窗为完整版的约 1/2.4（`T = 3.0`），结构与完整版一致。

## 打包图标生成流水线（gen-app-icons.mjs）

`node brand/gen-app-icons.mjs`（依赖 gui 的 node_modules 提供 playwright）。产物写入
`kdna-work/surfaces/gui/src-tauri/icons/`：

- app-icons 已有尺寸（16–1024）直接拷贝：32x32 / 64x64 / 128x128 / 128x128@2x / icon.png；
- 缺口尺寸（24/30/44/50/71/89/107/142/150/284/310）用 `icon-render.html?v=full&s=N`
  逐尺寸透明底截图渲染（Square* / StoreLogo）；
- `icon.icns` 由 iconutil 从 iconset 生成；`icon.ico` 为 PNG-in-ICO 容器（16/24/32/48/64/256）；
- tray：`menubar-icons/kdnawork-menubar-44.png`（黑+alpha 模板语义）拷为 tray.png，
  再 `ffmpeg -f rawvideo -pix_fmt rgba` 转出 tray.rgba（44×44×4=7744 字节，
  lib.rs include_bytes! 硬编码该尺寸）。

## 重新渲染 GIF 的流水线
1. 本地起 HTTP：`python3 -m http.server 8917`
2. Playwright 打开 `xxx.html?noauto=1`，viewport 1000×1000
3. 逐帧 `renderAt(i/30)` + screenshot（帧数 = T×30）
4. `ffmpeg -framerate 30 -i f_%03d.png -filter_complex "[0:v]split[a][b];[a]palettegen=stats_mode=diff:max_colors=256[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" -loop 0 out.gif`
5. 验证：`ffprobe` 帧数/时长；`NETSCAPE2.0` loop=0；首帧与静态 PNG 像素对比。
