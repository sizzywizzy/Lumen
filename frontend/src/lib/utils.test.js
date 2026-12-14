/**
 * The words and figures every screen puts on a status, a fee or a date.
 *
 * The backend speaks in literals like FLAGGED_ACTION_REQUIRED; a producer
 * reads "Needs attention". A literal the frontend has never seen must still
 * come out as words, never as a raw constant or an empty pill.
 */
import { describe, expect, it } from "vitest";

import {
  clampPercent, clockTime, cn, compactMoney, initials, money, roleLabel, shortDate,
  statusLabel, statusTone,
} from "./utils.js";

describe("status words", () => {
  it("says what a producer would say", () => {
    expect(statusLabel("LOCKED")).toBe("Top pick");
    expect(statusLabel("DISQUALIFIED")).toBe("Ruled out");
    expect(statusLabel("FLAGGED_ACTION_REQUIRED")).toBe("Needs attention");
  });

  it("turns a status it has never seen into a sentence, not a constant", () => {
    expect(statusLabel("SOME_NEW_STATE")).toBe("Some new state");
    expect(statusLabel("on-hold")).toBe("On hold");
    expect(statusLabel(undefined)).toBe("");
  });

  it("gives every status a tone, and an unknown one a neutral tone", () => {
    expect(statusTone("CLEARED")).toBe("ok");
    expect(statusTone("PR_REVIEW")).toBe("warn");
    expect(statusTone("BLOCKED")).toBe("bad");
    expect(statusTone("SOME_NEW_STATE")).toBe("neutral");
  });

  it("capitalises a role", () => {
    expect(roleLabel("producer")).toBe("Producer");
  });
});

describe("money", () => {
  it("rounds to whole dollars with separators", () => {
    expect(money(250000)).toBe("$250,000");
    expect(money(1234.6)).toBe("$1,235");
  });

  it("reads a missing or unparseable fee as zero rather than NaN", () => {
    expect(money(undefined)).toBe("$0");
    expect(money("not a number")).toBe("$0");
    expect(compactMoney(null)).toBe("$0");
  });

  it("shortens large figures for tight cells", () => {
    expect(compactMoney(1_200_000)).toBe("$1.2M");
    expect(compactMoney(340_000)).toBe("$340k");
    expect(compactMoney(940)).toBe("$940");
    expect(compactMoney(-25_000)).toBe("$-25k");
  });
});

describe("meters", () => {
  it("keeps a percentage on the bar", () => {
    expect(clampPercent(140)).toBe(100);
    expect(clampPercent(-5)).toBe(0);
    expect(clampPercent(62.5)).toBe(62.5);
  });

  it("draws an empty bar for something that is not a number", () => {
    expect(clampPercent("n/a")).toBe(0);
    expect(clampPercent(Infinity)).toBe(0);
  });
});

describe("names and dates", () => {
  it("takes two initials at most", () => {
    expect(initials("ana de armas")).toBe("AD");
    expect(initials("Zendaya")).toBe("Z");
    expect(initials("")).toBe("");
    expect(initials(null)).toBe("");
  });

  it("reads a bare date as that calendar day in any timezone", () => {
    expect(shortDate("2026-09-01")).toBe("Sep 1, 2026");
    expect(shortDate("2026-12-31")).toBe("Dec 31, 2026");
  });

  it("hands back what it cannot parse instead of 'Invalid Date'", () => {
    expect(shortDate("next Tuesday")).toBe("next Tuesday");
    expect(shortDate("")).toBe("");
  });

  it("shows a timestamp's own clock time, not the reader's", () => {
    expect(clockTime("2026-09-04T10:42:07Z")).toBe("10:42:07");
    expect(clockTime("garbage")).toBe("--:--:--");
    expect(clockTime(undefined)).toBe("--:--:--");
  });
});

describe("cn", () => {
  it("joins the class names that are set", () => {
    expect(cn("btn", false, undefined, "btn--primary", "")).toBe("btn btn--primary");
  });
});
