// Run at most one request at a time. A null delay permanently ends polling.
export function startVisiblePolling(poll: () => Promise<number | null>) {
  let stopped = false;
  let pending = false;
  let timer: number | undefined;
  const stop = () => {
    stopped = true;
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", onVisibility);
  };
  const tick = async () => {
    if (stopped || pending || document.hidden) return;
    pending = true;
    const delay = await poll();
    pending = false;
    if (stopped) return;
    if (delay === null) stop();
    else if (!document.hidden) timer = window.setTimeout(tick, delay);
  };
  function onVisibility() {
    window.clearTimeout(timer);
    if (!document.hidden) void tick();
  }
  document.addEventListener("visibilitychange", onVisibility);
  void tick();
  return stop;
}

// Small status responses are JSON. Preserve identity for identical readings.
export function stableStatus<T>(current: T, next: T): T {
  return JSON.stringify(current) === JSON.stringify(next) ? current : next;
}
