/*
 * Synthetic analysis frames for the mock's demo stream: a quiet street at dusk with
 * the scripted subjects drawn where the mock's heatmaps and boxes put them. No
 * media files are needed (none may go into git).
 */
import { subjectsAt, type ScriptAsk } from "./script";

export const FRAME_W = 640;
export const FRAME_H = 360;

export function drawScene(ctx: CanvasRenderingContext2D, t: number, asks: ScriptAsk[], w = FRAME_W, h = FRAME_H): void {
  const sky = ctx.createLinearGradient(0, 0, 0, h * 0.55);
  sky.addColorStop(0, "#1b2433");
  sky.addColorStop(1, "#3a4252");
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, w, h * 0.55);
  // Buildings
  for (let i = 0; i < 9; i++) {
    const bx = (i / 9) * w;
    const bh = h * (0.18 + 0.2 * ((i * 37) % 7) / 7);
    ctx.fillStyle = i % 2 ? "#232a35" : "#1d232c";
    ctx.fillRect(bx, h * 0.55 - bh, w / 9 + 1, bh);
    ctx.fillStyle = "rgba(255, 214, 140, 0.55)";
    for (let wy = 0; wy < 4; wy++) {
      for (let wx = 0; wx < 3; wx++) {
        if ((i * 13 + wy * 7 + wx * 3 + Math.floor(t / 20_000)) % 5 === 0) {
          ctx.fillRect(bx + 8 + wx * 18, h * 0.55 - bh + 10 + wy * 18, 8, 10);
        }
      }
    }
  }
  // Road and pavement
  const road = ctx.createLinearGradient(0, h * 0.55, 0, h);
  road.addColorStop(0, "#2b2f36");
  road.addColorStop(1, "#4a4f57");
  ctx.fillStyle = road;
  ctx.fillRect(0, h * 0.55, w, h * 0.45);
  ctx.strokeStyle = "rgba(230, 233, 238, 0.35)";
  ctx.lineWidth = 3;
  ctx.setLineDash([28, 22]);
  ctx.lineDashOffset = -(t / 40) % 50;
  ctx.beginPath();
  ctx.moveTo(0, h * 0.8);
  ctx.lineTo(w, h * 0.8);
  ctx.stroke();
  ctx.setLineDash([]);
  // Street lights
  for (let i = 0; i < 4; i++) {
    const lx = w * (0.12 + i * 0.26);
    ctx.fillStyle = "#59606b";
    ctx.fillRect(lx, h * 0.28, 3, h * 0.3);
    const glow = ctx.createRadialGradient(lx + 1, h * 0.28, 0, lx + 1, h * 0.28, 40);
    glow.addColorStop(0, "rgba(255, 220, 150, 0.9)");
    glow.addColorStop(1, "rgba(255, 220, 150, 0)");
    ctx.fillStyle = glow;
    ctx.fillRect(lx - 40, h * 0.28 - 40, 82, 80);
  }
  // Subjects (people-like figures) at the scripted positions.
  for (const ask of asks) {
    for (const { x, y, shape } of subjectsAt(ask, t)) {
      const px = x * w;
      if (shape === "vehicle") {
        const vw = 0.16 * w;
        const top = (y - 0.08) * h;
        ctx.fillStyle = "#8a3b2e";
        ctx.beginPath();
        ctx.roundRect(px - vw / 2, top + 0.03 * h, vw, 0.07 * h, 6);
        ctx.fill();
        ctx.fillStyle = "#3d4450";
        ctx.beginPath();
        ctx.roundRect(px - vw / 4, top, vw / 2, 0.05 * h, 5);
        ctx.fill();
        ctx.fillStyle = "#111418";
        for (const wx of [-0.3, 0.3]) {
          ctx.beginPath();
          ctx.arc(px + wx * vw, top + 0.1 * h, 0.022 * h, 0, Math.PI * 2);
          ctx.fill();
        }
        continue;
      }
      const top = (y - 0.24) * h;
      const bottom = (y + 0.12) * h;
      const bw = 0.05 * w;
      ctx.fillStyle = "#c9b8a6";
      ctx.beginPath();
      ctx.arc(px, top + bw * 0.45, bw * 0.38, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#2f5d7c";
      ctx.beginPath();
      ctx.roundRect(px - bw / 2, top + bw * 0.9, bw, bottom - top - bw * 0.9, bw / 3);
      ctx.fill();
    }
  }
  // Grain-free vignette
  const v = ctx.createRadialGradient(w / 2, h / 2, h * 0.3, w / 2, h / 2, w * 0.7);
  v.addColorStop(0, "rgba(0,0,0,0)");
  v.addColorStop(1, "rgba(0,0,0,0.35)");
  ctx.fillStyle = v;
  ctx.fillRect(0, 0, w, h);
}
