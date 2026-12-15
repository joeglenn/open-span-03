import { describe, expect, it } from "vitest";

import { withMaxPx } from "@/lib/thumbnail";

describe("max_px thumbnails", () => {
  it("adds max_px to API pictures, once, and leaves other addresses alone", () => {
    expect(withMaxPx("/api/v1/frames/f.jpg", 640)).toBe("/api/v1/frames/f.jpg?max_px=640");
    expect(withMaxPx("/api/v1/frames/f.jpg?x=1", 240)).toBe("/api/v1/frames/f.jpg?x=1&max_px=240");
    expect(withMaxPx("/api/v1/frames/f.jpg?max_px=96", 240)).toBe("/api/v1/frames/f.jpg?max_px=96");
    expect(withMaxPx("https://elsewhere.example/a.jpg", 240)).toBe("https://elsewhere.example/a.jpg");
    expect(withMaxPx("/api/v1/frames/f.jpg", undefined)).toBe("/api/v1/frames/f.jpg");
    expect(withMaxPx(null, 100)).toBeNull();
  });
});
