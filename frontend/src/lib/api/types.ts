/** Named aliases for the generated schema types used across the app. */
import type { components } from "./schema.gen";

type Schemas = components["schemas"];

export type Me = Schemas["MeOut"];
export type SystemStatus = Schemas["SystemStatusOut"];
export type EndpointStatus = Schemas["EndpointStatus"];
export type SetupBody = Schemas["SetupIn"];
export type LoginBody = Schemas["LoginIn"];
export type Capacity = Schemas["CapacityOut"];

export type StreamOut = Schemas["StreamOut"];
export type StreamKind = Schemas["StreamKind"];
export type Monitor = Schemas["MonitorOut"];
export type MonitorHealth = Schemas["MonitorHealthOut"];
export type MonitorSchedule = Schemas["MonitorSchedule"];
export type TimeWindow = Schemas["TimeWindow"];
export type Weekday = NonNullable<TimeWindow["days"]>[number];
export type MonitorUpdate = Schemas["MonitorUpdateIn"];

export type FeedEvent = Schemas["EventFeedItemOut"];
export type FeedPage = Schemas["EventFeedPage"];
export type EventKind = Schemas["EventKind"];

export type MemoryHit = Schemas["MemoryHitOut"];
export type MemoryNote = Schemas["MemoryNoteOut"];
export type MemorySearch = Schemas["MemorySearchOut"];
export type MemoryCitation = Schemas["MemoryCitationOut"];
export type MemoryAskBody = Schemas["MemoryAskIn"];

export type Token = Schemas["TokenOut"];
export type TokenCreated = Schemas["TokenCreatedOut"];
export type Webhook = Schemas["WebhookOut"];
export type WebhookWithSecret = Schemas["WebhookSecretOut"];
export type Delivery = Schemas["DeliveryOut"];
export type DeliveryResult = Schemas["DeliveryResultOut"];

export type Template = Schemas["TemplateDetailOut"];
export type TemplateAsk = Schemas["TemplateAskDetailOut"];
export type TemplateClip = Schemas["TemplateClipOut"];
export type TemplateSource = Schemas["TemplateClipSourceOut"];
export type TemplateExpect = Schemas["TemplateExpectOut"];
export type TemplateFetch = Schemas["TemplateFetchOut"];
export type TemplateRunBody = Schemas["TemplateRunIn"];
export type TemplateRun = Schemas["TemplateRunOut"];
export type RunMode = Schemas["RunMode"];

/** Camera templates (sets of asks for a kind of camera), not the demo clips above. */
export type CameraTemplate = Schemas["CameraTemplateOut"];
export type CameraTemplateAsk = Schemas["CameraTemplateAskOut"];
export type CameraTemplateAskIn = Schemas["CameraTemplateAskIn"];
export type CameraTemplateApplied = Schemas["CameraTemplateApplyOut"];

export type StreamStatus = Schemas["StreamStatusOut"];
export type RunSummary = Schemas["RunOut"];
