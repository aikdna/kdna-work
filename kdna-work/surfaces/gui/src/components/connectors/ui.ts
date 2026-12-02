// Shared style grammar for the Connectors surfaces (UX-DECISIONS §21): macOS
// System-Settings-style grouped inset lists — quiet rows, hairline separators,
// pill buttons, small status tags. Mirrors ui-mocks/connectors-redesign.html.
//
// Design-token alignment (#3, second half): sizes/spacing ride the M1 token
// utilities — text-body/text-caption for the four-tier scale, t1..t12 for the
// 4px grid, rounded-tok/tokmd/tokcard/pill for radius, duration-fast + ease-tok
// for motion. Off-grid legacy values converged (10px→t2, 6px→t2, 2px→t1).
// GRP rides rounded-tokcard (the M1 card radius token). designTokens.test.ts
// ratchets this file: raw text-[Npx] must not come back.

/** Grouped inset list container; children separate with hairlines. */
export const GRP = "rounded-tokcard border border-line bg-panel divide-y divide-line overflow-hidden";

/** One list row: 44px minimum (ergonomic tap-target constant — on the 4px
 *  grid but not a named token step), comfortable gaps. */
export const ROW = "flex items-center gap-t3 px-t4 py-t2 min-h-[44px]";

/** Sentence-case section header above a group. */
export const GRP_H = "text-caption font-semibold text-muted px-t4 mt-t6 mb-t2";

/** Quiet footnote under a group. */
export const FOOT = "text-caption text-faint px-t4 pt-t2";

export const PILL_ACCENT =
  "text-caption font-medium px-t3 py-t2 rounded-pill bg-accent text-white shrink-0 disabled:opacity-50 transition-colors duration-fast ease-tok";
export const PILL_QUIET =
  "text-caption font-medium px-t3 py-t2 rounded-pill bg-paper border border-line text-accent shrink-0 hover:border-lineStrong transition-colors duration-fast ease-tok";
export const PILL_LINE =
  "text-caption font-medium px-t3 py-t2 rounded-pill border border-lineStrong text-ink shrink-0 hover:bg-paper transition-colors duration-fast ease-tok";

export const TAG_ACCENT =
  "text-caption font-semibold px-t2 py-t1 rounded-tok bg-accentSoft text-accent shrink-0";
export const TAG_WARN =
  "text-caption font-semibold px-t2 py-t1 rounded-tok bg-warnSoft text-warnInk shrink-0";
export const TAG_QUIET =
  "text-caption font-semibold px-t2 py-t1 rounded-tok bg-paper border border-line text-muted shrink-0";

/** Status chip variants for the Connected list. */
export const CHIP_OK =
  "text-caption font-medium px-t2 py-t1 rounded-pill bg-okSoft text-ok border border-okLine shrink-0";
export const CHIP_WARN =
  "text-caption font-medium px-t2 py-t1 rounded-pill bg-warnSoft text-warnInk border border-warnInk/20 shrink-0";
export const CHIP_OFF =
  "text-caption font-medium px-t2 py-t1 rounded-pill bg-paper text-muted border border-lineStrong shrink-0";

/** Small × affordance (danger on hover — semantic token, never a raw scale). */
export const XBTN = "text-faint hover:text-danger shrink-0 leading-none transition-colors duration-fast ease-tok";
