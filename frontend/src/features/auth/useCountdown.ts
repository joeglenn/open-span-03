import { useCallback, useEffect, useState } from "react";

/**
 * A ticking countdown in whole seconds. `start(seconds)` begins it; the value is 0
 * when it has run out or was never started.
 */
export function useCountdown(): [secondsLeft: number, start: (seconds: number) => void] {
  const [clock, setClock] = useState<{ until: number; now: number }>();

  const start = useCallback((seconds: number) => {
    const now = Date.now();
    setClock({ until: now + seconds * 1000, now });
  }, []);

  const secondsLeft = clock ? Math.max(0, Math.ceil((clock.until - clock.now) / 1000)) : 0;
  const running = secondsLeft > 0;

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => {
      setClock((c) => c && { ...c, now: Date.now() });
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [running]);

  return [secondsLeft, start];
}
