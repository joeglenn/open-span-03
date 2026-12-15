/*
 * A small typed fetch wrapper over the generated OpenAPI types (schema.gen.ts).
 *
 *   const me = await api.get("/api/v1/auth/me");
 *   await api.post("/api/v1/auth/login", { body: { username, password } });
 *
 * Paths, bodies and results are checked against docs/openapi.json. Every failure is
 * an ApiError: problem+json responses keep their stable `code`, network failures get
 * `network.unreachable`.
 */
import { DATABASE_UNAVAILABLE, markDatabaseAway, markDatabaseOk } from "./databaseAway";
import type { components, paths } from "./schema.gen";

export type Problem = components["schemas"]["Problem"];

type Method = "get" | "post" | "put" | "patch" | "delete";

/** Paths that support the method M. */
export type PathsWith<M extends Method> = {
  [P in keyof paths]: paths[P] extends Record<M, infer Op> ? (Op extends undefined ? never : P) : never;
}[keyof paths];

type Operation<P extends keyof paths, M extends Method> = NonNullable<paths[P][M & keyof paths[P]]>;

type JsonOf<R> = R extends { content: { "application/json": infer B } } ? B : undefined;

/** The JSON body of the 2xx responses (undefined for 204). */
export type ResponseOf<P extends keyof paths, M extends Method> =
  Operation<P, M> extends { responses: infer Rs }
    ? { [S in keyof Rs]: S extends 200 | 201 | 202 | 204 ? JsonOf<Rs[S]> : never }[keyof Rs]
    : never;

type JsonBody<RB> = RB extends { content: { "application/json": infer B } } ? B : never;

/** The JSON request body: required, optional (`| undefined`) or absent (never). */
type BodyOf<Op> = Op extends { requestBody: infer RB }
  ? JsonBody<RB>
  : Op extends { requestBody?: infer RB }
    ? [JsonBody<Exclude<RB, undefined>>] extends [never]
      ? never
      : JsonBody<Exclude<RB, undefined>> | undefined
    : never;

type PathParamsOf<Op> = Op extends { parameters: { path: infer PP } }
  ? PP extends Record<string, unknown>
    ? PP
    : never
  : never;

type QueryOf<Op> = Op extends { parameters: { query?: infer Q } } ? Exclude<Q, undefined> : never;

export type RequestOptions<P extends keyof paths, M extends Method> = {
  signal?: AbortSignal;
} & ([BodyOf<Operation<P, M>>] extends [never] ? { body?: never } : { body: BodyOf<Operation<P, M>> }) &
  ([PathParamsOf<Operation<P, M>>] extends [never]
    ? { path?: never }
    : { path: PathParamsOf<Operation<P, M>> }) &
  ([QueryOf<Operation<P, M>>] extends [never] ? { query?: never } : { query?: QueryOf<Operation<P, M>> });

/** A failed API call. `code` is the API's stable problem code. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly title: string;
  readonly detail: string | undefined;
  /** Seconds to wait before retrying (from Retry-After), when the API sent one. */
  readonly retryAfterS: number | undefined;
  readonly problem: Problem | undefined;

  constructor(init: {
    status: number;
    code: string;
    title: string;
    detail?: string | undefined;
    retryAfterS?: number | undefined;
    problem?: Problem | undefined;
  }) {
    super(init.detail ?? init.title);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.title = init.title;
    this.detail = init.detail;
    this.retryAfterS = init.retryAfterS;
    this.problem = init.problem;
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

type UnauthorizedHandler = (error: ApiError) => void;
let onUnauthorized: UnauthorizedHandler | undefined;

/** Called when any request gets 401 `auth.required` (the session ended). */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | undefined): void {
  onUnauthorized = handler;
}

// Counts the decisions this page made about its session (signed in, signed out). A request sent
// before one and answered 401 after it describes the session as it was, not as it is: the login
// form is usable while the page's first GET /auth/me is still on its way, and that check answering
// 401 after a quick sign-in used to send the user back to an empty form with no message.
let sessionEpoch = 0;
export function currentSessionEpoch(): number {
  return sessionEpoch;
}
export function sessionDecided(): void {
  sessionEpoch += 1;
}

function isProblem(value: unknown): value is Problem {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return typeof v.code === "string" && typeof v.status === "number" && typeof v.title === "string";
}

function parseRetryAfter(header: string | null): number | undefined {
  if (!header) return undefined;
  const seconds = Number(header);
  if (Number.isFinite(seconds) && seconds >= 0) return Math.ceil(seconds);
  const date = Date.parse(header);
  if (Number.isNaN(date)) return undefined;
  return Math.max(0, Math.ceil((date - Date.now()) / 1000));
}

/** The ApiError for a failed response (problem+json or not). */
export async function toApiError(response: Response): Promise<ApiError> {
  const retryAfterS = parseRetryAfter(response.headers.get("Retry-After"));
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    payload = undefined;
  }
  if (isProblem(payload)) {
    return new ApiError({
      status: payload.status,
      code: payload.code,
      title: payload.title,
      detail: payload.detail ?? undefined,
      retryAfterS,
      problem: payload,
    });
  }
  return new ApiError({
    status: response.status,
    code: `http.${response.status}`,
    title: response.statusText || "Request failed",
    retryAfterS,
  });
}

type Scalar = string | number | boolean;
type QueryValue = Scalar | readonly Scalar[] | null | undefined;

/** The path with its parameters filled and the query appended; arrays repeat the key. */
export function buildUrl(path: string, params?: Record<string, Scalar>, query?: Record<string, QueryValue>): string {
  let url = path.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params?.[name];
    if (value === undefined) throw new Error(`missing path parameter ${name}`);
    return encodeURIComponent(String(value));
  });
  if (query) {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue;
      if (Array.isArray(value)) {
        for (const item of value) search.append(key, String(item));
      } else search.set(key, String(value));
    }
    const qs = search.toString();
    if (qs) url += `?${qs}`;
  }
  return url;
}

export async function request<P extends PathsWith<M>, M extends Method>(
  method: M,
  path: P,
  options?: RequestOptions<P, M>,
): Promise<ResponseOf<P, M>> {
  const opts = (options ?? {}) as {
    body?: unknown;
    path?: Record<string, Scalar>;
    query?: Record<string, QueryValue>;
    signal?: AbortSignal;
  };
  const headers: Record<string, string> = { Accept: "application/json, application/problem+json" };
  const init: RequestInit = {
    method: method.toUpperCase(),
    headers,
    credentials: "same-origin",
  };
  if (opts.signal) init.signal = opts.signal;
  if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const epoch = sessionEpoch;
  let response: Response;
  try {
    response = await fetch(buildUrl(path, opts.path, opts.query), init);
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError({
      status: 0,
      code: "network.unreachable",
      title: "Cannot reach the server",
    });
  }
  if (!response.ok) {
    const error = await toApiError(response);
    if (error.code === DATABASE_UNAVAILABLE) markDatabaseAway(path, error.retryAfterS);
    if (error.status === 401 && error.code === "auth.required" && epoch === sessionEpoch) onUnauthorized?.(error);
    throw error;
  }
  markDatabaseOk(path);
  if (response.status === 204) return undefined as ResponseOf<P, M>;
  return (await response.json()) as ResponseOf<P, M>;
}

type Args<P extends keyof paths, M extends Method> =
  object extends RequestOptions<P, M> ? [options?: RequestOptions<P, M>] : [options: RequestOptions<P, M>];

export const api = {
  get: <P extends PathsWith<"get">>(path: P, ...args: Args<P, "get">) => request("get", path, ...args),
  post: <P extends PathsWith<"post">>(path: P, ...args: Args<P, "post">) => request("post", path, ...args),
  put: <P extends PathsWith<"put">>(path: P, ...args: Args<P, "put">) => request("put", path, ...args),
  patch: <P extends PathsWith<"patch">>(path: P, ...args: Args<P, "patch">) =>
    request("patch", path, ...args),
  delete: <P extends PathsWith<"delete">>(path: P, ...args: Args<P, "delete">) =>
    request("delete", path, ...args),
};
