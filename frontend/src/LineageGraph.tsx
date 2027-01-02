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
  const model = useMemo(() => lineageNeighborhood(nodes, edges, focusId), [nodes, edges, focusId]);
  const { records, focus, links, incoming, outgoing } = model;
  const index = Math.min(page, Math.max(0, Math.ceil(links.length / TRANSCRIPT_PAGE) - 1));
  const choose = (next: string) => { setFocusId(next); setPage(0); };
  const inspectable = (n: AtlasNode) => n.kind !== "incident" && n.id.includes(":") && !!n.id.split(":")[1];
  if (!focus) return <p role="status" className="atlas-empty">No durable records are loaded for this incident.</p>;
  const y = (n: number, i: number) => n === 1 ? 50 : n === 2 ? 31 + i * 38 : 18 + i * 32;
  const cluster = (list: AtlasNode[], lane: "in" | "out") => list.slice(0, VISIBLE).map((node, i) => {
    const contents = <><span className="atlas-type">{human(node.kind)}</span>{" "}<strong>{human(node.status)}</strong>{" "}<code>{node.id}</code></>;
    return <div key={node.id} className={"atlas-node atlas-node-" + lane} style={{ top: y(Math.min(list.length, VISIBLE), i) + "%" }}>
      {inspectable(node) ? <button type="button" disabled={busy}
        title={node.id} onClick={() => inspect(node)}>{contents}{" "}<span className="sr-only">Inspect {human(node.kind)} {node.status} in graph</span></button> : <div className="atlas-static" title={node.id}>{contents}</div>}
    </div>;
  });
  return <section className="atlas" aria-label="Durable lineage graph">
    <div className="atlas-heading"><div><span className="casebook-kicker">Evidence atlas</span><h4>Record neighborhood</h4></div>
      <span className="atlas-scope">Loaded records only</span></div>
    <label className="atlas-select">Focus record<select value={focus.id} onChange={event => choose(event.target.value)}>
      {records.map(node => <option value={node.id} key={node.id}>{human(node.kind)} · {node.id}</option>)}
    </select></label>
    <div className="atlas-frame">
      <div className="atlas-legend" aria-hidden="true"><span>Incoming · {incoming.length}</span><span>Focus</span><span>Outgoing · {outgoing.length}</span></div>
      <div className="atlas-stage">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
          {(["in", "out"] as const).map(lane => {
            const peers = (lane === "in" ? incoming : outgoing).slice(0, VISIBLE);
            return peers.map((peer, i) => {
              const h = y(peers.length, i);
              const x = lane === "in" ? 38 : 75;
              return <g key={lane + peer.id}><path d={lane === "in"
                ? `M 25 ${h} C 32 ${h} 32 50 38 50` : `M 62 50 C 68 50 68 ${h} 75 ${h}`} vectorEffect="non-scaling-stroke"/>
                <path className="atlas-tip" d={`M ${x - 0.9} ${(lane === "in" ? 50 : h) - 1.3} L ${x} ${lane === "in" ? 50 : h} l -0.9 1.3`} vectorEffect="non-scaling-stroke"/></g>;
            });
          })}
        </svg>
        {cluster(incoming,"in")}
        {!incoming.length && <span className="atlas-vacant atlas-vacant-in">No loaded incoming peers</span>}
        <div className="atlas-core"><OverviewIcon name={focus.kind === "incident" ? "alert" : "trace"}/><span className="atlas-type">{human(focus.kind)}</span>
          <strong>{human(focus.status)}</strong><code title={focus.id}>{focus.id}</code>
          {inspectable(focus) && <button type="button" disabled={busy} aria-label={`Inspect record: Inspect ${human(focus.kind)} ${focus.status} in graph, ${focus.id}`} onClick={()=>inspect(focus)}>Inspect record</button>}
        </div>
        {cluster(outgoing,"out")}
        {!outgoing.length && <span className="atlas-vacant atlas-vacant-out">No loaded outgoing peers</span>}
      </div>
    </div>
    <p className="atlas-note">{Math.min(incoming.length,VISIBLE)} of {incoming.length} incoming and {Math.min(outgoing.length,VISIBLE)} of {outgoing.length} outgoing peers shown. Arrows follow recorded references, not proven causes.</p>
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
