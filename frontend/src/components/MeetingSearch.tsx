import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowUpRight, Search, X } from "lucide-react";
import { searchMeetings } from "../services/api";
import type { MeetingMatch, MeetingSearchMode, MeetingSource } from "../types";
import { typeLabel } from "../utils/insightTypes";

const filters: [MeetingSearchMode, string][] = [
  ["all", "All"],
  ["questions", "Open questions"],
  ["commitments", "Action items"],
  ["recurring", "Recurring"],
];

const hints: Record<MeetingSearchMode, string> = {
  all: "Recent meetings",
  questions: "Unanswered questions and pending follow-ups",
  commitments: "Action items from completed meetings",
  recurring: "Action items with the same wording in two or more meetings",
};

function Highlight({ text, query }: { text: string; query: string }) {
  const index = text.toLowerCase().indexOf(query.toLowerCase());
  if (!query || index < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, index)}
      <mark className="rounded-sm bg-brand-amber/30 text-inherit">{text.slice(index, index + query.length)}</mark>
      {text.slice(index + query.length)}
    </>
  );
}

interface Props {
  onClose: () => void;
  onSelect: (source: MeetingSource) => void;
}

export default function MeetingSearch({ onClose, onSelect }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<MeetingSearchMode>("all");
  const [matches, setMatches] = useState<MeetingMatch[]>([]);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const term = query.trim();

  useLayoutEffect(() => {
    const el = dialog.current!;
    el.showModal();
    field.current?.focus();
    return () => el.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    if (!offset) {
      setMatches([]);
      setMore(false);
    }
    const timer = window.setTimeout(async () => {
      try {
        const page = await searchMeetings(term, mode, offset, controller.signal);
        if (controller.signal.aborted) return;
        setMatches((previous) => offset ? [...previous, ...page.matches] : page.matches);
        setMore(page.has_more);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, term && !offset ? 220 : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [term, mode, offset, retry]);

  const description = mode === "all" && term ? "Matches in completed meetings" : hints[mode];

  return (
    <dialog
      ref={dialog}
      aria-labelledby="meeting-search-title"
      onCancel={onClose}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          onClose();
        }
      }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
      className="m-auto max-h-none w-[min(42rem,calc(100%-1rem))] max-w-none overflow-hidden rounded-xl border border-brand-light-gray-1 bg-surface p-0 font-body text-brand-dark-gray shadow-xl backdrop:bg-black/40"
    >
      <div className="flex h-[min(40rem,90dvh)] flex-col overflow-y-auto">
        <div className="border-b border-brand-light-gray-1 px-4 pt-2 sm:px-6 sm:pt-4">
          <div className="mb-2 flex items-center justify-between gap-2">
            <h2 id="meeting-search-title" className="font-display text-lg font-semibold">Search meetings</h2>
            <button type="button" aria-label="Close search" onClick={onClose}
              className="-mr-2 grid h-11 w-11 place-items-center rounded-lg text-brand-gray hover:bg-canvas">
              <X className="h-5 w-5" aria-hidden="true" />
            </button>
          </div>
          <label className="flex min-h-11 items-center gap-2 rounded-lg border border-brand-light-gray-1 bg-canvas px-3 focus-within:border-brand-teal focus-within:ring-1 focus-within:ring-brand-teal">
            <Search aria-hidden="true" className="h-4 w-4 shrink-0 text-brand-gray" />
            <input ref={field} type="search" value={query} maxLength={160}
              aria-label="Search completed meetings"
              placeholder="Search titles, transcripts and insights"
              onChange={(event) => { setQuery(event.target.value); setOffset(0); }}
              className="min-w-0 flex-1 bg-transparent py-2 text-base focus-visible:!outline-none sm:text-sm" />
          </label>
          <div role="group" aria-label="Filter results" className="mt-2 grid grid-cols-2 sm:flex sm:gap-4">
            {filters.map(([key, label]) => (
              <button type="button" key={key} aria-pressed={mode === key}
                onClick={() => { setMode(key); setOffset(0); }}
                className={"min-h-11 border-b-2 px-1 text-sm font-medium " + (mode === key
                  ? "border-brand-teal text-brand-teal-dark" : "border-transparent text-brand-gray hover:text-brand-dark-gray")}>
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="bc-scroll min-h-24 flex-1 overflow-y-auto overscroll-contain">
          <div role="status" className="px-4 pb-1 pt-4 text-xs font-medium text-brand-gray sm:px-6">
            {failed ? "Could not search these meetings." : loading ? "Searching..." : description}
          </div>
          {!loading && !failed && !matches.length && (
            <p className="px-4 py-6 text-sm sm:px-6">
              {term ? "No matches. Try a shorter phrase or another filter." : mode === "all"
                ? "Completed meetings will appear here." : "No matching items in completed meetings."}
            </p>
          )}
          <ul className="divide-y divide-brand-light-gray-1">
            {matches.map(({ id, session_id, kind, name, date, snippet, item_type, meetings }) => (
              <li key={kind + id}>
                <button type="button" onClick={() => onSelect({ id, session_id, kind })}
                  className="group flex min-h-14 w-full items-center gap-3 px-4 py-3 text-left hover:bg-canvas focus-visible:bg-canvas focus-visible:outline-offset-[-2px] sm:px-6">
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-xs text-brand-gray">
                      <span className="font-semibold text-brand-teal-dark">
                        {kind === "insight" ? typeLabel(item_type) : kind === "transcript" ? "Transcript" : "Meeting"}
                      </span>
                      {meetings > 1 && <span>{meetings} meetings</span>}
                      <time dateTime={date}>{new Date(date).toLocaleDateString(undefined, { dateStyle: "medium" })}</time>
                    </span>
                    <span className="mt-1 block text-sm leading-5 [overflow-wrap:anywhere]">
                      <Highlight text={snippet} query={term} />
                    </span>
                    {kind !== "meeting" && <span className="mt-1 block truncate text-xs text-brand-gray">{name}</span>}
                  </span>
                  <ArrowUpRight aria-hidden="true" className="h-4 w-4 shrink-0 text-brand-mid-gray group-hover:text-brand-teal" />
                </button>
              </li>
            ))}
          </ul>
          {!loading && (failed || more) && (
            <button type="button" className="min-h-11 w-full text-sm font-semibold text-brand-teal-dark hover:bg-canvas"
              onClick={() => failed ? setRetry((n) => n + 1) : setOffset(matches.length)}>
              {failed ? "Try again" : "Show more"}
            </button>
          )}
        </div>
      </div>
    </dialog>
  );
}
