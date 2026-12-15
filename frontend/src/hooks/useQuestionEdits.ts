import { useCallback, useLayoutEffect, useMemo, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import type { Question } from "../types";
import { updateQuestion } from "../services/api";

type Edit = Partial<Pick<Question, "vote" | "starred" | "dismissed">>;
type Pending = { id: string; patch: Edit };

export function useQuestionEdits(
  sessionId: string | null,
  scope: { current: AbortController },
  questions: Question[],
  save: (id: string, patch: Edit) => void,
  setLive: Dispatch<SetStateAction<Question[]>>,
  onError: () => void,
) {
  const [pending, setPending] = useState<Pending[]>([]);
  const writes = useMemo(() => new Map<string, Promise<void>>(), [scope]);
  useLayoutEffect(() => setPending([]), [scope]);

  // Overlay unconfirmed fields only. Dropping a failed edit restores the
  // latest confirmed value, including intervening updates from the socket.
  const visible = useMemo(() => {
    if (!pending.length) return questions;
    const changes = new Map<string, Edit>();
    for (const { id, patch } of pending) changes.set(id, { ...changes.get(id), ...patch });
    return questions.map((row) => changes.has(row.id) ? { ...row, ...changes.get(row.id) } : row);
  }, [questions, pending]);

  const edit = useCallback(async (id: string, patch: Edit) => {
    const { signal } = scope.current;
    if (!sessionId || signal.aborted) return;
    const item = { id, patch };
    setPending((items) => [...items, item]);
    // Serialize rapid clicks on the same row without delaying other rows.
    const write = (writes.get(id) ?? Promise.resolve()).then(async () => {
      try {
        const saved = await updateQuestion(sessionId, id, patch);
        if (signal.aborted) return;
        const confirmed = Object.fromEntries(Object.keys(patch).map((key) => [key, saved[key as keyof Edit]]));
        save(id, confirmed);
        setLive((rows) => rows.map((row) => row.id === id ? { ...row, ...confirmed } : row));
      } catch {
        if (!signal.aborted) onError();
      } finally {
        if (!signal.aborted) setPending((items) => items.filter((other) => other !== item));
      }
    });
    writes.set(id, write);
    await write;
    if (writes.get(id) === write) writes.delete(id);
  }, [sessionId, scope, writes, save, setLive, onError]);

  return {
    allQuestions: visible,
    handleStarQuestion: useCallback((id: string, starred: boolean) => edit(id, { starred }), [edit]),
    handleVoteQuestion: useCallback((id: string, vote: number) => edit(id, { vote }), [edit]),
    handleDismissQuestion: useCallback((id: string) => edit(id, { dismissed: true }), [edit]),
  };
}
