import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RotateCcw, Send } from "lucide-react";
import SafeMarkdown from "../SafeMarkdown";
import type { ModelInfo, Session } from "../../types";
import * as api from "../../services/api";
import { groupModels, optionLabel } from "../../lib/modelOptions";
import { filterSessions, normalizeQuery } from "../../lib/sessionSearch";
import { SEARCH_HINT } from "../SearchHint";

interface MeetingChatProps {
  session: Session;
  history: {
    messages: ChatMsg[];
    sessions?: Session[];
    picker?: { models: ModelInfo[]; preferred: string };
  };
}

interface ChatMsg {
  role: "user" | "assistant";
  content: string;
}

const MAX_HISTORY_MESSAGES = 8;

function trimHistory(messages: ChatMsg[]): ChatMsg[] {
  return messages.slice(-MAX_HISTORY_MESSAGES);
}

const ChatMessageRow = memo(function ChatMessageRow({ message: m }: { message: ChatMsg }) {
  return (
    <div className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[88%] rounded-lg px-4 py-2.5 font-body text-sm leading-relaxed ${
          m.role === "user"
            ? "whitespace-pre-wrap bg-brand-teal text-white"
            : "border border-brand-light-gray-1 bg-brand-light-gray-2 text-brand-dark-gray"
        }`}
      >
        {m.role === "assistant" ? (
          <div className="chat-markdown">
            <SafeMarkdown>
              {m.content}
            </SafeMarkdown>
          </div>
        ) : m.content}
      </div>
    </div>
  );
});

export default function MeetingChat({ session, history }: MeetingChatProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.resolvedLanguage || i18n.language;
  const [messages, setMessages] = useState<ChatMsg[]>(() => history.messages);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [allSessions, setAllSessions] = useState<Session[]>(() => history.sessions ?? []);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set([session.id]));
  const [search, setSearch] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);

  const [models, setModels] = useState<ModelInfo[]>(() => history.picker?.models ?? []);
  const [modelId, setModelId] = useState(history.picker?.preferred ?? "");
  const modelGroups = useMemo(() => groupModels(models), [models, locale]);

  const threadRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // The parent owns this cache for one meeting only. Retry incomplete reads on return.
    const controller = new AbortController();
    const { signal } = controller;
    if (!history.sessions) api.listSessions(signal).then((sessions) => {
      if (signal.aborted) return;
      history.sessions = sessions;
      setAllSessions(sessions);
    }).catch(() => {});
    if (!history.picker) Promise.all([api.listModels(signal), api.listAgents(signal)]).then(([m, agents]) => {
      if (signal.aborted) return;
      const textModels = m.filter((x) => x.supports_text && x.key_available !== false);
      setModels(textModels);
      const analyst = agents.find((a) => a.slug === "consolidated_analyst");
      const preferred = analyst && textModels.some((x) => x.id === analyst.model_id)
        ? analyst.model_id
        : textModels[0]?.id || "";
      history.picker = { models: textModels, preferred };
      setModelId(preferred);
    }).catch(() => {});
    return () => controller.abort();
  }, [history]);

  useEffect(() => {
    threadRef.current?.scrollTo({ top: threadRef.current.scrollHeight });
  }, [messages, busy]);

  useEffect(() => {
    history.messages = messages;
  }, [history, messages]);

  const groupSessions = useMemo(
    () => allSessions.filter((s) => s.id !== session.id && session.group_id && s.group_id === session.group_id),
    [allSessions, session],
  );

  // The same matching the sidebar's find box uses, so a date typed here finds
  // the same sessions it finds there. Groups are not listed on this screen, so
  // there are no group names to match against.
  const searchResults = useMemo(() => {
    if (!normalizeQuery(search)) return [];
    const shown = new Set([session.id, ...groupSessions.map((s) => s.id)]);
    const candidates = allSessions.filter((s) => !shown.has(s.id));
    return filterSessions(candidates, [], search, locale).slice(0, 8);
  }, [search, allSessions, groupSessions, session.id, locale]);

  const toggleSession = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      if (next.size === 0) next.add(session.id);
      return next;
    });
  };

  const selectedExtra = useMemo(
    () => allSessions.filter((s) => selectedIds.has(s.id) && s.id !== session.id && !groupSessions.some((g) => g.id === s.id)),
    [allSessions, selectedIds, groupSessions, session.id],
  );

  const handleSend = async () => {
    const question = input.trim();
    if (!question || busy || !modelId) return;
    const nextMessages = trimHistory([...messages, { role: "user", content: question }]);
    setMessages(nextMessages);
    setInput("");
    setBusy(true);
    setError(null);
    try {
      const res = await api.chat(modelId, [...selectedIds], nextMessages);
      setMessages(trimHistory([...nextMessages, { role: "assistant", content: res.reply }]));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("meetingChat.failed"));
      setMessages(messages); // roll back the optimistic user message
      setInput(question);
    } finally {
      setBusy(false);
    }
  };

  const handleReset = () => {
    setMessages([]);
    setInput("");
    setError(null);
  };

  const sessionCheckbox = (s: Session, removable = false) => (
    <label key={s.id} className="flex items-center gap-1.5 cursor-pointer rounded-full border border-brand-light-gray-1 bg-surface px-2.5 py-1">
      <input
        type="checkbox"
        checked={selectedIds.has(s.id)}
        onChange={() => toggleSession(s.id)}
        disabled={s.id === session.id && selectedIds.size === 1}
        className="h-3.5 w-3.5 rounded border-brand-light-gray-1 text-brand-teal"
      />
      <span className="font-body text-xs text-brand-dark-gray">{s.name}{removable ? "" : ""}</span>
    </label>
  );

  return (
    <div className="flex h-full min-h-[420px] flex-col rounded-xl bg-surface shadow-sm">
      {/* Scope picker */}
      <div className="border-b border-brand-light-gray-1 p-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-body text-xs font-medium text-brand-gray">{t("meetingChat.meetings")}</span>
          {sessionCheckbox(session)}
          {groupSessions.map((s) => sessionCheckbox(s))}
          {selectedExtra.map((s) => sessionCheckbox(s, true))}
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onFocus={() => setSearchFocused(true)}
            onBlur={() => setSearchFocused(false)}
            placeholder={t("meetingChat.addSessions")}
            aria-describedby="chat-scope-search-hint"
            className="w-44 rounded border border-brand-light-gray-1 bg-surface px-2 py-1 font-body text-xs text-brand-dark-gray focus:border-brand-teal"
          />
          <span
            id="chat-scope-search-hint"
            className={`font-body text-xs text-brand-mid-gray ${searchFocused ? "" : "sr-only"}`}
          >
            {t(SEARCH_HINT)}
          </span>
          <select
            value={modelId}
            onChange={(e) => setModelId(e.target.value)}
            className="ml-auto rounded border border-brand-light-gray-1 bg-surface px-2 py-1 font-body text-xs text-brand-dark-gray focus:border-brand-teal"
          >
            {modelGroups.map((group) => (
              <optgroup key={group.provider} label={group.provider}>
                {group.models.map((m) => (
                  <option key={m.id} value={m.id}>{optionLabel(m)}</option>
                ))}
              </optgroup>
            ))}
          </select>
          <button
            type="button"
            onClick={handleReset}
            disabled={busy || messages.length === 0}
            className="inline-flex items-center gap-1.5 rounded border border-brand-light-gray-1 bg-surface px-2.5 py-1 font-body text-xs font-medium text-brand-gray transition-colors hover:border-brand-teal hover:text-brand-teal disabled:cursor-not-allowed disabled:opacity-40"
            title={t("meetingChat.resetTitle")}
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            {t("meetingChat.reset")}
          </button>
        </div>
        {searchResults.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2">
            {searchResults.map((s) => (
              <button
                key={s.id}
                onClick={() => { toggleSession(s.id); setSearch(""); }}
                className="rounded-full border border-dashed border-brand-light-gray-1 px-2.5 py-1 font-body text-xs text-brand-mid-gray hover:border-brand-teal hover:text-brand-teal transition-colors"
              >
                + {s.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Thread */}
      <div ref={threadRef} className="flex-1 space-y-3 overflow-auto p-4">
        {messages.length === 0 && (
          <p className="py-10 text-center font-body text-sm text-brand-mid-gray">
            {t("meetingChat.empty")}
          </p>
        )}
        {messages.map((m, i) => (
          <ChatMessageRow key={i} message={m} />
        ))}
        {busy && <p className="font-body text-xs text-brand-mid-gray">{t("meetingChat.thinking")}</p>}
        {error && <p className="font-body text-xs text-red-600">{error}</p>}
      </div>

      {/* Input */}
      <div className="flex items-center gap-2 border-t border-brand-light-gray-1 p-3">
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") handleSend(); }}
          placeholder={t("meetingChat.placeholder")}
          disabled={busy}
          className="flex-1 rounded-lg border border-brand-light-gray-1 bg-surface px-3 py-2 font-body text-sm text-brand-dark-gray focus:border-brand-teal"
        />
        <button
          type="button"
          onClick={handleSend}
          disabled={busy || !input.trim()}
          className="inline-flex items-center gap-2 rounded-lg bg-brand-teal px-4 py-2 font-body text-sm font-medium text-white transition-colors hover:bg-brand-teal-dark disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Send className="h-4 w-4" aria-hidden="true" />
          {t("meetingChat.send")}
        </button>
      </div>
    </div>
  );
}
