/** rtsp:// and rtsps:// are `rtsp` streams; http(s):// are `http` (HLS, MJPEG, ...). */
export function kindOfUrl(url: string): "rtsp" | "http" | null {
  const m = /^([a-z0-9+.-]+):\/\//i.exec(url.trim());
  if (!m?.[1]) return null;
  const scheme = m[1].toLowerCase();
  if (scheme === "rtsp" || scheme === "rtsps") return "rtsp";
  if (scheme === "http" || scheme === "https") return "http";
  return null;
}
