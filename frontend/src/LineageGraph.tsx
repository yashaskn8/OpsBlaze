import { useId } from "react";
import { OverviewIcon } from "./overviewArt";

type Node = { id: string; kind: string; status: string };
type Edge = { from: string; to: string; relation: string };

export function LineageGraph({ nodes, edges, busy, inspect }: {
  nodes: Node[]; edges: Edge[]; busy: boolean; inspect: (node: Node) => void;
}) {
  const marker = useId();
  const representatives = new Map<string, Node>();
  for (const node of nodes) if (!representatives.has(node.kind)) representatives.set(node.kind, node);
  const chosen = new Set(representatives.values());
  const visible = [...chosen, ...nodes.filter(node => !chosen.has(node))].slice(0, 12);
  const rows = Math.ceil(visible.length / 3);
  const height = Math.max(100, rows * 90);
  const positions = new Map(visible.map((node, index) => [node.id, {
    x: 100 + (index % 3) * 200, y: 45 + Math.floor(index / 3) * 90,
  }]));
  const links = edges.filter(edge => edge.from !== edge.to && positions.has(edge.from) && positions.has(edge.to));
  return <div className="lineage-preview">
    <p>{visible.length} of {nodes.length} loaded records · {links.length} visible relationships. The record list includes all loaded records.</p>
    <div className="lineage-scroll" role="region" aria-label="Durable lineage graph" tabIndex={0}>
      <div className="lineage-stage" style={{ aspectRatio: `600/${height}` }}>
        <svg viewBox={`0 0 600 ${height}`} aria-hidden="true" preserveAspectRatio="none">
          <defs><marker id={marker} markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0 0 L6 3 L0 6Z" fill="#dd9863"/></marker></defs>
          {links.map((edge, index) => {
            const from = positions.get(edge.from)!;
            const to = positions.get(edge.to)!;
            const dx = to.x - from.x, dy = to.y - from.y;
            const inset = 1 / Math.max(Math.abs(dx) / 79, Math.abs(dy) / 23);
            return <path key={`${edge.from}/${edge.to}/${index}`}
              d={`M ${from.x + dx * inset} ${from.y + dy * inset} L ${to.x - dx * inset} ${to.y - dy * inset}`}
              stroke="#dd9863" strokeOpacity=".7" fill="none" markerEnd={`url(#${marker})`}>
              <title>{edge.relation.replaceAll("_", " ")}</title></path>;
          })}
        </svg>
        {visible.map(node => {
          const position = positions.get(node.id)!;
          const name = node.kind.replaceAll("_", " ");
          const style = { left: `${position.x / 6}%`, top: `${100 * position.y / height}%` };
          const content = <><OverviewIcon name={node.kind === "incident" ? "alert" : "trace"}/><span>{name}{" "}<small>{node.status}</small></span></>;
          return node.kind === "incident" ? <span key={node.id} className="lineage-node lineage-root" style={style}>{content}</span>
            : <button key={node.id} type="button" className="lineage-node" style={style} disabled={busy}
              aria-label={`Inspect ${name} ${node.status} in graph, ${node.id}`} onClick={() => inspect(node)}>{content}</button>;
        })}
      </div>
    </div>
  </div>;
}
