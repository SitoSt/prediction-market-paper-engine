import { displayName } from "../format";
import { useState, type KeyboardEvent, type ReactNode } from "react";

export const PAGE_ROWS = 200;
export const MAX_ROWS = 400;

// 200 rows first, "Ver más" raises the limit to the hard cap of 400. No virtualization.
// `resetKey` (e.g. the active filters) puts the limit back to 200 when it changes.
export function useRowLimit(total: number, resetKey: string = "") {
  const [limit, setLimit] = useState(PAGE_ROWS);
  const [seenKey, setSeenKey] = useState(resetKey);
  if (seenKey !== resetKey) {
    setSeenKey(resetKey);
    setLimit(PAGE_ROWS);
  }
  const shown = Math.min(total, limit);
  return {
    shown,
    canMore: limit < MAX_ROWS && total > limit,
    more: () => setLimit(MAX_ROWS),
    truncated: total > shown,
  };
}

export function RowNote({ shown, total }: { shown: number; total: number }) {
  return shown < total ? (
    <p className="note" data-testid="row-note">
      Mostrando {shown} de {total}
    </p>
  ) : null;
}

export function MoreButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="more" onClick={onClick}>
      Ver más
    </button>
  );
}

// A focusable row: Enter or Space selects it. The selected row is marked by a
// text marker and a border, not by colour alone.
export function SelectableRow({
  selected,
  onSelect,
  children,
}: {
  selected: boolean;
  onSelect: (() => void) | null;
  children: ReactNode;
}) {
  function onKeyDown(e: KeyboardEvent<HTMLTableRowElement>) {
    if (onSelect === null || e.target !== e.currentTarget) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onSelect();
    }
  }
  return (
    <tr
      className={selected ? "row row--selected" : "row"}
      tabIndex={onSelect === null ? undefined : 0}
      aria-current={selected ? "true" : undefined}
      onClick={onSelect ?? undefined}
      onKeyDown={onKeyDown}
    >
      {children}
    </tr>
  );
}

export function SelectedMark({ selected }: { selected: boolean }) {
  return selected ? (
    <>
      <span aria-hidden="true">▸ </span>
      <span className="sr-only">Seleccionada: </span>
    </>
  ) : null;
}

// Untrusted text (pool names, ids) isolated for bidi and cleaned of control characters.
export function Name({ text }: { text: string }) {
  return <bdi>{displayName(text)}</bdi>;
}
