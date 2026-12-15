import { createContext, useContext } from "react";

import { watchApi } from "./api";
import type { WatchApi } from "./api/WatchApi";

/** The Watch API in use; tests and stories provide their own mock. */
export const WatchApiContext = createContext<WatchApi>(watchApi);

export function useWatchApi(): WatchApi {
  return useContext(WatchApiContext);
}
