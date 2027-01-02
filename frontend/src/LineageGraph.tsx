import { useId, useMemo, useState } from "react";
import { OverviewIcon } from "./overviewArt";
import { lineageNeighborhood, type AtlasNode, type AtlasEdge } from "./lineageAtlas";
import "./casebook.css";

const human = (s: string) => s.replaceAll("_", " ");
const VISIBLE = 3;
const TRANSCRIPT_PAGE = 10;

export function LineageGraph({ nodes, edges, busy, inspect }: {
  nodes: AtlasNode[]; edges: AtlasEdge[]; busy: boolean; inspect: (node: AtlasNode) => void;
}) {
  const id = useId();
  const [focusId, setFocusId] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [inspectedId, setInspectedId] = useState<string | null>(null);
  const model = useMemo(() => lineageNeighborhood(nodes, edges, focusId), [nodes, edges, focusId]);
  const { records, focus, links, incoming, outgoing } = model;
  const index = Math.min(page, Math.max(0, Math.ceil(links.length / TRANSCRIPT_PAGE) - 1));
  const choose = (next: string) => { setFocusId(next); setPage(0); setInspectedId(null); };
  const examine = (node: AtlasNode) => { setInspectedId(node.id); inspect(node); };
  const inspectable = (n: AtlasNode) => n.kind !== "incident" && n.id.includes(":") && !!n.id.split(":")[1];
  if (!focus) return <p role="status" className="atlas-empty">No durable records are loaded for this incident.</p>;
  const y = (n: number, i: number) => n === 1 ? 50 : n === 2 ? 31 + i * 38 : 17 + i * 33;
  const missing = links.filter(link => !link.peer).length;
  const inspectTitle = (n: AtlasNode) => `${human(n.kind)} · ${human(n.status)} · ${n.id}`;
  const cluster = (list: AtlasNode[], lane: "in" | "out") => list.slice(0, VISIBLE).map((node, i) => {
    const contents = <><span className="atlas-type"><OverviewIcon name={node.kind === "incident" ? "alert" : node.kind === "evidence" ? "files" : node.kind === "probe" ? "target" : node.kind === "outcome" ? "files" : node.kind === "effect" ? "bolt" : "trace"}/>{human(node.kind)}</span>{" "}<strong>{human(node.status)}</strong>{" "}<code>{node.id}</code></>;
    return <div key={node.id} className={"atlas-node atlas-node-" + lane} style={{ top: y(Math.min(list.length, VISIBLE), i) + "%" }} data-status={node.status} data-inspected={inspectedId === node.id || undefined}>
      {inspectable(node) ? <button type="button" disabled={busy}
        title={inspectTitle(node)} onClick={() => examine(node)}>{contents}{" "}<span className="sr-only">Inspect {human(node.kind)} {node.status} in graph</span></button> : <div className="atlas-static" title={inspectTitle(node)}>{contents}</div>}
    </div>;
  });
  return <section className="atlas" aria-label="Durable lineage graph">
    <div className="atlas-heading"><div className="atlas-title"><span className="atlas-emblem"><OverviewIcon name="trace"/></span><div><span className="casebook-kicker">Durable lineage</span><h4>Record neighborhood</h4></div></div>
      <span className="atlas-scope">Loaded records only</span></div>
    <dl className="atlas-facts"><div><dt>Records loaded</dt><dd>{records.length}</dd></div>
      <div><dt>Focused links</dt><dd>{links.length}</dd></div>
      <div><dt>Missing peers</dt><dd data-missing={missing > 0}>{missing}</dd></div></dl>
    <label className="atlas-select">Focus record<select value={focus.id} onChange={event => choose(event.target.value)}>
      {records.map(node => <option value={node.id} key={node.id}>{human(node.kind)} · {node.id}</option>)}
    </select></label>
    <div className="atlas-frame">
      <div className="atlas-legend" aria-hidden="true"><span><small>01 /</small> Incoming <b>{incoming.length}</b></span><span><small>02 /</small> Focus</span><span><small>03 /</small> Outgoing <b>{outgoing.length}</b></span></div>
      <div className="atlas-stage" data-focused={focus.id}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
          {(["in", "out"] as const).map(lane => {
            const peers = (lane === "in" ? incoming : outgoing).slice(0, VISIBLE);
            return peers.map((peer, i) => {
              const h = y(peers.length, i);
              const x = lane === "in" ? 35 : 76;
              return <g key={focus.id + lane + peer.id} data-inspected={inspectedId === peer.id || undefined}><path d={lane === "in"
                ? `M 24 ${h} H 29 L 35 50` : `M 65 50 L 71 ${h} H 76`} vectorEffect="non-scaling-stroke"/>
                <path className="atlas-tip" d={`M ${x - 0.9} ${(lane === "in" ? 50 : h) - 1.3} L ${x} ${lane === "in" ? 50 : h} l -0.9 1.3`} vectorEffect="non-scaling-stroke"/></g>;
            });
          })}
        </svg>
        {cluster(incoming,"in")}
        {!incoming.length && <span className="atlas-vacant atlas-vacant-in">No loaded incoming peers</span>}
        <div className="atlas-core" data-status={focus.status} data-inspected={inspectedId === focus.id || undefined} title={inspectTitle(focus)}><span className="atlas-coremark"><OverviewIcon name={focus.kind === "incident" ? "alert" : "trace"}/></span><span className="atlas-type">{human(focus.kind)}</span>
          <strong>{human(focus.status)}</strong><code title={focus.id}>{focus.id}</code>
          {inspectable(focus) && <button type="button" disabled={busy} aria-label={`Inspect record: Inspect ${human(focus.kind)} ${focus.status} in graph, ${focus.id}`} onClick={()=>examine(focus)}>Inspect record</button>}
        </div>
        {cluster(outgoing,"out")}
        {!outgoing.length && <span className="atlas-vacant atlas-vacant-out">No loaded outgoing peers</span>}
      </div>
    </div>
    <p className="atlas-note"><span className="atlas-swatch" aria-hidden="true"/> <span>Arrows follow recorded references, not proven causes. Amber emphasis marks the requested source record, not proof strength. {Math.min(incoming.length,VISIBLE)} of {incoming.length} incoming and {Math.min(outgoing.length,VISIBLE)} of {outgoing.length} outgoing peers shown.</span></p>
    <details className="atlas-transcript"><summary>Relationships for this record <span>{links.length}</span></summary>
      {!links.length ? <p className="atlas-note">No direct relationships in the loaded pages.</p> : <>
        <p className="atlas-note">Read each row from source to destination. Choose a connected record to recenter the diagram.</p>
        <ol start={index * TRANSCRIPT_PAGE + 1}>{links.slice(index * TRANSCRIPT_PAGE, (index + 1) * TRANSCRIPT_PAGE).map(({edge,peer,direction}, i) =>
          <li key={i}><span className="atlas-direction">{direction === "self" ? "Self reference" : direction}</span>
            <strong>{human(edge.relation)}</strong>
            <p><code>{edge.from}</code><span aria-label="to"> → </span><code>{edge.to}</code></p>
            {direction !== "self" && (peer ? <button type="button" onClick={()=>choose(peer.id)}>Focus {human(peer.kind)}</button> : <small>Other endpoint not loaded</small>)}
          </li>)}</ol>
        {links.length > TRANSCRIPT_PAGE && <div className="atlas-pager" role="group" aria-label="Relationship pages">
          <button type="button" disabled={!index} onClick={()=>setPage(index-1)}>Previous</button>
          <span id={id} aria-live="polite">Page {index+1} of {Math.ceil(links.length / TRANSCRIPT_PAGE)}</span>
          <button type="button" disabled={(index+1)*TRANSCRIPT_PAGE >= links.length} onClick={()=>setPage(index+1)}>Next</button>
        </div>}
      </>}
    </details>
  </section>;
}
