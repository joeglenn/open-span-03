import type { components } from "@/lib/api/schema.gen";

type Schemas = components["schemas"];
export type Provider = Schemas["ProviderOut"];
export type ProviderTest = Schemas["ProviderTestOut"];
export type ProviderCheck = Schemas["CheckOut"];
