import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { OverviewIcon } from "./overviewArt";

export function IncidentDrawer({ open, title, context, views, close, children }: {
  open: boolean; title: string; context?: ReactNode; views?: ReactNode; close: () => void; children: ReactNode;
}) {
  const drawer = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  useLayoutEffect(() => {
    const element = drawer.current;
    if (!element || !open) return;
    const opener = document.activeElement;
    element.showModal();
    element.scrollTop = 0;
    closeButton.current?.focus({ preventScroll: true });
    return () => {
      element.close();
      if (opener instanceof HTMLElement && opener.isConnected && opener !== document.body && opener.getClientRects().length) {
        opener.focus({ preventScroll: true });
      } else {
        document.querySelector<HTMLElement>(".ov-main > section")?.focus({ preventScroll: true });
      }
    };
  }, [open]);

  return <dialog ref={drawer} className="incident-drawer" data-expanded={open && expanded}
    aria-labelledby="incident-drawer-title" onCancel={event => { event.preventDefault(); close(); }}>
    <header className="incident-drawer-header">
      <div className="incident-drawer-titlebar">
      <span className="incident-drawer-alert"><OverviewIcon name="alert" /></span>
      <div className="incident-drawer-identity">
        <h2 id="incident-drawer-title">{title}</h2>
        {context}
      </div>
      <button type="button" className="ov-icon-button" aria-label={expanded ? "Restore drawer width" : "Expand drawer to fullscreen"}
        aria-pressed={expanded} onClick={() => setExpanded(value => !value)}>
        <OverviewIcon name={expanded ? "minimize" : "maximize"} />
      </button>
      <button ref={closeButton} type="button" className="ov-icon-button" aria-label="Close incident details" onClick={close}>
        <OverviewIcon name="close" />
      </button>
      </div>
      {views}
    </header>
    {children}
  </dialog>;
}
