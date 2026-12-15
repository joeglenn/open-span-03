export type ContentRect = { x: number; y: number; w: number; h: number };

/** The rectangle a `contain`-fitted media of aspect `aspect` fills inside w x h. */
export function containRect(w: number, h: number, aspect: number): ContentRect {
  if (w <= 0 || h <= 0 || aspect <= 0) return { x: 0, y: 0, w: 0, h: 0 };
  if (w / h > aspect) {
    const cw = h * aspect;
    return { x: (w - cw) / 2, y: 0, w: cw, h };
  }
  const ch = w / aspect;
  return { x: 0, y: (h - ch) / 2, w, h: ch };
}

/** Small media are scaled up to the stage, but never more than this (pixels get mushy). */
export const MAX_UPSCALE = 3;

/**
 * Where media of natural size `mw` x `mh` sits on a w x h stage: fitted (letterboxed)
 * and centred, scaled up at most `maxScale` times. Unknown natural size: plain contain
 * at `fallbackAspect`.
 */
export function stageRect(
  w: number,
  h: number,
  mw: number,
  mh: number,
  fallbackAspect = 16 / 9,
  maxScale = MAX_UPSCALE,
): ContentRect {
  if (mw <= 0 || mh <= 0) return containRect(w, h, fallbackAspect);
  if (w <= 0 || h <= 0) return { x: 0, y: 0, w: 0, h: 0 };
  const scale = Math.min(w / mw, h / mh, maxScale);
  const cw = mw * scale;
  const ch = mh * scale;
  return { x: (w - cw) / 2, y: (h - ch) / 2, w: cw, h: ch };
}
