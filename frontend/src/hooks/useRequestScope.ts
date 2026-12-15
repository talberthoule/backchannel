import { useLayoutEffect, useMemo } from "react";

// Capture scope.current.signal before starting an operation. Old callbacks keep
// the aborted scope, including when a user navigates from A to B and back to A.
export function useRequestScope(owner: string | null) {
  const scope = useMemo(() => ({ current: new AbortController() }), [owner]);
  useLayoutEffect(() => {
    // Strict Mode replays setup after a cleanup on the same mount.
    if (scope.current.signal.aborted) scope.current = new AbortController();
    const controller = scope.current;
    return () => controller.abort();
  }, [scope]);
  return scope;
}
