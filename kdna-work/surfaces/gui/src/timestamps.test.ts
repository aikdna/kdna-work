import { expect, it } from "vitest";
import { parseSessionTimestamp } from "./timestamps";

it.each(["2026-09-29 01:00:00", "2026-09-29T01:00:00Z", "2026-09-29T09:00:00+08:00"])(
  "preserves the UTC instant for session timestamp %s", value => {
    expect(parseSessionTimestamp(value)).toBe(Date.UTC(2026, 8, 29, 1));
  },
);
it("keeps fractional seconds and does not fabricate missing or invalid times", () => {
  expect(parseSessionTimestamp("2026-09-29 01:00:00.125")).toBe(Date.UTC(2026, 8, 29, 1, 0, 0, 125));
  for (const value of [undefined, null, "", "not-a-timestamp"]) {
    expect(Number.isNaN(parseSessionTimestamp(value))).toBe(true);
  }
});
