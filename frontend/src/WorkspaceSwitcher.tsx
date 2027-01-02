import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { OverviewIcon } from "./overviewArt";
import { workspaces, type WorkspaceId } from "./workspacePaths";

/** Navigation only: the switcher never runs incident or simulator commands. */
export function WorkspaceSwitcher({ active }: { active: WorkspaceId }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const openedAtHash = useRef("");
  const [query, setQuery] = useState("");
  const words = query.trim().toLowerCase().split(/\s+/u).filter(Boolean);
  const destinations = workspaces.filter(item => {
    const terms = (item.title + " " + item.label + " " + item.description).toLowerCase();
    return words.every(word => terms.includes(word));
  });

  function open() {
    const element = dialog.current;
    if (!element || document.querySelector("dialog[open]")) return;
    openedAtHash.current = window.location.hash;
    setQuery("");
    element.showModal();
    input.current?.focus();
  }

  useEffect(() => {
    // Hashchange is queued asynchronously. An old notification must not close
    // a new switcher opened after the URL already changed.
    const navigate = () => {
      if (dialog.current?.open && window.location.hash !== openedAtHash.current) dialog.current.close();
    };
    function shortcut(event: globalThis.KeyboardEvent) {
      if (!event.defaultPrevented && !event.repeat && event.altKey && !event.shiftKey && !event.ctrlKey &&
        !event.metaKey && (event.key === "/" || event.code === "Slash")) {
        event.preventDefault();
        open();
      }
    }
    window.addEventListener("keydown", shortcut);
    window.addEventListener("hashchange", navigate);
    return () => {
      window.removeEventListener("keydown", shortcut);
      window.removeEventListener("hashchange", navigate);
    };
  }, []);

  function listKeys(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      dialog.current?.close();
      return;
    }
    const links = Array.from(dialog.current?.querySelectorAll<HTMLAnchorElement>("[data-workspace-result]") ?? []);
    if (!links.length || event.isDefaultPrevented() || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      (event.target !== input.current && !links.includes(event.target as HTMLAnchorElement))) return;
    if (event.key === "Enter" && event.target === input.current) {
      event.preventDefault();
      links[0].click();
      return;
    }
    const down = event.key === "ArrowDown";
    if (!down && event.key !== "ArrowUp") return;
    event.preventDefault();
    const at = links.indexOf(document.activeElement as HTMLAnchorElement);
    links[at < 0 ? (down ? 0 : links.length - 1) : (at + (down ? 1 : -1) + links.length) % links.length].focus();
  }

  return <>
    <button className="desk-switcher-trigger" type="button" aria-haspopup="dialog" aria-keyshortcuts="Alt+/"
      aria-label="Switch workspace" title="Switch workspace (Alt+/)" onClick={open}>
      <OverviewIcon name="apps" /><span>Switch workspace</span>
    </button>
    <dialog ref={dialog} className="desk-switcher" aria-labelledby="desk-switch-title" onKeyDown={listKeys}>
      <header><div><p className="desk-index">Command navigation</p><h2 id="desk-switch-title">Switch workspace</h2></div>
        <button className="desk-close" type="button" onClick={() => dialog.current?.close()} aria-label="Close workspace switcher">Close</button>
      </header>
      <label className="desk-switch-input"><OverviewIcon name="search" /><span className="sr-only">Find a workspace</span>
        <input ref={input} type="search" value={query} maxLength={100} onChange={event => setQuery(event.target.value)} placeholder="Find a workspace…" autoComplete="off" />
      </label>
      <p className="sr-only" role="status">{destinations.length} matching workspaces</p>
      <div className="desk-choices" role="navigation" aria-label="Matching workspaces">
        {destinations.map(item => <a data-workspace-result="" key={item.id} href={"#" + item.id}
          aria-current={item.id === active ? "location" : undefined} onClick={event => {
            if (!event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) dialog.current?.close();
          }}>
          <OverviewIcon name={item.icon}/><span><strong>{item.label}</strong><small>{item.description}</small></span>
          {item.id === active ? <em>Current</em> : <OverviewIcon name="arrow"/>}
        </a>)}
      </div>
      {!destinations.length && <p className="desk-no-match">No workspace matches. Try “incidents”, “services” or “telemetry”.</p>}
      <footer><span>Alt + / to open</span><span>↑ ↓ to browse</span><span>Enter to open</span><span>Esc to close</span></footer>
    </dialog>
  </>;
}
