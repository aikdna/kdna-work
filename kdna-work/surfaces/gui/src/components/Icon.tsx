// A small set of clean, single-weight line icons (SF-Symbols-ish): 24px grid, 1.7 stroke,
// currentColor, rounded caps/joins. Replaces emoji in the chrome for a crisp, consistent look.

export type IconName =
  | "sparkle"
  | "logo"
  | "sidebar"
  | "sidebarRight"
  | "signOut"
  | "chat"
  | "diamond"
  | "book"
  | "search"
  | "folder"
  | "folderPlus"
  | "plus"
  | "clock"
  | "sliders"
  | "gear"
  | "inbox"
  | "bell"
  | "code"
  | "wrench"
  | "pencil"
  | "branch"
  | "arrowLeft"
  | "copy"
  | "refresh"
  | "panelClose"
  | "panelOpen"
  | "plug"
  | "audit"
  | "chevronRight"
  | "chevronDown"
  | "moreHorizontal"
  | "pin"
  | "archive"
  | "trash"
  | "shield"
  | "file"
  | "fileCode"
  | "image"
  | "table"
  | "mic"
  | "stop"
  // **W25（第 69 回合）**：两种"停"的动作词要字形——`pause`（暂停）与 `play`（恢复/继续）。
  // 与既有的 `stop`（实心方块）同一族、同一尺寸下可辨：**停＝方块／暂停＝双竖／走＝三角**；
  // 不拿 `x` 或 `archive` 冒充（那会把"暂停"读成"关掉"或"归档"）。
  | "pause"
  | "play"
  | "x"
  // Step 5 (D14): the panel's own top strip needs a "list the open views" glyph and a pair of
  // width chevrons. Drawn here rather than borrowed from an unrelated icon so the strip reads
  // as three distinct controls instead of three look-alikes.
  | "list"
  | "widen"
  | "narrow"
  | "quote"
  // Step 12 (D23, 2026-09-17): the panel's top strip swaps its two-stop width switch for ONE
  // maximize / restore pair (Codex's shape: the panel takes everything right of the sidebar).
  // Two new glyphs rather than a re-use of widen/narrow — those mean "a bit wider", which is
  // exactly the promise the owner retired.
  | "maximize"
  | "restore"
  // Step 16 (2026-09-18): the notification entry now has two rows (收件箱 / 更新中心), and the
  // update row needed a glyph that says what it does. (A second glyph for the browser tab's
  // "hand this URL to the system browser" action was drafted here and then dropped: nothing ever
  // referenced it — that tab's action is a text button — and an unused icon is dead code.)
  | "download"
  // Step 20 (D36, 2026-09-19): a dispatched task has to say which *entrance* it came in through.
  // One phone glyph rather than a brand mark — the source is "a paired device", not a platform,
  // and the marker has to read at 12px beside a word.
  | "phone"
  // Owner 20:5x（界面定稿）：**员工的徽标就是"人"**——一个头像图标 ＋ 一个名称；
  // 不再按职能换铅笔/放大镜/代码这类字形（那会让"员工"这一列读成工具箱）。
  | "person"
  // Owner 22:4x（右栏重排）：右栏那扇"浏览器"门要一个字形——球 ＋ 子午线，
  // 12–16px 下读成"网页"，不画浏览器窗口的装饰线（缩小就糊）。
  | "globe"
  | "laptop";

export function Icon({
  name,
  size = 16,
  className,
}: {
  name: IconName;
  size?: number;
  className?: string;
}) {
  const s = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.7,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    className,
    "aria-hidden": true,
  };

  switch (name) {
    case "book":
      // A playbook — Skills are the worker's recipe book (Settings ▸ Skills).
      // Hardcover with a full spine + two text lines: "written instructions inside".
      // (Owner-picked from a 15px-preview comparison, 2026-07-27.)
      return (
        <svg {...s}>
          <path d="M6 2h12a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z" />
          <path d="M8.5 2v20" />
          <path d="M11.5 8.5h5" />
          <path d="M11.5 12h3.5" />
        </svg>
      );
    case "sparkle":
      // Filled 4-point twinkle — crisp at small sizes.
      return (
        <svg {...s} fill="currentColor" stroke="none">
          <path d="M12 2.4c.5 4.7 2.5 6.7 7.2 7.2-4.7.5-6.7 2.5-7.2 7.2-.5-4.7-2.5-6.7-7.2-7.2 4.7-.5 6.7-2.5 7.2-7.2z" />
        </svg>
      );
    case "logo":
      // The KDNAWORK judgment glyph — ring + three radial capsules (brand/svg-sources),
      // single-color currentColor so it themes with the chrome. No dark disc here: at
      // 13–38px on the light UI the disc reads as a heavy blob; the disc form lives in
      // the app icons and the animated BrandMark.
      return (
        <svg {...s} viewBox="159 192 660 660">
          <path
            fill="currentColor"
            stroke="none"
            fillRule="evenodd"
            d="M348,432 a78,78 0 1 0 0.01,0 z M348,462 a48,48 0 1 0 0.01,0 z"
          />
          <g stroke="currentColor" strokeWidth={78} strokeLinecap="round" fill="none">
            <line x1="293.28" y1="359.65" x2="253.94" y2="251.58" />
            <line x1="487.28" y1="416.06" x2="723.55" y2="256.69" />
            <line x1="470.87" y1="624.58" x2="650.05" y2="791.67" />
          </g>
        </svg>
      );
    case "sidebar":
      // Clean "sidebar panel" toggle — rounded rect + divider, no chevron (one glyph both states).
      return (
        <svg {...s}>
          <rect x="3.5" y="4.5" width="17" height="15" rx="4" />
          <path d="M9 4.5v15" />
        </svg>
      );
    case "sidebarRight":
      // Right-panel counterpart of "sidebar" — same rounded rect + divider, mirrored.
      return (
        <svg {...s}>
          <rect x="3.5" y="4.5" width="17" height="15" rx="4" />
          <path d="M15 4.5v15" />
        </svg>
      );
    case "signOut":
      return (
        <svg {...s}>
          <path d="M9 4H5.5A1.5 1.5 0 0 0 4 5.5v13A1.5 1.5 0 0 0 5.5 20H9" />
          <path d="M15 8l4 4-4 4M19 12H9" />
        </svg>
      );
    case "folder":
      // Clean single-tab folder (Lucide-style) — no internal divider line.
      return (
        <svg {...s}>
          <path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9l-.81-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />
        </svg>
      );
    case "shield":
      return (
        <svg {...s}>
          <path d="M12 3.2l7 2.8v5.1c0 4.3-2.9 7.4-7 9.7-4.1-2.3-7-5.4-7-9.7V6l7-2.8z" />
          <path d="M9.3 12.1l1.9 1.9 3.5-3.6" />
        </svg>
      );
    case "file":
      // Document with a folded corner + text lines.
      return (
        <svg {...s}>
          <path d="M6.5 3.5h7L18 8v11a1.5 1.5 0 0 1-1.5 1.5h-10A1.5 1.5 0 0 1 5 19V5a1.5 1.5 0 0 1 1.5-1.5z" />
          <path d="M13.5 3.5V8H18M8.5 12.5h7M8.5 16h5" />
        </svg>
      );
    case "fileCode":
      // Document with </> marks (html/code).
      return (
        <svg {...s}>
          <path d="M6.5 3.5h7L18 8v11a1.5 1.5 0 0 1-1.5 1.5h-10A1.5 1.5 0 0 1 5 19V5a1.5 1.5 0 0 1 1.5-1.5z" />
          <path d="M13.5 3.5V8H18M10.2 12l-2 2.2 2 2.2M13.3 12l2 2.2-2 2.2" />
        </svg>
      );
    case "image":
      // Picture frame: sun + mountains.
      return (
        <svg {...s}>
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <circle cx="9" cy="10" r="1.6" />
          <path d="M4.5 16.5l4.5-4 3.5 3 3-2.5 4 3.5" />
        </svg>
      );
    case "table":
      // Spreadsheet grid (csv/xlsx).
      return (
        <svg {...s}>
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <path d="M4 10h16M10 10v9M4 14.5h16" />
        </svg>
      );
    case "mic":
      return (
        <svg {...s}>
          <rect x="8.5" y="3.5" width="7" height="11" rx="3.5" />
          <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3.5M8.5 21.5h7" />
        </svg>
      );
    case "stop":
      return (
        <svg {...s} fill="currentColor" stroke="none">
          <rect x="6.5" y="6.5" width="11" height="11" rx="1.5" />
        </svg>
      );
    case "pause":
      // 双竖＝暂停（与"停＝方块"分开；小尺寸下两根 2px 竖条最容易读）。
      return (
        <svg {...s} fill="currentColor" stroke="none">
          <rect x="7.5" y="6" width="3" height="12" rx="1" />
          <rect x="13.5" y="6" width="3" height="12" rx="1" />
        </svg>
      );
    case "play":
      // 三角＝继续/恢复（与"暂停＝双竖"互为反义，一眼能配对）。
      return (
        <svg {...s} fill="currentColor" stroke="none">
          <path d="M8.5 5.6a1 1 0 0 1 1.52-.85l8 6.4a1 1 0 0 1 0 1.7l-8 6.4A1 1 0 0 1 8.5 18.4z" />
        </svg>
      );
    case "x":
      return (
        <svg {...s}>
          <path d="M6 6l12 12M18 6L6 18" />
        </svg>
      );
    case "list":
      // Three rules — "which views are open here" (the panel's view list, D14).
      return (
        <svg {...s}>
          <path d="M4 6.5h16M4 12h16M4 17.5h16" />
        </svg>
      );
    case "widen":
      // Widen the panel: the two edge bars push outward.
      return (
        <svg {...s}>
          <path d="M4 5v14M20 5v14" />
          <path d="M9.5 12h5" />
          <path d="M9.5 12l2.5-2.5M9.5 12l2.5 2.5M14.5 12l-2.5-2.5M14.5 12l-2.5 2.5" />
        </svg>
      );
    case "narrow":
      // Narrow it again: the two edge bars pull inward.
      return (
        <svg {...s}>
          <path d="M8 5v14M16 5v14" />
          <path d="M4 12h4M20 12h-4" />
          <path d="M4 12l2.5-2.5M4 12l2.5 2.5M20 12l-2.5-2.5M20 12l-2.5 2.5" />
        </svg>
      );
    case "quote":
      // Quote-this-message: a corner bracket + the text rule it hangs on.
      return (
        <svg {...s}>
          <path d="M8 7H5.5A1.5 1.5 0 0 0 4 8.5V11h4V8.5" />
          <path d="M18 7h-2.5A1.5 1.5 0 0 0 14 8.5V11h4V8.5" />
          <path d="M4 15h16" />
        </svg>
      );
    case "maximize":
      // Take the whole area right of the sidebar: two arrows pushed into opposite corners.
      // (SF-Symbols-ish "arrow.up.left.and.arrow.down.right" — the same idea WorkBuddy draws.)
      return (
        <svg {...s}>
          <path d="M14.5 4.5H20V10" />
          <path d="M20 4.5 14.2 10.3" />
          <path d="M9.5 19.5H4V14" />
          <path d="M4 19.5 9.8 13.7" />
        </svg>
      );
    case "restore":
      // Put it back: the same two arrows pulled back in.
      return (
        <svg {...s}>
          <path d="M20 9.5h-5.5V4" />
          <path d="M14.5 9.5 20 4" />
          <path d="M4 14.5h5.5V20" />
          <path d="M9.5 14.5 4 20" />
        </svg>
      );
    case "folderPlus":
      // Same clean folder body + a centered plus (Lucide-style).
      return (
        <svg {...s}>
          <path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9l-.81-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h8.5" />
          <path d="M19 14v6M16 17h6" />
        </svg>
      );
    case "plus":
      return (
        <svg {...s}>
          <path d="M12 5.5v13M5.5 12h13" />
        </svg>
      );
    case "clock":
      return (
        <svg {...s}>
          <circle cx="12" cy="12" r="8.3" />
          <path d="M12 7.8V12l2.8 1.7" />
        </svg>
      );
    case "sliders":
      // Two rails, knob on each, rails broken around the knobs (owner pick 2026-07-11:
      // the three-rail version read as heavier than the mocks' two-rail glyph).
      return (
        <svg {...s}>
          <path d="M4 8h10M18 8h2M4 16h2M10 16h10" />
          <circle cx="16" cy="8" r="2" />
          <circle cx="8" cy="16" r="2" />
        </svg>
      );
    case "gear":
      return (
        <svg {...s}>
          <circle cx="12" cy="12" r="3" />
          <path d="M19 12a7 7 0 00-.1-1l2-1.6-2-3.4-2.3 1a7 7 0 00-1.7-1L16.5 3h-4l-.4 2.4a7 7 0 00-1.7 1l-2.3-1-2 3.4 2 1.6a7 7 0 000 2l-2 1.6 2 3.4 2.3-1a7 7 0 001.7 1l.4 2.4h4l.4-2.4a7 7 0 001.7-1l2.3 1 2-3.4-2-1.6c.1-.3.1-.7.1-1z" />
        </svg>
      );
    case "inbox":
      return (
        <svg {...s}>
          <path d="M22 12h-6l-2 3h-4l-2-3H2" />
          <path d="M5.4 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.4-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.8 1.1z" />
        </svg>
      );
    case "bell":
      return (
        <svg {...s}>
          <path d="M18 9.4a6 6 0 1 0-12 0c0 4.3-1 5.6-1.8 6.5-.4.4-.1 1.1.5 1.1h14.6c.6 0 .9-.7.5-1.1-.8-.9-1.8-2.2-1.8-6.5z" />
          <path d="M10.4 19.6a1.9 1.9 0 0 0 3.2 0" />
        </svg>
      );
    case "code":
      return (
        <svg {...s}>
          <path d="M8.5 8.5 4.5 12l4 3.5M15.5 8.5l4 3.5-4 3.5" />
        </svg>
      );
    case "chat":
      return (
        <svg {...s}>
          <path d="M5 5.5h14c.8 0 1.5.7 1.5 1.5v7c0 .8-.7 1.5-1.5 1.5H9.5L5.5 19v-3H5c-.8 0-1.5-.7-1.5-1.5V7c0-.8.7-1.5 1.5-1.5z" />
        </svg>
      );
    case "wrench":
      return (
        <svg {...s}>
          <path d="M14.6 6.4a3.8 3.8 0 0 0-5 4.9l-6 6a1.6 1.6 0 0 0 2.3 2.3l6-6a3.8 3.8 0 0 0 4.9-5l-2.4 2.4-2-.5-.5-2 2.7-2.1z" />
        </svg>
      );
    case "search":
      return (
        <svg {...s}>
          <circle cx="10.5" cy="10.5" r="6.3" />
          <path d="M15.2 15.2 20 20" />
        </svg>
      );
    case "diamond":
      return (
        <svg {...s} fill="currentColor" stroke="none">
          <path d="M12 3.2 20.8 12 12 20.8 3.2 12z" />
        </svg>
      );
    case "pencil":
      return (
        <svg {...s}>
          <path d="M4 20l1.1-3.9L15.6 5.6a1.6 1.6 0 0 1 2.3 0l.5.5a1.6 1.6 0 0 1 0 2.3L7.9 18.9 4 20z" />
          <path d="M14.5 6.7l2.8 2.8" />
        </svg>
      );
    case "branch":
      return (
        <svg {...s}>
          <circle cx="7" cy="6" r="2.1" />
          <circle cx="7" cy="18" r="2.1" />
          <circle cx="17" cy="8" r="2.1" />
          <path d="M7 8.1v7.8M7 12.5c5.4 0 10-.4 10-2.4" />
        </svg>
      );
    case "arrowLeft":
      return (
        <svg {...s}>
          <path d="M19 12H5M11 6l-6 6 6 6" />
        </svg>
      );
    case "copy":
      return (
        <svg {...s}>
          <rect x="8" y="8" width="11" height="11" rx="2" />
          <path d="M5 15.5H4.8A1.8 1.8 0 0 1 3 13.7V4.8A1.8 1.8 0 0 1 4.8 3h8.9a1.8 1.8 0 0 1 1.8 1.8V5" />
        </svg>
      );
    case "refresh":
      return (
        <svg {...s}>
          <path d="M20 11a8 8 0 0 0-14.3-4.9L4 8M4 4v4h4M4 13a8 8 0 0 0 14.3 4.9L20 16M16 16h4v4" />
        </svg>
      );
    case "panelClose":
      return (
        <svg {...s}>
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <path d="M14.5 5v14M8 10l3 2-3 2" />
        </svg>
      );
    case "panelOpen":
      return (
        <svg {...s}>
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <path d="M9.5 5v14M16 10l-3 2 3 2" />
        </svg>
      );
    case "plug":
      return (
        <svg {...s}>
          <path d="M9 7V3M15 7V3M7 7h10v4a5 5 0 0 1-10 0V7zM12 16v5" />
        </svg>
      );
    case "audit":
      return (
        <svg {...s}>
          <path d="M7 4h10a2 2 0 0 1 2 2v14H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z" />
          <path d="M8.5 9h7M8.5 13h7M8.5 17H13" />
        </svg>
      );
    case "chevronRight":
      return (
        <svg {...s}>
          <path d="m9 6 6 6-6 6" />
        </svg>
      );
    case "chevronDown":
      return (
        <svg {...s}>
          <path d="m6 9 6 6 6-6" />
        </svg>
      );
    case "moreHorizontal":
      return (
        <svg {...s}>
          <circle cx="6.5" cy="12" r="1.2" fill="currentColor" stroke="none" />
          <circle cx="12" cy="12" r="1.2" fill="currentColor" stroke="none" />
          <circle cx="17.5" cy="12" r="1.2" fill="currentColor" stroke="none" />
        </svg>
      );
    case "pin":
      return (
        <svg {...s}>
          <path d="M14.2 4.8 19.2 9.8M9.2 14.4 4.7 18.9M8 8.6l7.4 7.4M8.4 8.2l2.3-3.4 8.5 8.5-3.4 2.3c-.7.5-1.6.4-2.2-.2L8.6 10.4c-.6-.6-.7-1.5-.2-2.2z" />
        </svg>
      );
    case "archive":
      return (
        <svg {...s}>
          <path d="M4.5 7.5h15M6 7.5v10.2c0 1 .8 1.8 1.8 1.8h8.4c1 0 1.8-.8 1.8-1.8V7.5M5.6 4.5h12.8c.6 0 1.1.5 1.1 1.1v1.9h-15V5.6c0-.6.5-1.1 1.1-1.1z" />
          <path d="M9.5 11.5h5" />
        </svg>
      );
    case "trash":
      return (
        <svg {...s}>
          <path d="M4.5 7h15" />
          <path d="M10 11v6M14 11v6" />
          <path d="M6.5 7l.9 12c.1.9.8 1.5 1.7 1.5h7.8c.9 0 1.6-.6 1.7-1.5l.9-12" />
          <path d="M9.2 7V4.9c0-.5.4-.9.9-.9h3.8c.5 0 .9.4.9.9V7" />
        </svg>
      );
    case "download":
      // An arrow into a tray — "this build can be fetched", the one fact the 更新中心 is about.
      return (
        <svg {...s}>
          <path d="M12 4v10.5" />
          <path d="M8 11l4 4 4-4" />
          <path d="M5 18.5h14" />
        </svg>
      );
    case "phone":
      // A handset outline: the entrance, not the platform. Drawn as a rounded body plus the
      // speaker slot so it stays recognisable at 12px (a bare rounded rect reads as a card).
      return (
        <svg {...s}>
          <rect x="7" y="2.75" width="10" height="18.5" rx="2.5" />
          <path d="M10.5 5.25h3" />
          <path d="M11 18.5h2" />
        </svg>
      );
    case "person":
      // Owner 20:5x：**员工＝人**。一个头 ＋ 一个肩膀，纯描边；
      // 12px 下仍读成"人"（不画五官、不加细节，避免缩小后糊成一团）。
      return (
        <svg {...s}>
          <circle cx="12" cy="8.25" r="3.25" />
          <path d="M5.75 19.25c0-3.1 2.8-5.25 6.25-5.25s6.25 2.15 6.25 5.25" />
        </svg>
      );
    case "globe":
      // 一个球 ＋ 一条子午线（右栏「浏览器」那扇门）。
      return (
        <svg {...s}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M3.5 12h17" />
          <path d="M12 3.5c2.3 2.4 3.5 5.3 3.5 8.5s-1.2 6.1-3.5 8.5c-2.3-2.4-3.5-5.3-3.5-8.5S9.7 5.9 12 3.5z" />
        </svg>
      );
    case "laptop":
      return (
        <svg {...s}>
          <rect x="4" y="5.5" width="16" height="11" rx="2" />
          <path d="M2.5 19h19" />
        </svg>
      );
  }
}
