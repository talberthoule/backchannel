import { useState } from "react";
import { useTranslation } from "react-i18next";

const SIZE = 40;

export function useListPage(total: number, scope = "", initialIndex = -1) {
  const [cursor, setCursor] = useState(() => ({
    scope, page: Math.floor(Math.max(initialIndex, 0) / SIZE),
  }));
  const last = Math.max(0, Math.ceil(total / SIZE) - 1);
  const page = scope === cursor.scope ? Math.min(cursor.page, last) : 0;
  // A new filter or source must never inherit the previous list's offset.
  if (scope !== cursor.scope || page !== cursor.page) setCursor({ scope, page });
  const start = page * SIZE;
  return { start, end: Math.min(start + SIZE, total), total, page, last,
    select: (target: number) => setCursor({ scope, page: target }) };
}

export function ListPager({ range, label }: { range: ReturnType<typeof useListPage>; label: string }) {
  const { t } = useTranslation();
  const { start, end, total, page, last, select } = range;
  if (!last) return null;
  return (
    <nav aria-label={label} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2">
      <span role="status" className="font-body text-sm tabular-nums text-brand-gray">
        {start + 1}&ndash;{end} / {total}
      </span>
      <div className="flex max-w-full flex-wrap gap-1">
        {[
          { action: "first", target: 0 },
          { action: "previous", target: page - 1 },
          { action: "next", target: page + 1 },
          { action: "last", target: last },
        ].map(({ action, target }) => (
          <button key={action} type="button" disabled={target === page || target < 0 || target > last}
            onClick={() => select(target)}
            className="min-h-11 rounded-md px-2 font-body text-sm text-brand-dark-gray hover:bg-brand-light-gray-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-teal disabled:cursor-not-allowed disabled:opacity-40">
            {t(`paging.${action}`)}
          </button>
        ))}
      </div>
    </nav>
  );
}
