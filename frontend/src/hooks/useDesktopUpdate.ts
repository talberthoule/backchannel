import { useCallback, useEffect, useRef, useState } from "react";
import { stableStatus, startVisiblePolling } from "./visiblePolling";
import * as api from "../services/desktopUpdateApi";
import type {
  DesktopUpdateController,
  DesktopUpdateStatus,
} from "../types";
import i18n from "../i18n";
function errorText(error: unknown): string {
  return error instanceof Error
    ? error.message.slice(0, 240)
    : i18n.t("desktopUpdate.defaultError");
}

function pollingInterval(state: DesktopUpdateStatus["state"], pollMs: number): number {
  return state === "downloading" || state === "applying" ? 1000 : pollMs;
}

export function finishUpdateWindow(): void {
  document.title = `${i18n.t("app.brand")} - ${i18n.t("desktopUpdate.installingTitle")}`;
  window.setTimeout(() => window.close(), 50);
}

export function useDesktopUpdate(pollMs = 5000): DesktopUpdateController {
  const [status, setStatus] = useState<DesktopUpdateStatus>({
    enabled: false,
    state: "idle",
  });
  const tokenRef = useRef("");
  const actionRef = useRef(false);
  const revision = useRef(0);
  const mountedRef = useRef(true);

  const setIfMounted = useCallback((next: DesktopUpdateStatus) => {
    if (mountedRef.current) setStatus(current => stableStatus(current, next));
  }, []);

  const fail = useCallback((error: unknown) => {
    if (!mountedRef.current) return;
    setStatus((current) => ({
      ...current,
      enabled: true,
      state: "error",
      error: errorText(error),
    }));
  }, []);

  const token = useCallback(async () => {
    if (!tokenRef.current) tokenRef.current = await api.getDesktopInstanceToken();
    return tokenRef.current;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const stop = startVisiblePolling(async () => {
      if (actionRef.current) return 1000;
      const started = revision.current;
      try {
        const next = await api.getDesktopUpdate();
        if (started !== revision.current) return 1000;
        setIfMounted(next);
        return next.enabled ? pollingInterval(next.state, pollMs) : null;
      } catch {
        // Retry a startup failure without erasing the last actionable state.
        return pollMs;
      }
    });
    return () => {
      mountedRef.current = false;
      revision.current++;
      stop();
    };
  }, [pollMs, setIfMounted]);

  const check = useCallback(async () => {
    if (actionRef.current) return;
    revision.current++;
    actionRef.current = true;
    setStatus((current) => ({ ...current, enabled: true, state: "checking", error: "" }));
    try {
      setIfMounted(await api.checkDesktopUpdate(await token()));
    } catch (error) {
      fail(error);
    } finally {
      actionRef.current = false;
    }
  }, [fail, setIfMounted, token]);

  // Starts the transfer outright. There is no authorization step: the update
  // asset is served anonymously, the same way the release portal serves it.
  const download = useCallback(async () => {
    if (actionRef.current) return;
    revision.current++;
    actionRef.current = true;
    setStatus((current) => ({ ...current, state: "downloading", error: "" }));
    try {
      setIfMounted(await api.startDesktopUpdateDownload(await token()));
    } catch (error) {
      fail(error);
    } finally {
      actionRef.current = false;
    }
  }, [fail, setIfMounted, token]);

  const cancel = useCallback(async () => {
    if (actionRef.current) return;
    revision.current++;
    actionRef.current = true;
    try {
      setIfMounted(await api.cancelDesktopUpdate(await token()));
    } catch (error) {
      fail(error);
    } finally {
      actionRef.current = false;
    }
  }, [fail, setIfMounted, token]);

  const apply = useCallback(async () => {
    if (actionRef.current) return;
    revision.current++;
    actionRef.current = true;
    try {
      const next = await api.applyDesktopUpdate(await token());
      setIfMounted(next);
      if (next.state === "applying") finishUpdateWindow();
    } catch (error) {
      fail(error);
    } finally {
      actionRef.current = false;
    }
  }, [fail, setIfMounted, token]);

  return { status, check, download, cancel, apply };
}
