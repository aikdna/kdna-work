// Shared style constants for the KDNA surfaces (kdna work fork).
//
// These five KDNA components (Panel / Welcome / CreateForm / McpPanel /
// LineageView) previously each re-defined the same BTN/CARD/INPUT/LABEL
// strings locally, which drifted: KdnaPanel used a compact button while the
// others used a larger one, so sibling buttons on the same screen rendered at
// two different sizes. This module is the single source of truth for the KDNA
// visual language.
//
// Scope note (fork governance): upstream OpenWorker components keep their own
// local constants — we deliberately do NOT touch them, so upstream merges stay
// clean. This module serves only the KDNA fork surfaces.
//
// The values intentionally mirror the upstream Tailwind idiom (bg-panel /
// bg-paper / border-line / text-ink / text-muted / text-faint / bg-accent) so
// the KDNA surfaces read as native to the app, in both light and dark themes.
//
// ---- design-token alignment (M1 → #3) ---------------------------------------
// Sizes/spacing/motion below ride the M1 token utilities instead of ad-hoc px:
//   type     → text-display / text-title / text-body / text-caption (4 tiers,
//              the old 7-step 28/20/15/13/12/11 scale converges onto them:
//              28→display · 20→title · 15+13→body · 12+11→caption)
//   spacing  → t1..t12 (strict 4px grid; 6px→t2, 14px→t4)
//   radius   → rounded-tok (8) / rounded-tokmd (12) / rounded-tokcard (14,
//              the card idiom) / rounded-pill
//   motion   → duration-fast/base + ease-tok (≤200ms by design brief)
// designTokens.test.ts ratchets the migrated surfaces: raw text-[Npx] must not
// come back.

// -- Surfaces ---------------------------------------------------------------

/** Card container — the canonical KDNA panel card. (rounded-tokcard = repo-wide
 *  card idiom, M1 radius token.) */
export const CARD = "rounded-tokcard border border-line bg-panel";

/** Quiet content row inside a card (library rows, facet rows, tool shelf). */
export const ROW_CARD =
  "flex items-center gap-t2 px-t3 py-t2 rounded-tok border border-line bg-panel text-body";

// -- Buttons ----------------------------------------------------------------
// One canonical size for every KDNA button: text-body / px-t4 / py-t2. This is
// the size the majority of the components already used; KdnaPanel's compact
// variant was the outlier and is unified onto this.

/** Secondary / neutral button. */
export const BTN =
  "text-body px-t4 py-t2 rounded-tok border border-line bg-paper text-ink " +
  "hover:border-accent active:scale-[0.98] shrink-0 disabled:opacity-40 " +
  "disabled:pointer-events-none transition-all duration-fast ease-tok";

/** Primary call-to-action button. */
export const BTN_ACCENT =
  "text-body font-medium px-t4 py-t2 rounded-tok bg-accent text-white " +
  "hover:opacity-90 active:scale-[0.98] shrink-0 disabled:opacity-40 " +
  "disabled:pointer-events-none transition-all duration-fast ease-tok";

/** Destructive button (deactivate / remove). */
export const BTN_DANGER =
  "text-body px-t4 py-t2 rounded-tok border border-danger/40 bg-paper text-danger " +
  "hover:border-danger active:scale-[0.98] shrink-0 disabled:opacity-40 " +
  "disabled:pointer-events-none transition-all duration-fast ease-tok";

/** Compact secondary action (goal/subagent task cards: pause/resume/cancel). */
export const BTN_COMPACT =
  "text-caption px-t2 py-t1 rounded-tok border border-line bg-paper text-muted " +
  "hover:text-ink transition-colors duration-fast ease-tok";

/** Compact destructive action — hover uses the semantic danger token, never a
 *  raw Tailwind color scale (palette discipline, scripts/design_audit.cjs). */
export const BTN_COMPACT_DANGER =
  "text-caption px-t2 py-t1 rounded-tok border border-line bg-paper text-muted " +
  "hover:text-danger transition-colors duration-fast ease-tok";

// -- Form -------------------------------------------------------------------

/** Text input / textarea. */
export const INPUT =
  "w-full text-body px-t3 py-t2 rounded-tok border border-line bg-paper text-ink " +
  "placeholder:text-faint focus:outline-none focus:border-accent transition-colors duration-fast ease-tok";

/** Field label (small caps). */
export const LABEL =
  "text-caption font-semibold text-muted uppercase tracking-wider mb-t1 block";

/** Helper / hint text under a field (readable — hints carry real guidance). */
export const HINT = "text-caption text-muted mt-t1";

// -- Badges -----------------------------------------------------------------
// Status badges use the base semantic palette (ok / danger / warn / teal) so
// they stay on the design-token system and adapt to light/dark automatically.
// No raw Tailwind color scales (emerald/red/amber/sky) — those drift off the
// palette (caught by scripts/design_audit.cjs).

/** Badge base — append a tone from BADGE_TONES. */
export const BADGE = "text-caption font-semibold px-t2 py-t1 rounded-tok";

/** Semantic badge tones (soft fill + readable ink text, light/dark safe). */
export const BADGE_TONES = {
  /** active / success / ok */
  success: "bg-okSoft text-ok",
  /** error / failure */
  danger: "bg-dangerSoft text-danger",
  /** warning / needs-review / not-installable */
  warning: "bg-warnSoft text-warnInk",
  /** informational / derived / connector */
  info: "bg-tealSoft text-tealInk",
  /** neutral / disabled / unknown */
  neutral: "bg-line text-muted",
} as const;

export type BadgeTone = keyof typeof BADGE_TONES;

// -- Status dots ------------------------------------------------------------

/** Live status dot — bright green for small indicators (base --ok-dot). */
export const DOT_OK = "bg-okDot";
/** Failure status dot. */
export const DOT_DANGER = "bg-danger";

// -- Type scale --------------------------------------------------------------
// The KDNA surfaces previously mixed 13 ad-hoc font sizes (8.5–30px); M1's
// token scale converges them onto FOUR tiers (styles.css --text-*). Within a
// tier, hierarchy comes from color/weight/mono — not from new sizes. The
// ratchet in designTokens.test.ts keeps raw px from creeping back.

/** 40px — welcome hero title (Manrope). */
export const T_DISPLAY = "font-brand text-display font-bold";
/** 24px — panel / view title (Manrope). */
export const T_TITLE = "font-brand text-title font-bold";
/** 14px semibold — card / section heading. */
export const T_HEADING = "text-body font-semibold";
/** 14px — body, buttons, form fields. */
export const T_BODY = "text-body";
/** 12px — secondary notes, metadata. */
export const T_CAPTION = "text-caption";
/** 12px — field labels, badges (semibold, wider tracking). */
export const T_LABEL = "text-caption font-semibold tracking-[0.04em]";

// -- Skeletons ---------------------------------------------------------------
// Loading placeholders that mirror the layout they replace (status banner,
// asset rows, checklist rows). Pulse animation matches the app's existing
// loading idiom (KdnaPanel's "running" card uses animate-pulse). Uses the
// `line` token so the tint adapts to light/dark (no raw neutral scale).

/** Skeleton block — size with the caller's width/height utilities. */
export const SKEL = "rounded-tok bg-line animate-pulse";
