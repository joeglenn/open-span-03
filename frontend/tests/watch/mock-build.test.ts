import { describe, expect, it } from "vitest";

import { mockScenarioFrom } from "@/features/watch/api";
import { MOCK_SCENARIOS } from "@/features/watch/api/mock/mockWatchApi";

import { findMockMarkers } from "../../scripts/mock-markers";

describe("mock Watch API only in mock builds (review M7)", () => {
  it("ignores ?mock= in a build without the mock", () => {
    expect(mockScenarioFrom("?mock=default", false)).toBeNull();
    expect(mockScenarioFrom("?mock=paused", false)).toBeNull();
  });

  it("picks a known scenario in a mock build and ignores unknown names", () => {
    expect(mockScenarioFrom("?mock=paused", true)).toBe("paused");
    expect(mockScenarioFrom("?mock=nope", true)).toBeNull();
    expect(mockScenarioFrom("", true)).toBeNull();
  });

  it("the bundle check finds the switch and the scenario list as a minifier writes them", () => {
    const minified = `function Ng(){let e=new URLSearchParams(window.location.search).get(\`mock\`);return Cg.find(t=>t===e)??null}var Cg=["default","empty","error","paused","offline","long"];`;
    expect(findMockMarkers(minified)).toEqual(["the ?mock= switch", "the mock scenario names"]);
    expect(findMockMarkers('const a=["Is there a person?","Are the street lights on?"]')).toEqual(["the mock demo asks"]);
  });

  it("the scenario marker follows the mock's own list", () => {
    expect(findMockMarkers(JSON.stringify(MOCK_SCENARIOS))).toContain("the mock scenario names");
  });

  it("ordinary production code has no marker", () => {
    const code = `const s=new URLSearchParams(location.search).get("window");const t=["error","paused"];x.get("mockup")`;
    expect(findMockMarkers(code)).toEqual([]);
  });
});
