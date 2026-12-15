import {
  Activity,
  BellRing,
  Brain,
  Cctv,
  LayoutDashboard,
  LayoutTemplate,
  Library,
  Radio,
  type LucideIcon,
} from "lucide-react";

export type Section = {
  path: string;
  label: string;
  icon: LucideIcon;
  /** One line under the page title. */
  summary: string;
  empty: { title: string; body: string };
};

/** The top-level screens, in nav order. */
export const SECTIONS: readonly Section[] = [
  {
    path: "/",
    label: "Overview",
    icon: LayoutDashboard,
    summary: "What Open-Span-03 is watching right now, and how much it has done.",
    empty: { title: "", body: "" },
  },
  {
    path: "/live",
    label: "Live",
    icon: Radio,
    summary: "Watch a stream and see every answer as it changes.",
    empty: {
      title: "Nothing is being watched yet",
      body: "Add a camera, a video file or your screen, then ask questions about it in plain English. Answers, heatmaps and the decision ribbon appear here.",
    },
  },
  {
    path: "/monitors",
    label: "Monitors",
    icon: Cctv,
    summary: "Cameras that are watched by themselves, with their schedules and health.",
    empty: {
      title: "No monitors yet",
      body: "A monitor keeps asking its questions on a schedule and raises an alert when an answer changes.",
    },
  },
  {
    path: "/library",
    label: "Library",
    icon: Library,
    summary: "Uploaded files and past runs, each with its decision ribbon.",
    empty: {
      title: "The library is empty",
      body: "Files you upload and runs you finish are kept here, so you can scrub back through what was decided and why.",
    },
  },
  {
    path: "/templates",
    label: "Templates",
    icon: LayoutTemplate,
    summary: "Sets of questions for a kind of camera: pick one, paste your own stream link, and the stream is made with those questions.",
    empty: {
      title: "No templates on this server",
      body: "The built-in templates come with the application. If you expect some here, the server may be an older build: check the version on the System page.",
    },
  },
  {
    path: "/memory",
    label: "Memory",
    icon: Brain,
    summary: "Search what Open-Span-03 saw, or ask about the past.",
    empty: {
      title: "Nothing remembered yet",
      body: "While it watches, Open-Span-03 keeps short notes and keyframes. Search them here, or ask a question and get cited moments back.",
    },
  },
  {
    path: "/events",
    label: "Events",
    icon: BellRing,
    summary: "Every answer that changed state, with its frame and decision trace.",
    empty: {
      title: "No events",
      body: "When an answer flips, for example from no to yes, the event lands here with its frame. You can acknowledge it once handled.",
    },
  },
  {
    path: "/system",
    label: "System",
    icon: Activity,
    summary: "Inference endpoints, version and health.",
    empty: { title: "", body: "" },
  },
];

/**
 * The public cams page: reached from the tab pair beside Templates, not from the nav (which has
 * no room for a tenth item at 1024 px). It is not one of SECTIONS.
 */
export const WEBCAMS_SECTION: Omit<Section, "path" | "icon"> & { path: string } = {
  path: "/webcams",
  label: "Public cams",
  summary: "Live public webcams: pick one, and Open-Span-03 watches it and answers questions about it.",
  empty: {
    title: "No public cams on this server",
    body: "The list of cams comes with the application. If you expect some here, the server may be an older build: check the version on the System page.",
  },
};

export function sectionFor(path: string): Section {
  const section = SECTIONS.find((s) => s.path === path);
  if (!section) throw new Error(`unknown section ${path}`);
  return section;
}
