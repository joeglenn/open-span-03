/*
 * A canned webcam list and the routes behind the public cams page, the link check and the
 * "Watch this" steps, for stories and component tests. The cams are ten of the shipped list
 * (demos/webcams.json: titles, places, questions and terms as they are there) plus one local
 * entry. No link here is fetched: the check is answered by `checkFor`.
 */
import type { Webcam } from "@/features/webcams/types";
import { boolSpec } from "../../../tests/watch/fixtures";
import { fakeProblem, p5Routes, type FakeReply, type FakeRoute } from "./fakeApi";

type Cam = Webcam;
type Spec = Webcam["asks"][number]["spec"];

const RAW: (Omit<Cam, "asks"> & { asks: string[] })[] = [
  {
    "id": "caltrans-us101-moorpark",
    "title": "US-101 at Moorpark Street, North Hollywood",
    "place": "North Hollywood, Los Angeles, California, USA",
    "category": "street",
    "shows": "A multi-lane freeway seen from an overpass, with the downtown skyline behind it; Caltrans logo, camera name and date and time on the picture.",
    "link": "https://wzmedia.dot.ca.gov/D7/CCTV-618.stream/playlist.m3u8",
    "link_kind": "direct",
    "source_page": "https://cwwp2.dot.ca.gov/vm/loc/d7/us101618moorparkst.htm",
    "owner": "California Department of Transportation (Caltrans), District 7",
    "terms": {
      "statement": "In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.",
      "url": "https://dot.ca.gov/conditions-of-use",
      "note": "Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission."
    },
    "terms_status": "permits",
    "checked_on": "2026-12-14",
    "caveat": "Caltrans renumbers cameras; if the stream returns 404, find the camera again on the source page.",
    "timezone": "America/Los_Angeles",
    "asks": [
      "How many cars are in view?",
      "Is the traffic stopped?",
      "Is it raining?",
      "Is there a truck in view?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "caltrans-i110-1st-st",
    "title": "I-110 at 1st Street, Downtown Los Angeles",
    "place": "Downtown Los Angeles, California, USA",
    "category": "skyline",
    "shows": "A busy freeway into downtown Los Angeles with the city towers behind; Caltrans logo, camera name and time on the picture.",
    "link": "https://wzmedia.dot.ca.gov/D7/CCTV-188.stream/playlist.m3u8",
    "link_kind": "direct",
    "source_page": "https://cwwp2.dot.ca.gov/vm/loc/d7/i1101881stst.htm",
    "owner": "California Department of Transportation (Caltrans), District 7",
    "terms": {
      "statement": "In general, information presented on this website, unless otherwise indicated, is considered in the public domain. It may be distributed or copied as permitted by law.",
      "url": "https://dot.ca.gov/conditions-of-use",
      "note": "Stated 'in general'; Caltrans also uses copyrighted data that may need extra permission."
    },
    "terms_status": "permits",
    "checked_on": "2026-12-14",
    "caveat": "Caltrans renumbers cameras; if the stream returns 404, find the camera again on the source page.",
    "timezone": "America/Los_Angeles",
    "asks": [
      "How many cars are in view?",
      "Is it raining?",
      "Is the road wet?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "nasa-iss-live",
    "title": "International Space Station, live video",
    "place": "Low Earth orbit",
    "category": "space",
    "shows": "Live video from the International Space Station: Earth, the station's own structure, sometimes a blue 'signal lost' or a NASA programme card.",
    "link": "https://www.youtube.com/watch?v=zY-ep8L9KGQ",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=zY-ep8L9KGQ",
    "owner": "NASA",
    "terms": {
      "statement": "NASA content – images, audio, video, and media files used in the rendition of 3-dimensional models, such as texture maps and polygon data in any format – generally are not subject to copyright in the United States.",
      "url": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
      "note": "Stated for NASA content in general; the feed is NASA's own YouTube stream. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "permits",
    "checked_on": "2026-12-14",
    "caveat": "Often shows a blank or a programme card while the station has no signal. YouTube restricts reading its streams by other software; you accept that when you paste it.",
    "timezone": "UTC",
    "asks": [
      "Is the Earth visible?",
      "Is it day or night on the ground?",
      "Are there clouds over the Earth?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "usfws-nctc-eagle-nest",
    "title": "Bald eagle nest, National Conservation Training Center (camera 2)",
    "place": "Shepherdstown, West Virginia, USA",
    "category": "wildlife",
    "shows": "A bald eagle nest in a tree, seen from above; infrared black-and-white at night, a date and time and the Friends of NCTC mark on the picture.",
    "link": "https://www.youtube.com/watch?v=7OFQQuyryTo",
    "link_kind": "resolved",
    "source_page": "https://www.fws.gov/story/wildlife-webcams",
    "owner": "U.S. Fish and Wildlife Service",
    "terms": {
      "statement": "All Service-owned or developed graphics are in the public domain and are copyright free to the end user.",
      "url": "https://www.fws.gov/policy-library/115fw8",
      "note": "Written about Service-owned graphics on its web pages; the feed is uploaded by the Service's own YouTube channel. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "permits",
    "checked_on": "2026-12-14",
    "caveat": "The nest is often empty, especially out of the nesting season. YouTube restricts reading its streams by other software; you accept that when you paste it.",
    "timezone": "America/New_York",
    "asks": [
      "Is an eagle in the nest?",
      "How many eagles are in view?",
      "Is the nest empty?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "cornell-feederwatch-sapsucker",
    "title": "Cornell Lab FeederWatch Cam, Sapsucker Woods",
    "place": "Ithaca, New York, USA",
    "category": "bird",
    "shows": "Four hanging feeders and a platform feeder in a woodland garden; black-and-white infrared at night, with the Cornell Lab mark and a date and time.",
    "link": "https://www.youtube.com/watch?v=x10vL6_47Dw",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=x10vL6_47Dw",
    "owner": "Cornell Lab of Ornithology",
    "terms": {
      "statement": "By using the All About Birds live cams page, you also agree to accept the terms of use for Youtube API service.",
      "url": "https://www.birds.cornell.edu/home/terms-of-use/",
      "note": "Cornell's terms limit downloading to 'personal and noncommercial use' where content is offered for download; they do not mention viewing by software. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "unclear",
    "checked_on": "2026-12-14",
    "caveat": "Dark and empty at night; busiest at dawn.",
    "timezone": "America/New_York",
    "asks": [
      "Is a bird at the feeder?",
      "How many birds are in view?",
      "Is it dark?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "okaukuejo-waterhole",
    "title": "Okaukuejo Waterhole, Etosha National Park",
    "place": "Etosha, Namibia",
    "category": "wildlife",
    "shows": "A floodlit waterhole on pale gravel with a dark pool under a deep blue pre-dawn sky; time stamp; no animal in view when seen.",
    "link": "https://www.youtube.com/watch?v=JMMoRwYo5kE",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=JMMoRwYo5kE",
    "owner": "Namibia Wildlife Resorts",
    "terms": {
      "statement": "(b) using any data mining, robots or similar data gathering or extraction methods;",
      "url": "https://www.nwr.com.na/terms-and-conditions/",
      "note": "Website terms: personal and non-commercial purposes only; framing is also barred. How far they reach the YouTube feed is not stated. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "restricts",
    "checked_on": "2026-12-14",
    "caveat": "At night it is floodlit; elephants, rhino and lions come at night in the dry season.",
    "timezone": "Africa/Windhoek",
    "asks": [
      "Is an animal at the waterhole?",
      "How many animals are in view?",
      "Is it dark?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "monterey-jelly-cam",
    "title": "Jelly Cam, Monterey Bay Aquarium",
    "place": "Monterey, California, USA",
    "category": "aquarium",
    "shows": "Orange sea nettles drifting in bright blue water, the Monterey Bay Aquarium mark.",
    "link": "https://www.youtube.com/watch?v=eQ_foBERmzA",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=eQ_foBERmzA",
    "owner": "Monterey Bay Aquarium",
    "terms": {
      "statement": "Refrain from accessing the Online Services other than through the interface we provide—including, but not limited to, by using any robot, spider, scraper, or other automated means",
      "url": "https://www.montereybayaquarium.org/about-us/terms-of-use",
      "note": "The aquarium offers the cams for free public viewing on its live cams page, for private, non-commercial use; the cam itself runs on YouTube. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "restricts",
    "checked_on": "2026-12-14",
    "caveat": "Live 7 a.m.-7 p.m. Pacific; outside those hours the stream shows a recording.",
    "timezone": "America/Los_Angeles",
    "asks": [
      "Is a jellyfish in view?",
      "How many jellyfish are in view?",
      "Is the water blue?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "vrf-flagstaff",
    "title": "Flagstaff, Arizona (Virtual Railfan)",
    "place": "Flagstaff, Arizona, USA",
    "category": "rail",
    "shows": "Railway tracks and a platform in a town at night, bare trees, street lights; Virtual Railfan overlay with local time.",
    "link": "https://www.youtube.com/watch?v=7xdHH9KMSVk",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=7xdHH9KMSVk",
    "owner": "Virtual Railfan, Inc.",
    "terms": {
      "statement": "Recording, duplication, distribution or re-streaming Virtual Railfan, Inc. content is strictly prohibited without prior consent of Virtual Railfan.",
      "url": "https://virtualrailfan.com/duplication-policy/web",
      "note": "Open-Span-03 does not re-stream; it records only what you set up. Watching by software is not named, but recording and duplication are. Screenshots with attribution are allowed. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "restricts",
    "checked_on": "2026-12-14",
    "caveat": "Trains pass at long intervals.",
    "timezone": "America/Phoenix",
    "asks": [
      "Is a train in view?",
      "Is a train passing?",
      "Is it dark?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "lax-runways-24-25",
    "title": "LAX Airport Action, Runways 24L and 24R",
    "place": "Los Angeles, California, USA",
    "category": "airport",
    "shows": "The Los Angeles airfield at night, runway lights, a lit airliner on the ground, a departure board banner (H Hotel Los Angeles, Airline Videos Live).",
    "link": "https://www.youtube.com/watch?v=n4I0d44oBEs",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=n4I0d44oBEs",
    "owner": "AirlineVideosLive+",
    "terms": {
      "statement": "access the Service using any automated means (such as robots, botnets or scrapers) except (a) in the case of public search engines, in accordance with YouTube’s robots.txt file; or (b) with YouTube’s prior written permission",
      "url": "https://www.youtube.com/t/terms",
      "note": "No terms page found on the owner's site (its FAQ was read). The quote is from YouTube's terms, which apply to this feed."
    },
    "terms_status": "unclear",
    "checked_on": "2026-12-14",
    "caveat": "Overlay banners cover the lower part of the picture.",
    "timezone": "America/Los_Angeles",
    "asks": [
      "Is an airplane in view?",
      "Is a plane taking off?",
      "How many planes are in view?"
    ],
    "source": "shipped",
    "note": null
  },
  {
    "id": "earthcam-times-square-north",
    "title": "EarthCam: Times Square North",
    "place": "New York, New York, USA",
    "category": "street",
    "shows": "The red steps of Times Square crowded with people, taxis and bright billboards, seen from above; shown in daylight and at night.",
    "link": "https://www.youtube.com/watch?v=ZxCeWQ3Lcig",
    "link_kind": "resolved",
    "source_page": "https://www.youtube.com/watch?v=ZxCeWQ3Lcig",
    "owner": "EarthCam, Inc.",
    "terms": {
      "statement": "no copying, redistribution, retransmission, publication or commercial exploitation of downloaded material will be permitted without the express written permission of EarthCam and the copyright owner.",
      "url": "https://www.earthcam.com/myearthcam/tos.php",
      "note": "Members may download one copy for personal, non-commercial home use only. YouTube's terms also apply to this feed and bar automated access without YouTube's written permission."
    },
    "terms_status": "restricts",
    "checked_on": "2026-12-14",
    "caveat": "None known.",
    "timezone": "America/New_York",
    "asks": [
      "How many people are in view?",
      "Is it crowded?",
      "Is it raining?"
    ],
    "source": "shipped",
    "note": null
  }
];

export const SAMPLE_CAMS: Cam[] = [
  ...RAW.map((c) => ({ ...c, asks: c.asks.map((question) => ({ question, spec: boolSpec({ probe: question }) as unknown as Spec })) })),
  {
    id: "my-feeder",
    title: "My bird feeder",
    place: "Somewhere in Alberta, Canada",
    category: "bird",
    shows: "A feeder on a fence post, seen from the kitchen window.",
    link: "https://www.youtube.com/watch?v=abcdefghijk",
    link_kind: "resolved",
    terms_status: "unclear",
    timezone: "America/Edmonton",
    asks: [{ question: "Is a bird at the feeder?", spec: boolSpec({ probe: "Is a bird at the feeder?" }) as unknown as Spec }],
    source: "local",
    note: null,
  },
];

export const SAMPLE_PROBLEMS = [
  { file: "my-cams.json", entry: 2, id: "broken-cam", error: "asks: at least one question is needed" },
  { file: "old-list.json", entry: null, id: null, error: "not valid JSON (line 3)" },
];

export type CheckResult = {
  ok: boolean;
  link_kind: "direct" | "resolved" | null;
  title: string | null;
  live: boolean | null;
  width: number | null;
  height: number | null;
  extractor: string | null;
  resolved_at: string | null;
  problem: { code: string; detail: string; raw?: string | null; retry_after_s?: number | null } | null;
};

export const CHECK_OK_DIRECT: CheckResult = { ok: true, link_kind: "direct", title: null, live: null, width: 1280, height: 720, extractor: null, resolved_at: null, problem: null };
export const CHECK_OK_PAGE: CheckResult = {
  ok: true, link_kind: "resolved", title: "NASA: ISS live views of Earth", live: true, width: 1920, height: 1080, extractor: "Youtube", resolved_at: "2026-12-10T12:00:00Z", problem: null,
};
export const CHECK_ENDED: CheckResult = {
  ok: false, link_kind: null, title: "Harbour cam (stream ended)", live: false, width: null, height: null, extractor: "Youtube", resolved_at: null,
  problem: { code: "feed_ended", detail: "The live broadcast has ended.", raw: "ERROR: [youtube] abcdefghijk: This live stream recording is not available.", retry_after_s: null },
};
export const CHECK_NO_RESOLVER: CheckResult = {
  ok: false, link_kind: null, title: null, live: null, width: null, height: null, extractor: null, resolved_at: null,
  problem: { code: "resolver_missing", detail: "The link resolver is not installed on this server.", raw: null, retry_after_s: null },
};
export const CHECK_UNSUPPORTED: CheckResult = {
  ok: false, link_kind: null, title: null, live: null, width: null, height: null, extractor: null, resolved_at: null,
  problem: { code: "unsupported_link", detail: "That page has no video stream Open-Span-03 can find.", raw: null, retry_after_s: null },
};

export function defaultCheck(uri: string): FakeReply {
  if (uri.includes("ended")) return { status: 200, body: CHECK_ENDED };
  if (uri.includes("nolookup")) return { status: 200, body: CHECK_NO_RESOLVER };
  if (/page\.html|about/.test(uri)) return { status: 200, body: CHECK_UNSUPPORTED };
  if (/youtube\.com|youtu\.be/.test(uri)) return { status: 200, body: CHECK_OK_PAGE };
  return { status: 200, body: CHECK_OK_DIRECT };
}

export type WebcamFake = FakeRoute & { calls: { method: string; url: string; body: unknown }[] };

/** Routes for the cams page, the link check, and Watch this. `failAsk`: the nth question add fails. */
export function webcamRoutes(
  options: { scenario?: "data" | "empty" | "error" | "loading"; problems?: boolean; check?: (uri: string) => FakeReply; failAsk?: number; failStart?: boolean; takenNames?: string[] } = {},
): WebcamFake {
  const base = p5Routes(options.scenario === "empty" || options.scenario === "error" || options.scenario === "loading" ? "data" : "data");
  const calls: WebcamFake["calls"] = [];
  let asks = 0;
  const route: FakeRoute = (method, url, body) => {
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] ?? "";
    if (path === "/api/v1/webcams" && method === "GET") {
      if (options.scenario === "loading") return { status: 200, body: [], delayMs: 3_600_000 };
      if (options.scenario === "error") return { status: 503, body: fakeProblem(503, "service.unavailable", "The server is not ready") };
      return { status: 200, body: options.scenario === "empty" ? [] : SAMPLE_CAMS };
    }
    if (path === "/api/v1/webcams/problems" && method === "GET") return { status: 200, body: options.problems ? SAMPLE_PROBLEMS : [] };
    if (path === "/api/v1/streams/resolve-check" && method === "POST") {
      calls.push({ method, url, body });
      return (options.check ?? defaultCheck)((body as { uri: string }).uri);
    }
    if (path === "/api/v1/streams" && method === "POST") {
      calls.push({ method, url, body });
      return { status: 201, body: { id: "s-new", name: (body as { name: string }).name, kind: "http", has_uri: true, cadence_preset: "balanced", retention_days: null, schedule: null, created_at: "2026-12-10T12:00:00Z", detail: "standard", detail_in_effect: "standard" } };
    }
    if (/^\/api\/v1\/streams\/[^/]+\/asks$/.test(path) && method === "POST") {
      calls.push({ method, url, body });
      asks += 1;
      if (options.failAsk === asks) return { status: 422, body: fakeProblem(422, "request.invalid", "Invalid request", "the question could not be compiled") };
      return { status: 201, body: { id: `a-${String(asks)}`, stream_id: "s-new", ...(body as object), position: asks, created_at: "2026-12-10T12:00:00Z" } };
    }
    if (/^\/api\/v1\/streams\/[^/]+\/start$/.test(path) && method === "POST") {
      calls.push({ method, url, body });
      if (options.failStart) return { status: 503, body: fakeProblem(503, "service.unavailable", "Cannot start", "the fast endpoint is down") };
      return { status: 200, body: { stream_id: "s-new", run_id: "r-new", mode: "live", state: "starting", reason: null, reason_code: null, detail: null, raw: null, notes: [], source_kind: "http", followable: true, stats: {}, demand_hz: 0, effective_hz: 0, answers_hz: 0, capacity_hz: null, dropped_rows: 0, head_ms: 0 } };
    }
    if (path === "/api/v1/streams" && method === "GET" && options.takenNames) {
      return { status: 200, body: options.takenNames.map((name, i) => ({ id: `s-t${String(i)}`, name, kind: "http", has_uri: true, cadence_preset: "balanced", retention_days: null, schedule: null, created_at: "2026-12-09T12:00:00Z" })) };
    }
    return base(method, url, body);
  };
  return Object.assign(route, { calls });
}
