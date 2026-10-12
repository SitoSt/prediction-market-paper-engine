import { useId, useState, type ReactNode } from "react";

const KEY_PREFIX = "pe.panel.";

function readCollapsed(id: string): boolean {
  try {
    return window.localStorage.getItem(KEY_PREFIX + id) === "1";
  } catch {
    return false;
  }
}

function writeCollapsed(id: string, collapsed: boolean): void {
  try {
    window.localStorage.setItem(KEY_PREFIX + id, collapsed ? "1" : "0");
  } catch {
    // Storage blocked: the panel just does not remember its state.
  }
}

export interface PanelProps {
  // Also the localStorage key suffix for the collapsed state: keep it stable and unique per panel.
  id: string;
  title: string;
  children: ReactNode;
  className?: string;
}

export function Panel({ id, title, children, className }: PanelProps) {
  const [collapsed, setCollapsed] = useState(() => readCollapsed(id));
  const uid = useId();
  const bodyId = `panel-body-${uid}`;
  const titleId = `panel-title-${uid}`;

  function toggle() {
    const next = !collapsed;
    setCollapsed(next);
    writeCollapsed(id, next);
  }

  return (
    <section className={className ? `panel ${className}` : "panel"} aria-labelledby={titleId}>
      <h2 className="panel__title" id={titleId}>
        <button
          type="button"
          className="panel__toggle"
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          onClick={toggle}
        >
          <span>{title}</span>
          <span className="panel__chevron" aria-hidden="true" />
        </button>
      </h2>
      <div className="panel__body" id={bodyId} data-panel-id={id} hidden={collapsed}>
        {children}
      </div>
    </section>
  );
}
