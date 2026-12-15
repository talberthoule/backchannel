import { useCallback, useEffect, useRef, useState } from "react";
import { stableStatus, startVisiblePolling } from "./visiblePolling";
import * as api from "../services/api";
import type { ModelDownload, ModelDownloadsStatus } from "../types";

const IDLE_POLL_MS = 20000;
const ACTIVE_POLL_MS = 1500;

const EMPTY: ModelDownloadsStatus = { downloads: [], active: 0, failed: 0 };

export interface ModelDownloadsController {
  status: ModelDownloadsStatus;
  /** Queued or downloading, newest first. */
  active: ModelDownload[];
  /** Failed and not yet dismissed. */
  failed: ModelDownload[];
  refresh: () => Promise<void>;
  retry: (key: string) => Promise<void>;
  dismiss: (key: string) => Promise<void>;
}

/**
 * Polls what the backend is fetching.
 *
 * Fast while something is in flight, slow when nothing is, so an idle app is
 * not paying for a download poller it does not need. A failed entry keeps
 * being reported until someone dismisses or retries it: a download that
 * silently gave up is the thing this whole surface exists to prevent.
 */
export function useModelDownloads(): ModelDownloadsController {
  const [status, setStatus] = useState<ModelDownloadsStatus>(EMPTY);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    const id = ++generation.current;
    try {
      const fresh = await api.getModelDownloads();
      if (id === generation.current) setStatus(current => stableStatus(current, fresh));
      return fresh.active > 0 ? ACTIVE_POLL_MS : IDLE_POLL_MS;
    } catch {
      return IDLE_POLL_MS;
    }
  }, []);

  useEffect(() => {
    const stop = startVisiblePolling(refresh);
    return () => {
      generation.current++;
      stop();
    };
  }, [refresh]);

  const retry = useCallback(async (key: string) => {
    await api.retryModelDownload(key);
    await refresh();
  }, [refresh]);

  const dismiss = useCallback(async (key: string) => {
    await api.dismissModelDownload(key);
    await refresh();
  }, [refresh]);

  return {
    status,
    active: status.downloads.filter((d) => d.state === "queued" || d.state === "downloading"),
    failed: status.downloads.filter((d) => d.state === "error"),
    refresh: async () => { await refresh(); },
    retry,
    dismiss,
  };
}
