import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from "d3-force";
import { useApp } from "../App.jsx";
import { FLAGS, cls, isFloat, matches, worst } from "../lib.js";

const DIST = { contain: 46, ref: 120, si: 150, cite: 70, user: 110 };
const STRENGTH = { contain: 0.75, ref: 0.08, si: 0.05, cite: 0.1, user: 0.12 };
const short = (s, n) => (s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s);

/** Nodes and links of the paper, laid out by a force simulation that is seeded from the paper's order:
 *  the top-level sections sit around an ellipse, clockwise from the top, so the layout is the same on
 *  every visit and still reads in order. */
function layout(G, ix, opts, refs) {
  const tops = ix.roots.filter((n) => (opts.si || n.main)
    && !(n.kind === "section" && !n.title.replace("(untitled)", "").trim() && !ix.kidsOf(n.id).length));
  const sections = tops.filter((n) => n.kind === "section");
  const nodes = [], links = [], byId = new Map();
  const add = (node) => { nodes.push(node); byId.set(node.id, node); return node; };
  const RX = 560, RY = 400, GOLD = 2.39996;

  sections.forEach((t, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, sections.length);
    const hue = Math.round((i * 360) / Math.max(1, sections.length) + 18) % 360;
    const hx = RX * Math.cos(a), hy = RY * Math.sin(a);
    add({ id: t.id, n: t, kind: "section", level: 1, hue, r: Math.min(30, 13 + Math.sqrt(t.total_words) / 5), x: hx, y: hy, hx, hy, pull: 0.32 });
    let k = 0;
    const walk = (parent, depth) => {
      for (const c of ix.kidsOf(parent.id)) {
        k += 1;
        const p = byId.get(parent.id);
        const x = p.x + Math.cos(k * GOLD) * (30 + 9 * Math.sqrt(k)), y = p.y + Math.sin(k * GOLD) * (30 + 9 * Math.sqrt(k));
        const r = c.kind === "section" ? 10 : isFloat(c) ? 8.5 : Math.min(10, 3.6 + Math.sqrt(c.words) / 3.2);
        add({ id: c.id, n: c, kind: c.kind, level: depth + 1, hue, r, x, y, hx, hy, pull: 0.02 });
        links.push({ source: parent.id, target: c.id, kind: "contain" });
        if (c.kind === "section") walk(c, depth + 1);
      }
    };
    walk(t, 1);
  });
  for (const t of tops) {   // a block before the first heading (the abstract) sits at the top
    if (t.kind !== "section") add({ id: t.id, n: t, kind: t.kind, level: 1, hue: 0, r: 7, x: 0, y: -RY - 70, hx: 0, hy: -RY - 70, pull: 0.3 });
  }
  for (const e of G.edges) if (byId.has(e.source) && byId.has(e.target)) links.push({ source: e.source, target: e.target, kind: e.kind });
  for (const k of G.links) if (byId.has(k.src) && byId.has(k.dst)) links.push({ source: k.src, target: k.dst, kind: "user", label: k.label });
  if (opts.cites) {
    const citing = new Map();
    for (const node of nodes) for (const key of node.n.cites || []) (citing.get(key) || citing.set(key, []).get(key)).push(node);
    for (const [key, who] of citing) {
      const x = who.reduce((a, w) => a + w.x, 0) / who.length, y = who.reduce((a, w) => a + w.y, 0) / who.length;
      const r = refs && refs[key];
      add({ id: `ref:${key}`, kind: "cite", refKey: key, hue: 0, r: 3.2 + Math.min(4, who.length), x: x * 0.82, y: y * 0.82, hx: 0, hy: 0, pull: 0.012,
        title: r ? `${r.authors || "?"} ${r.year}`.trim() : key, sub: r ? r.title : "" });
      for (const w of who) links.push({ source: w.id, target: `ref:${key}`, kind: "cite" });
    }
  }
  const sim = forceSimulation(nodes)
    .force("link", forceLink(links).id((d) => d.id).distance((l) => DIST[l.kind]).strength((l) => STRENGTH[l.kind]))
    .force("charge", forceManyBody().strength((d) => (d.kind === "section" ? -330 : d.kind === "cite" ? -40 : -85)).distanceMax(620))
    .force("collide", forceCollide().radius((d) => d.r + 5).strength(0.9))
    .force("x", forceX((d) => d.hx).strength((d) => d.pull))
    .force("y", forceY((d) => d.hy).strength((d) => d.pull))
    .stop();
  for (let i = 0; i < 340; i++) sim.tick();
  const adj = new Map();
  for (const l of links) {
    if (l.kind === "contain") continue;
    (adj.get(l.source.id) || adj.set(l.source.id, new Set()).get(l.source.id)).add(l.target.id);
    (adj.get(l.target.id) || adj.set(l.target.id, new Set()).get(l.target.id)).add(l.source.id);
  }
  return { nodes, links, byId, adj };
}

/** What lights up with a node: its links, and through a shared reference the other paragraphs that cite it. */
function focusOf(id, g) {
  const out = new Set([id]);
  for (const o of g.adj.get(id) || []) {
    out.add(o);
    if (o.startsWith("ref:") && !id.startsWith("ref:")) for (const p of g.adj.get(o) || []) out.add(p);
  }
  return out;
}

export default function GraphView({ opts }) {
  const { G, ix, refs, selId, pick, select, go, hovered, setHovered, q, issuesOnly, flagFilter, linkFrom } = useApp();
  const host = useRef(null), svg = useRef(null), drag = useRef(null);
  const [size, setSize] = useState({ w: 900, h: 600 });
  const [view, setView] = useState(null);                // {x, y, k}: pan and zoom
  const [moved, setMoved] = useState({});                // nodes the user dragged, id -> {x, y}
  const refsReady = !!refs;
  const g = useMemo(() => layout(G, ix, opts, refs), [G, ix, opts.cites, opts.si, refsReady]);   // eslint-disable-line react-hooks/exhaustive-deps
  const pos = useCallback((node) => moved[node.id] || node, [moved]);

  useLayoutEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(host.current);
    return () => ro.disconnect();
  }, []);
  const fit = useCallback(() => {
    if (!g.nodes.length) return;
    const xs = g.nodes.map((n) => pos(n).x), ys = g.nodes.map((n) => pos(n).y);
    const x0 = Math.min(...xs) - 60, x1 = Math.max(...xs) + 60, y0 = Math.min(...ys) - 50, y1 = Math.max(...ys) + 60;
    const k = Math.max(0.15, Math.min(1.6, Math.min(size.w / (x1 - x0), size.h / (y1 - y0))));
    setView({ k, x: size.w / 2 - (k * (x0 + x1)) / 2, y: size.h / 2 - (k * (y0 + y1)) / 2 });
  }, [g, pos, size]);
  useEffect(() => { setMoved({}); setView(null); }, [g]);
  useEffect(() => { if (!view && size.w > 0) fit(); }, [view, fit, size.w]);

  // wheel zoom around the pointer (a native listener: React's wheel events are passive)
  useEffect(() => {
    const el = svg.current;
    const onWheel = (e) => {
      e.preventDefault();
      const box = el.getBoundingClientRect(), px = e.clientX - box.left, py = e.clientY - box.top;
      setView((v) => {
        if (!v) return v;
        const k = Math.max(0.15, Math.min(4, v.k * Math.exp(-e.deltaY * 0.0015)));
        return { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k };
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  const onDown = (e, node) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    svg.current.setPointerCapture(e.pointerId);
    const p = node ? pos(node) : null;
    drag.current = { node, sx: e.clientX, sy: e.clientY, ox: node ? p.x : view.x, oy: node ? p.y : view.y, far: false, shift: e.shiftKey };
  };
  const onMove = (e) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    if (!d.far && Math.hypot(dx, dy) < 4) return;
    d.far = true;
    if (d.node) setMoved((m) => ({ ...m, [d.node.id]: { x: d.ox + dx / view.k, y: d.oy + dy / view.k } }));
    else setView((v) => ({ ...v, x: d.ox + dx, y: d.oy + dy }));
  };
  const onUp = (e) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.far) return;
    if (!d.node) { if (selId) select(null); return; }
    if (d.node.kind === "cite") return go("refs", d.node.refKey);
    pick(d.node.id, { shiftKey: d.shift });
  };

  const needle = q.trim().toLowerCase();
  const filtering = !!needle || issuesOnly || !!flagFilter;
  const passes = (node) => {
    if (node.kind === "cite") return !issuesOnly && !flagFilter && (!needle || `${node.refKey} ${node.title} ${node.sub}`.toLowerCase().includes(needle));
    const n = node.n;
    return matches(n, needle) && (!issuesOnly || n.findings.length || n.todos.length) && (!flagFilter || n.flag === flagFilter);
  };
  const focusId = hovered && g.byId.has(hovered) ? hovered : selId && g.byId.has(selId) ? selId : null;
  const focus = focusId ? focusOf(focusId, g) : null;
  const k = view?.k || 1;

  const label = (node) => {
    if (node.kind === "cite") return node.title;
    if (node.kind === "section") return short(node.n.title, node.level === 1 ? 30 : 24);
    if (isFloat(node.n)) return (node.n.label || node.n.title).replace(/^(fig|tab):/, "");
    return short(node.n.title, 34);
  };
  const showLabel = (node, lit) => lit || (node.kind === "section" && (node.level === 1 || k >= 0.75))
    || (node.kind !== "cite" && node.kind !== "paragraph" && k >= 1.15) || (node.kind === "paragraph" && k >= 2.1) || (node.kind === "cite" && k >= 1.9);

  return (
    <div className={cls("graph", linkFrom && "linking")} ref={host}>
      <svg ref={svg} width={size.w} height={size.h} onPointerDown={(e) => onDown(e, null)} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => { drag.current = null; }}>
        {view && (
          <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
            <g className="glinks">
              {g.links.map((l, i) => {
                const a = pos(l.source), b = pos(l.target);
                const lit = focus && (l.source.id === focusId || l.target.id === focusId || (l.kind === "cite" && focus.has(l.source.id) && focus.has(l.target.id)));
                return (
                  <g key={i} className={cls(l.kind, lit && "lit", focus && !lit && "dim")}>
                    <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} />
                    {l.kind === "user" && l.label && <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - 4} textAnchor="middle">{l.label}</text>}
                  </g>
                );
              })}
            </g>
            <g className="gnodes">
              {g.nodes.map((node) => {
                const p = pos(node), n = node.n, lit = focus ? focus.has(node.id) : false;
                const dim = (focus && !lit) || (filtering && !passes(node));
                const w = n ? worst(n) : null, flag = n?.flag;
                const fill = flag ? FLAGS[flag].color : node.kind === "cite" ? "var(--ink-3)" : n && isFloat(n) ? "var(--fig)" : node.kind === "equation" ? "var(--si)"
                  : node.kind === "section" ? `hsl(${node.hue} 46% 44%)` : `hsl(${node.hue} 42% 62%)`;
                return (
                  <g key={node.id} transform={`translate(${p.x},${p.y})`}
                    className={cls("gnode", node.kind, n && !n.main && "si", dim && "dim", lit && "lit", selId === node.id && "sel", (w === "error" || w === "warn") && `sev-${w}`)}
                    onPointerDown={(e) => onDown(e, node)} onPointerEnter={() => setHovered(node.id)} onPointerLeave={() => setHovered(null)}>
                    <title>{node.kind === "cite" ? `${node.title}${node.sub ? " — " + node.sub : ""}` : `${n.title}${flag ? " · " + FLAGS[flag].label : ""}`}</title>
                    {n && isFloat(n)
                      ? <rect x={-node.r} y={-node.r} width={2 * node.r} height={2 * node.r} rx={3} fill={fill} />
                      : node.kind === "cite"
                        ? <rect x={-node.r} y={-node.r} width={2 * node.r} height={2 * node.r} fill={fill} transform="rotate(45)" />
                        : <circle r={node.r} fill={fill} />}
                    {n && n.note && <circle className="notedot" r={2.2} cx={node.r * 0.75} cy={-node.r * 0.75} />}
                    {showLabel(node, lit || selId === node.id) && (() => {
                      // labels keep a readable size on screen when the graph is zoomed out
                      const big = node.kind === "section" && node.level === 1, px = (big ? 14 : 11) / Math.min(1, k);
                      return <text className={cls("glabel", big && "big")} y={node.r + px * 1.05} textAnchor="middle" style={{ fontSize: px, strokeWidth: px * 0.32 }}>{label(node)}</text>;
                    })()}
                  </g>
                );
              })}
            </g>
          </g>
        )}
      </svg>
      <div className="graphtools">
        <button className="chipbtn" onClick={() => setView((v) => v && { ...v, k: Math.min(4, v.k * 1.25), x: size.w / 2 - (size.w / 2 - v.x) * 1.25, y: size.h / 2 - (size.h / 2 - v.y) * 1.25 })} aria-label="Zoom in">+</button>
        <button className="chipbtn" onClick={() => setView((v) => v && { ...v, k: Math.max(0.15, v.k / 1.25), x: size.w / 2 - (size.w / 2 - v.x) / 1.25, y: size.h / 2 - (size.h / 2 - v.y) / 1.25 })} aria-label="Zoom out">−</button>
        <button className="chipbtn" onClick={() => { setMoved({}); setView(null); }}>Fit</button>
      </div>
      <div className="graphlegend">
        <span><i className="lg sec" /> section</span><span><i className="lg para" /> paragraph</span><span><i className="lg fig" /> figure, table</span><span><i className="lg eq" /> equation</span>
        {opts.cites && <span><i className="lg cite" /> reference</span>}
        <span><i className="ll ref" /> refers to</span>{opts.cites && <span><i className="ll cite" /> cites</span>}<span><i className="ll user" /> your link</span>
      </div>
    </div>
  );
}
