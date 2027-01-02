/** One-hop projection of durable records. No transitive or causal links are inferred. */
export type AtlasNode = { id: string; kind: string; status: string };
export type AtlasEdge = { from: string; to: string; relation: string };
export type AtlasLink = { edge: AtlasEdge; peer?: AtlasNode; direction: "incoming" | "outgoing" | "self" };

export function lineageNeighborhood(nodes: AtlasNode[], edges: AtlasEdge[], focusId: string | null) {
  const records = new Map<string, AtlasNode>();
  for (const node of nodes) if (!records.has(node.id)) records.set(node.id, node);
  const focus = (focusId == null ? undefined : records.get(focusId))
    ?? nodes.find(node => node.kind === "incident") ?? nodes[0];
  const incoming = new Map<string, AtlasNode>(), outgoing = new Map<string, AtlasNode>();
  const links: AtlasLink[] = [];
  if (focus) for (const edge of edges) {
    const fromFocus = edge.from === focus.id, toFocus = edge.to === focus.id;
    if (!fromFocus && !toFocus) continue;
    if (fromFocus && toFocus) {
      links.push({ edge, peer: focus, direction: "self" });
    } else {
      const peer = records.get(fromFocus ? edge.to : edge.from);
      links.push({ edge, peer, direction: fromFocus ? "outgoing" : "incoming" });
      if (peer) (fromFocus ? outgoing : incoming).set(peer.id, peer);
    }
  }
  return { records: [...records.values()], focus, links, incoming: [...incoming.values()], outgoing: [...outgoing.values()] };
}
