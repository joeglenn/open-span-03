/*
 * Server-sent events over fetch (POST bodies; EventSource can only GET), for
 * `POST /memory/ask`. Errors before the stream starts are ApiErrors as for any call.
 */
import { ApiError, toApiError } from "./client";

export type SseEvent = { event: string; data: string };

/** Splits a text/event-stream into events. Feed it chunks; it keeps partial lines. */
export class SseParser {
  private buffer = "";
  private event = "message";
  private data: string[] = [];

  push(chunk: string): SseEvent[] {
    this.buffer += chunk;
    const out: SseEvent[] = [];
    let newline = this.buffer.search(/\r\n|\r|\n/);
    while (newline >= 0) {
      // A "\r" at the very end may be the first half of a "\r\n": wait for the next chunk.
      if (this.buffer[newline] === "\r" && newline === this.buffer.length - 1) break;
      const line = this.buffer.slice(0, newline);
      const width = this.buffer.startsWith("\r\n", newline) ? 2 : 1;
      this.buffer = this.buffer.slice(newline + width);
      this.line(line, out);
      newline = this.buffer.search(/\r\n|\r|\n/);
    }
    return out;
  }

  /** The stream ended: an event without its blank line still counts. */
  end(): SseEvent[] {
    const out: SseEvent[] = [];
    if (this.buffer) this.line(this.buffer, out);
    this.buffer = "";
    this.line("", out);
    return out;
  }

  private line(line: string, out: SseEvent[]): void {
    if (line === "") {
      if (this.data.length) out.push({ event: this.event, data: this.data.join("\n") });
      this.event = "message";
      this.data = [];
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") this.event = value || "message";
    else if (field === "data") this.data.push(value);
  }
}

/**
 * POST `body` as JSON and call `onEvent` for every server-sent event until the stream
 * ends. Rejects with the ApiError of a failed response (404 `memory.no_evidence`, ...).
 */
export async function postEventStream(
  url: string,
  body: unknown,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream, application/problem+json" },
      body: JSON.stringify(body),
      ...(signal ? { signal } : {}),
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" });
  }
  if (!response.ok) throw await toApiError(response);
  const parser = new SseParser();
  if (!response.body) {
    for (const e of [...parser.push(await response.text()), ...parser.end()]) onEvent(e);
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      for (const e of parser.push(decoder.decode(value, { stream: true }))) onEvent(e);
    }
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError({ status: 0, code: "network.unreachable", title: "The answer stream broke off" });
  }
  for (const e of [...parser.push(decoder.decode()), ...parser.end()]) onEvent(e);
}
