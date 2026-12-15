import { useLayoutEffect, useMemo, useState } from "react";
import { useRequestScope } from "./useRequestScope";
import type { CallSegment, Directive, Document, Question, Session, SessionSynthesis, Speaker, TranscriptEntry } from "../types";
import {
  getSynthesis,
  getSession,
  listDirectives,
  listDocuments,
  listQuestions,
  listSegments,
  listSpeakers,
  listTranscripts,
} from "../services/api";

export { reconcileRefusedSession } from "../lib/callRefusal";

export function useSession(sessionId: string | null) {
  const [session, setSession] = useState<Session | null>(null);
  const [directives, setDirectives] = useState<Directive[]>([]);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [segments, setSegments] = useState<CallSegment[]>([]);
  const [speakers, setSpeakers] = useState<Speaker[]>([]);
  const [transcripts, setTranscripts] = useState<TranscriptEntry[]>([]);
  const [synthesis, setSynthesis] = useState<SessionSynthesis | null>(null);
  const [liveSynthesis, setLiveSynthesis] = useState<SessionSynthesis | null>(null);
  const [loading, setLoading] = useState(false);

  const scope = useRequestScope(sessionId);
  const reads = useMemo(() => {
    // A scope belongs to a single visit. Within the visit, a slower read may
    // not undo a newer refresh of the same resource.
    const latest = new Map<string, symbol>();
    const editsDuringRead = new Map<string, Partial<Question>>();
    async function read<T>(
      key: string, fetch: (id: string, signal: AbortSignal) => Promise<T>, apply: (data: T) => void,
    ) {
      const { signal } = scope.current;
      if (!sessionId || signal.aborted) return;
      const token = Symbol();
      latest.set(key, token);
      try {
        const data = await fetch(sessionId, signal);
        if (signal.aborted || latest.get(key) !== token) return;
        apply(data);
        return data;
      } catch (error) {
        if (!signal.aborted && latest.get(key) === token) throw error;
      } finally {
        if (latest.get(key) === token) latest.delete(key);
      }
    }

    return {
      refreshSession: async () => { await read("session", getSession, setSession); },
      refreshDirectives: async () => { await read("directives", listDirectives, setDirectives); },
      refreshDocuments: async () => { await read("documents", listDocuments, setDocuments); },
      refreshSegments: async () => { await read("segments", listSegments, setSegments); },
      refreshSpeakers: async () => { await read("speakers", listSpeakers, setSpeakers); },
      refreshTranscripts: async () => { await read("transcripts", listTranscripts, setTranscripts); },
      refreshSynthesis: (mode = "post_call") => read(mode,
        (id, signal) => getSynthesis(id, mode, false, signal),
        mode === "live" ? setLiveSynthesis : setSynthesis),
      refreshQuestions: async () => {
        editsDuringRead.clear();
        await read("questions", listQuestions, (rows) => {
          setQuestions(editsDuringRead.size ? rows.map((row) =>
            editsDuringRead.has(row.id) ? { ...row, ...editsDuringRead.get(row.id) } : row) : rows);
          editsDuringRead.clear();
        });
      },
      patchQuestion: (id: string, patch: Partial<Question>) => {
        if (scope.current.signal.aborted) return;
        if (latest.has("questions")) editsDuringRead.set(id, { ...editsDuringRead.get(id), ...patch });
        setQuestions((rows) => rows.map((row) => row.id === id ? { ...row, ...patch } : row));
      },
    };
  }, [scope, sessionId]);

  useLayoutEffect(() => {
    setSession(null);
    setDirectives([]);
    setDocuments([]);
    setQuestions([]);
    setSegments([]);
    setSpeakers([]);
    setTranscripts([]);
    setSynthesis(null);
    setLiveSynthesis(null);
    setLoading(Boolean(sessionId));
    if (!sessionId) return;
    const { signal } = scope.current;
    void Promise.allSettled([
      reads.refreshSession(), reads.refreshDirectives(), reads.refreshDocuments(),
      reads.refreshQuestions(), reads.refreshSegments(), reads.refreshSpeakers(),
      reads.refreshTranscripts(), reads.refreshSynthesis(), reads.refreshSynthesis("live"),
    ]).then((results) => {
      if (signal.aborted) return;
      if (results.some((result) => result.status === "rejected")) {
        console.error("Some session data could not be loaded");
      }
      setLoading(false);
    });
  }, [reads, scope, sessionId]);

  return {
    // Mount the destination once its lists are ready for search-result focus.
    session: loading ? null : session,
    directives, documents, questions, segments, speakers, transcripts,
    synthesis, liveSynthesis, loading, scope, ...reads,
  };
}
