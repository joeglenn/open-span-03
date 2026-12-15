import { readFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { join } from "node:path";

type Segment = { name: string; seconds: number };

/**
 * A live HLS source for the public webcams e2e, from segments `./x e2e` cut from a real clip.
 * `/live` has no `.m3u8` in its path and answers with a sliding live playlist that loops the
 * segments forever (a media sequence that advances in real time, a discontinuity at each loop);
 * the content type says it is a playlist, so the app finds it by what the server announces.
 * `/about.html` is a plain web page with no video. Nothing here needs the internet.
 */
export class HlsServer {
  private server: Server | null = null;
  private readonly segments: Segment[];
  private readonly startedAt = Date.now();
  playlistRequests = 0;
  segmentRequests = 0;

  constructor(private readonly dir: string) {
    const lines = readFileSync(join(dir, "source.m3u8"), "utf8").split("\n");
    const segments: Segment[] = [];
    let seconds = 2;
    for (const line of lines) {
      const info = /^#EXTINF:([\d.]+)/.exec(line);
      if (info?.[1]) seconds = Number(info[1]);
      else if (line.endsWith(".ts")) segments.push({ name: line.trim(), seconds });
    }
    if (segments.length === 0) throw new Error(`no segments in ${dir}/source.m3u8`);
    this.segments = segments;
  }

  private playlist(): string {
    const n = this.segments.length;
    const avg = this.segments.reduce((a, s) => a + s.seconds, 0) / n;
    const first = Math.floor((Date.now() - this.startedAt) / (avg * 1000));
    const target = Math.ceil(Math.max(...this.segments.map((s) => s.seconds)));
    const lines = ["#EXTM3U", "#EXT-X-VERSION:3", `#EXT-X-TARGETDURATION:${String(target)}`, `#EXT-X-MEDIA-SEQUENCE:${String(first)}`];
    // One discontinuity before each loop of the segments; those that left the window are counted.
    lines.push(`#EXT-X-DISCONTINUITY-SEQUENCE:${String(first > 0 ? Math.floor((first - 1) / n) : 0)}`);
    for (let i = first; i < first + 3; i++) {
      const seg = this.segments[i % n];
      if (!seg) continue;
      if (i > 0 && i % n === 0) lines.push("#EXT-X-DISCONTINUITY");
      lines.push(`#EXTINF:${seg.seconds.toFixed(3)},`, `s/${String(i)}.ts`);
    }
    return `${lines.join("\n")}\n`;
  }

  async start(port: number): Promise<void> {
    this.server = createServer((req, res) => {
      const path = (req.url ?? "").split("?")[0] ?? "";
      if (path === "/live") {
        this.playlistRequests += 1;
        const body = this.playlist();
        res.writeHead(200, { "Content-Type": "application/vnd.apple.mpegurl", "Content-Length": Buffer.byteLength(body), "Cache-Control": "no-cache" });
        res.end(body);
        return;
      }
      const seg = /^\/s\/(\d+)\.ts$/.exec(path);
      if (seg?.[1]) {
        this.segmentRequests += 1;
        const entry = this.segments[Number(seg[1]) % this.segments.length];
        if (entry) {
          const body = readFileSync(join(this.dir, entry.name));
          res.writeHead(200, { "Content-Type": "video/mp2t", "Content-Length": body.length });
          res.end(body);
          return;
        }
      }
      if (path === "/about.html") {
        const body = "<!doctype html><title>About this camera</title><p>A page about a camera. There is no video on it.</p>";
        res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Content-Length": Buffer.byteLength(body) });
        res.end(body);
        return;
      }
      res.writeHead(404).end();
    });
    await new Promise<void>((resolve) => this.server?.listen(port, "0.0.0.0", resolve));
  }

  async stop(): Promise<void> {
    const server = this.server;
    this.server = null;
    if (server) {
      server.closeAllConnections();
      await new Promise<void>((resolve) => {
        server.close(() => {
          resolve();
        });
      });
    }
  }
}
