import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import SafeMarkdown from "./SafeMarkdown";
import type {
  DesktopUpdateController,
  ModelInfo,
  ModelPricingResponse,
  ReleaseNote,
} from "../types";
import * as api from "../services/api";
import { formatPerMinuteRate, formatRate } from "../lib/modelPricing";
import { DesktopUpdateCard } from "./DesktopUpdate";
import i18n from "../i18n";

interface AboutCardProps {
  models: ModelInfo[];
  version: string | null;
  desktopUpdate: DesktopUpdateController;
  // Version last seen by this browser before an upgrade; releases newer than
  // it get a "New" badge. Null when there is nothing unread.
  highlightSince?: string | null;
}

// Compact capability summary for the Models & pricing table.
function capabilityLabel(model: ModelInfo): string {
  const caps = [
    model.supports_text ? i18n.t("about.capabilities.text") : null,
    model.supports_live_audio ? i18n.t("about.capabilities.live") : null,
    model.supports_batch_audio ? i18n.t("about.capabilities.batch") : null,
  ].filter(Boolean);
  return caps.length > 0 ? caps.join(", ") : "-";
}

// True when a is a strictly newer semver than b; malformed input sorts as 0.
function isNewerVersion(a: string, b: string): boolean {
  const parse = (v: string) => v.split(".").map((p) => parseInt(p, 10) || 0);
  const [pa, pb] = [parse(a), parse(b)];
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff > 0;
  }
  return false;
}

// Admin -> About tab: current version plus the in-app release-notes history
// served by /api/meta/release-notes (newest first, newest expanded).
export default function AboutCard({ models, version, desktopUpdate, highlightSince }: AboutCardProps) {
  const { t } = useTranslation();
  const [notes, setNotes] = useState<ReleaseNote[]>([]);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [expandedVersion, setExpandedVersion] = useState<string | null>(null);
  const [pricing, setPricing] = useState<ModelPricingResponse | null>(null);
  const [pricingLoading, setPricingLoading] = useState(true);
  const [pricingFailed, setPricingFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    api.listReleaseNotes(controller.signal)
      .then((n) => {
        if (controller.signal.aborted) return;
        setNotes(n);
        setExpandedVersion(n[0]?.version ?? null);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        console.error("Failed to load release notes", err);
        setFailed(true);
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    api.getModelPricing(controller.signal)
      .then((pricingResponse) => {
        if (!controller.signal.aborted) setPricing(pricingResponse);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        console.error("Failed to load model pricing", err);
        setPricingFailed(true);
      })
      .finally(() => { if (!controller.signal.aborted) setPricingLoading(false); });
    return () => controller.abort();
  }, []);

  return (
    <div className="space-y-4">
      <div className="rounded-xl bg-surface p-5 shadow-sm ring-1 ring-brand-light-gray-1/60">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div>
            <h2 className="font-display text-base font-bold text-brand-dark-gray">Backchannel</h2>
            <p className="mt-0.5 font-body text-xs text-brand-gray">
              {t("about.subtitle")}
            </p>
          </div>
          <span className="rounded-full bg-brand-teal/10 px-3 py-1 font-mono text-sm font-semibold text-brand-teal">
            {version ? `v${version}` : t("about.versionUnavailable")}
          </span>
        </div>
      </div>

      <DesktopUpdateCard update={desktopUpdate} />

      <section>
        <div className="mb-3">
          <h2 className="font-display text-sm font-bold uppercase tracking-wider text-brand-mid-gray">{t("about.releaseNotes")}</h2>
          <p className="mt-0.5 font-body text-xs text-brand-mid-gray">{t("about.releaseNotesBody")}</p>
        </div>

        {loading && (
          <p className="font-body text-sm text-brand-mid-gray">{t("about.releaseNotesLoading")}</p>
        )}
        {failed && (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 font-body text-xs text-amber-900">
            {t("about.releaseNotesFailed")}
          </p>
        )}

        <div className="space-y-2">
          {notes.map((note) => {
            const expanded = expandedVersion === note.version;
            const isCurrent = version !== null && note.version === version;
            const isUnread = !!highlightSince && isNewerVersion(note.version, highlightSince);
            return (
              <div key={note.version} className="rounded-xl bg-surface shadow-sm ring-1 ring-brand-light-gray-1/60">
                <button
                  type="button"
                  onClick={() => setExpandedVersion(expanded ? null : note.version)}
                  aria-expanded={expanded}
                  className="flex w-full items-center gap-2.5 px-5 py-3 text-left transition-colors hover:bg-brand-light-gray-2/60"
                >
                  <svg className={`h-3 w-3 shrink-0 text-brand-mid-gray transition-transform ${expanded ? "rotate-90" : ""}`} fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
                  </svg>
                  <span className="font-mono text-xs font-semibold text-brand-dark-gray">v{note.version}</span>
                  {isCurrent && (
                    <span className="rounded-full bg-brand-teal/10 px-2 py-0.5 font-body text-[10px] font-medium text-brand-teal">
                      {t("about.current")}
                    </span>
                  )}
                  {isUnread && (
                    <span className="rounded-full bg-brand-teal px-2 py-0.5 font-body text-[10px] font-semibold text-white" title={t("about.releasedSince", { version: highlightSince })}>
                      {t("about.new")}
                    </span>
                  )}
                  <span className="min-w-0 flex-1 truncate font-body text-sm text-brand-gray">{note.title}</span>
                  <span className="shrink-0 font-body text-[11px] text-brand-mid-gray">{note.date}</span>
                </button>
                {expanded && (
                  <div className="border-t border-brand-light-gray-1/70 px-5 py-4 font-body text-sm text-brand-dark-gray">
                    <div className="chat-markdown">
                      <SafeMarkdown>{note.body}</SafeMarkdown>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>

      <section>
        <div className="mb-3">
          <h2 className="font-display text-sm font-bold uppercase tracking-wider text-brand-mid-gray">{t("about.modelsPricing")}</h2>
          <p className="mt-0.5 font-body text-xs text-brand-mid-gray">
            {t("about.modelsPricingBody")}
          </p>
        </div>

        {pricingLoading && (
          <p className="font-body text-sm text-brand-mid-gray">{t("about.modelPricingLoading")}</p>
        )}
        {pricingFailed && (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 font-body text-xs text-amber-900">
            {t("about.modelPricingFailed")}
          </p>
        )}

        {!pricingLoading && !pricingFailed && (
          <div className="rounded-xl bg-surface shadow-sm ring-1 ring-brand-light-gray-1/60">
            <div className="overflow-x-auto">
              <table className="min-w-full text-left font-body text-sm">
                <thead className="text-xs uppercase tracking-wide text-brand-gray">
                  <tr className="border-b border-brand-light-gray-1/70">
                    <th scope="col" className="px-5 py-3 font-semibold">{t("about.headers.model")}</th>
                    <th scope="col" className="px-5 py-3 font-semibold">{t("about.headers.provider")}</th>
                    <th scope="col" className="px-5 py-3 font-semibold">{t("about.headers.capabilities")}</th>
                    <th scope="col" className="px-5 py-3 text-right font-semibold">{t("about.headers.input")}</th>
                    <th scope="col" className="px-5 py-3 text-right font-semibold">{t("about.headers.output")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-brand-light-gray-1/70">
                  {models.map((model) => {
                    const rates = pricing?.models[model.id] ?? null;
                    const isFree = rates !== null && rates.input_per_million === 0 && rates.output_per_million === 0;
                    // Billed by audio duration rather than tokens, so the two
                    // per-1M columns do not apply and a bare "-" would read as
                    // "no published price" when there is one.
                    const perMinute =
                      rates !== null && rates.input_per_million === null && rates.per_minute !== null
                        ? rates.per_minute
                        : null;
                    return (
                      <tr key={model.id}>
                        <td className="px-5 py-2.5">
                          <span className="font-medium text-brand-dark-gray">{model.name}</span>
                          <span className="ml-2 font-mono text-[11px] text-brand-mid-gray">{model.id}</span>
                        </td>
                        <td className="px-5 py-2.5 text-brand-gray">{model.provider}</td>
                        <td className="px-5 py-2.5 text-xs text-brand-mid-gray">{capabilityLabel(model)}</td>
                        {isFree ? (
                          <td colSpan={2} className="px-5 py-2.5 text-right">
                            <span className="rounded-full bg-brand-teal/10 px-2 py-0.5 text-[11px] font-semibold text-brand-teal">{t("about.free")}</span>
                          </td>
                        ) : perMinute !== null ? (
                          <td colSpan={2} className="px-5 py-2.5 text-right tabular-nums text-brand-gray">
                            {formatPerMinuteRate(perMinute)}
                          </td>
                        ) : (
                          <>
                            <td className="px-5 py-2.5 text-right tabular-nums text-brand-gray">{formatRate(rates?.input_per_million)}</td>
                            <td className="px-5 py-2.5 text-right tabular-nums text-brand-gray">{formatRate(rates?.output_per_million)}</td>
                          </>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="border-t border-brand-light-gray-1/70 px-5 py-3 font-body text-xs text-brand-mid-gray">
              {t("about.pricesAsOf", { date: pricing?.as_of ?? t("about.unknown") })}
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
