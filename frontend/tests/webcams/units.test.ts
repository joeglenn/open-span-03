import { describe, expect, it } from "vitest";

import { isLinkCode, linkProblemText, rateLimitedText, sizeText } from "@/features/webcams/linkAdvice";
import { looksLikeLink } from "@/features/webcams/useLinkCheck";
import { categoriesOf, dayNight, filterCams, freeName, groupByCategory, localTimeAt, NO_FILTERS } from "@/features/webcams/webcams";
import { SAMPLE_CAMS } from "@/stories/fixtures/webcam-data";
import { cameraTrouble, healthState, highDetailFallback } from "@/features/monitors/health";
import { detailLabel, highDetailView, onlyHighDetailTrouble } from "@/features/detail/highDetail";

describe("link advice", () => {
  it("uses the server's sentence and adds the next step from the code", () => {
    const t = linkProblemText({ code: "feed_ended", detail: "The live broadcast has ended." });
    expect(t.sentence).toBe("The live broadcast has ended.");
    expect(t.todo).toMatch(/live now/);
    expect(linkProblemText({ code: "resolver_missing", detail: "" }).todo).toMatch(/openspan03\[webcams\]/);
    expect(linkProblemText({ code: "never_heard_of_it", detail: "" }).sentence).toMatch(/cannot be watched/);
  });

  it("knows every link reason code of docs/sources.md and treats them as the camera side", () => {
    for (const code of ["resolver_missing", "resolver_failed", "resolver_timeout", "resolver_busy", "resolver_rate_limited", "unsupported_link", "site_not_allowed", "no_live_format", "feed_ended", "feed_scheduled", "feed_not_live", "feed_private", "feed_removed", "feed_geo_blocked", "feed_login_required", "link_expired", "blocked", "unreachable"]) {
      expect(isLinkCode(code), code).toBe(true);
      expect(cameraTrouble(code), code).toBe(true);
    }
    expect(isLinkCode("fast_endpoint_down")).toBe(false);
    expect(cameraTrouble("high_detail_unavailable")).toBe(false);
  });

  it("says the 429's wait, and the picture size only when read", () => {
    expect(rateLimitedText(12)).toContain("12 s");
    expect(rateLimitedText(undefined)).toMatch(/Wait a moment/);
    expect(sizeText(1280, 720)).toBe("1280 × 720");
    expect(sizeText(null, null)).toBeNull();
  });

  it("only sends something that looks like a link", () => {
    expect(looksLikeLink("https://example.com/a")).toBe(true);
    expect(looksLikeLink("  rtsp://cam/1 ")).toBe(true);
    expect(looksLikeLink("rtsp://")).toBe(false);
    expect(looksLikeLink("example.com")).toBe(false);
    expect(looksLikeLink("https://a b")).toBe(false);
  });
});

describe("the cams list", () => {
  it("filters by kind, terms and every word of a search", () => {
    expect(filterCams(SAMPLE_CAMS, NO_FILTERS)).toHaveLength(SAMPLE_CAMS.length);
    expect(filterCams(SAMPLE_CAMS, { ...NO_FILTERS, category: "bird" }).every((c) => c.category === "bird")).toBe(true);
    expect(filterCams(SAMPLE_CAMS, { ...NO_FILTERS, terms: "restricts" }).every((c) => c.terms_status === "restricts")).toBe(true);
    const hit = filterCams(SAMPLE_CAMS, { ...NO_FILTERS, query: "moorpark freeway" });
    expect(hit.map((c) => c.id)).toEqual(["caltrans-us101-moorpark"]);
    expect(filterCams(SAMPLE_CAMS, { ...NO_FILTERS, query: "zzzz" })).toEqual([]);
  });

  it("groups by category, the biggest group first, and counts them", () => {
    const groups = groupByCategory(SAMPLE_CAMS);
    expect(groups.reduce((n, g) => n + g.cams.length, 0)).toBe(SAMPLE_CAMS.length);
    expect(categoriesOf(SAMPLE_CAMS)[0]?.count).toBeGreaterThanOrEqual(categoriesOf(SAMPLE_CAMS)[1]?.count ?? 0);
  });

  it("gives the time there and a day or night hint from the time zone", () => {
    const noonUtc = Date.UTC(2026, 11, 10, 12, 0);
    expect(localTimeAt("America/Los_Angeles", noonUtc)).toEqual({ text: "04:00", hour: 4 });
    expect(localTimeAt("Asia/Tokyo", noonUtc)).toEqual({ text: "21:00", hour: 21 });
    expect(localTimeAt(null, noonUtc)).toBeNull();
    expect(localTimeAt("Not/AZone", noonUtc)).toBeNull();
    expect(dayNight(4)).toBe("night");
    expect(dayNight(6)).toBe("day");
    expect(dayNight(18)).toBe("day");
    expect(dayNight(19)).toBe("night");
  });

  it("names a new stream after the cam and numbers it when the name is taken", () => {
    expect(freeName("Cam", [])).toBe("Cam");
    expect(freeName("Cam", ["Cam"])).toBe("Cam (2)");
    expect(freeName("Cam", ["Cam", "Cam (2)"])).toBe("Cam (3)");
  });
});

describe("high detail wording", () => {
  it("labels what is in effect, and what is set but not available", () => {
    expect(detailLabel("standard", "standard")).toBeNull();
    expect(detailLabel("high", "high")).toBe("High detail");
    expect(detailLabel("high", "standard")).toBe("High detail (not available: using standard)");
  });

  it("says the server's state on its own row: not set up, asleep (normal), ready, not answering", () => {
    expect(highDetailView(undefined).label).toBe("Not set up");
    expect(highDetailView({ configured: false, sleeping: false }).label).toBe("Not set up");
    expect(highDetailView({ configured: true, sleeping: true, reachable: true }).label).toBe("Asleep (normal)");
    expect(highDetailView({ configured: true, sleeping: false, reachable: true }).label).toBe("Ready");
    const down = highDetailView({ configured: true, sleeping: false, reachable: false });
    expect(down).toMatchObject({ label: "Not answering", tone: "down" });
    // Asleep and not set up are never red.
    expect(highDetailView({ configured: true, sleeping: true, reachable: true }).tone).not.toBe("down");
    expect(highDetailView({ configured: false, sleeping: false }).tone).not.toBe("down");
  });

  it("a stream degraded only by the High detail server is still running, not a failing camera", () => {
    expect(onlyHighDetailTrouble("high_detail_unavailable", [{ code: "high_detail_unavailable" }])).toBe(true);
    expect(onlyHighDetailTrouble("high_detail_unavailable", [{ code: "deep_down" }])).toBe(false);
    expect(onlyHighDetailTrouble("unreachable")).toBe(false);
    const health = { state: "degraded", reason: "high_detail_unavailable" } as const;
    expect(highDetailFallback(health)).toBe(true);
    expect(healthState({ ...health } as never)).toEqual({ tone: "ok", label: "Running (standard detail)" });
  });
});
