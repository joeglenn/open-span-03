/**
 * The decisions of one ask, columnar and sorted by media time, in typed arrays so a
 * ribbon over hours of data can be binned without allocating. Bounded: once `maxLen`
 * is reached the oldest decisions drop out (older data is paged from REST).
 */
export class Track {
  readonly maxLen: number;
  n = 0;
  t: Float64Array;
  /** Index into `keys`; -1 when the beat abstained. */
  ans: Int16Array;
  conf: Float32Array;
  carried: Uint8Array;
  /** 1 when the ask's shown state was `unknown` on this beat (no clear reading for a while). */
  unk: Uint8Array;
  readonly keys: string[] = [];
  private readonly keyIndexes = new Map<string, number>();

  constructor(maxLen: number, initialCapacity = 256) {
    this.maxLen = maxLen;
    const cap = Math.max(1, Math.min(maxLen, initialCapacity));
    this.t = new Float64Array(cap);
    this.ans = new Int16Array(cap);
    this.conf = new Float32Array(cap);
    this.carried = new Uint8Array(cap);
    this.unk = new Uint8Array(cap);
  }

  get firstT(): number | undefined {
    return this.n ? this.t[0] : undefined;
  }

  get lastT(): number | undefined {
    return this.n ? this.t[this.n - 1] : undefined;
  }

  keyIndex(key: string | null): number {
    if (key === null || key === "abstain") return -1;
    let index = this.keyIndexes.get(key);
    if (index === undefined) {
      index = this.keys.length;
      this.keys.push(key);
      this.keyIndexes.set(key, index);
    }
    return index;
  }

  /**
   * Seconds without a clear reading at beat `i`, when its state is `unknown`, else null.
   * The server shows `unknown` once `staleS` seconds passed without information, so the
   * stretch of unknown beats up to `i` is added to `staleS`.
   */
  noReadingS(i: number, staleS: number): number | null {
    if (i < 0 || i >= this.n || this.unk[i] !== 1) return null;
    let j = i;
    while (j > 0 && this.unk[j - 1] === 1) j -= 1;
    return staleS + ((this.t[i] ?? 0) - (this.t[j] ?? 0)) / 1000;
  }

  keyAt(i: number): string | null {
    const a = this.ans[i] ?? -1;
    return a < 0 ? null : (this.keys[a] ?? null);
  }

  /** First index with t >= tMs (n when none). */
  lowerBound(tMs: number): number {
    let lo = 0;
    let hi = this.n;
    const t = this.t;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if ((t[mid] ?? 0) < tMs) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  /** Last index with t <= tMs (-1 when none). */
  indexAtOrBefore(tMs: number): number {
    const i = this.lowerBound(tMs);
    if (i < this.n && this.t[i] === tMs) return i;
    return i - 1;
  }

  private grow(): void {
    const cap = Math.min(this.maxLen, Math.max(this.t.length * 2, 16));
    if (cap <= this.t.length) return;
    const grow = <A extends Float64Array | Int16Array | Float32Array | Uint8Array>(old: A, next: A): A => {
      next.set(old);
      return next;
    };
    this.t = grow(this.t, new Float64Array(cap));
    this.ans = grow(this.ans, new Int16Array(cap));
    this.conf = grow(this.conf, new Float32Array(cap));
    this.carried = grow(this.carried, new Uint8Array(cap));
    this.unk = grow(this.unk, new Uint8Array(cap));
  }

  private dropOldest(count: number): void {
    const k = Math.min(count, this.n);
    this.t.copyWithin(0, k, this.n);
    this.ans.copyWithin(0, k, this.n);
    this.conf.copyWithin(0, k, this.n);
    this.carried.copyWithin(0, k, this.n);
    this.unk.copyWithin(0, k, this.n);
    this.n -= k;
  }

  insert(tMs: number, answer: string | null, confidence: number, carried: boolean, unknown = false): "appended" | "inserted" | "duplicate" {
    // An unknown state is drawn hollow: no clear reading, whatever the last beat said.
    const a = unknown ? -1 : this.keyIndex(answer);
    const n = this.n;
    let at = n;
    if (n > 0 && (this.t[n - 1] ?? 0) >= tMs) {
      at = this.lowerBound(tMs);
      if (at < n && this.t[at] === tMs) {
        this.ans[at] = a;
        this.conf[at] = confidence;
        this.carried[at] = carried ? 1 : 0;
        this.unk[at] = unknown ? 1 : 0;
        return "duplicate";
      }
    }
    if (n >= this.maxLen) {
      // Full: an out-of-order beat older than everything kept is not worth keeping.
      if (at === 0) return "duplicate";
      this.dropOldest(Math.max(1, Math.floor(this.maxLen / 64)));
      at -= n - this.n;
    } else if (n >= this.t.length) {
      this.grow();
    }
    if (at < this.n) {
      this.t.copyWithin(at + 1, at, this.n);
      this.ans.copyWithin(at + 1, at, this.n);
      this.conf.copyWithin(at + 1, at, this.n);
      this.carried.copyWithin(at + 1, at, this.n);
      this.unk.copyWithin(at + 1, at, this.n);
    }
    this.t[at] = tMs;
    this.ans[at] = a;
    this.conf[at] = confidence;
    this.carried[at] = carried ? 1 : 0;
    this.unk[at] = unknown ? 1 : 0;
    this.n += 1;
    return at === this.n - 1 ? "appended" : "inserted";
  }

  clear(): void {
    this.n = 0;
  }
}
