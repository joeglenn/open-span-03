/** Aliases for the webcam and link types of the generated schema. */
import type { components } from "@/lib/api/schema.gen";

type Schemas = components["schemas"];

export type ResolveCheck = Schemas["ResolveCheckOut"];
export type LinkProblem = Schemas["LinkProblemOut"];
export type Webcam = Schemas["WebcamOut"];
export type WebcamProblem = Schemas["WebcamProblemOut"];
