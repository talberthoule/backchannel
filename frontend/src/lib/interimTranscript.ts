import type { TranscriptEntry } from "../types";

// Preview text changes faster than saved entries. Only the live tail subscribes.
export function createInterimTranscript() {
  let entry: TranscriptEntry | null = null;
  const listeners = new Set<() => void>();
  function publish(next: TranscriptEntry | null) {
    if (entry === next) return;
    entry = next;
    for (const listener of listeners) listener();
  }
  return {
    getSnapshot: () => entry,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    append(text: string) {
      if (!text) return;
      publish({
        text: ((entry?.text ?? "") + text).slice(-500),
        timestamp: new Date().toISOString(),
        interim: true,
      });
    },
    clear: () => publish(null),
  };
}

export type InterimTranscript = ReturnType<typeof createInterimTranscript>;
