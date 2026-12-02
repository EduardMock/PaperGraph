import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useApp } from "../App.jsx";
import { FLAGS, cls, flagStyle, isFloat, matches, store, worst } from "../lib.js";
import GraphView from "./GraphView.jsx";
import { Icon } from "../icons.jsx";

/** Which units survive the filters; a section survives when it or anything inside it does. */
function useVisible() {
  const { G, ix, q, issuesOnly, flagFilter } = useApp();
  return useMemo(() => {
    const needle = q.trim().toLowerCase();
    const active = !!needle || issuesOnly || !!flagFilter;
    const ok = new Set();
    if (!active) return { active, ok: null };
    const hit = (n) => matches(n, needle) && (!issuesOnly || n.findings.length || n.todos.length) && (!flagFilter || n.flag === flagFilter);
    const visit = (n) => {
      let any = n.kind !== "section" ? hit(n) : false;
      if (n.kind === "section") {
        for (const k of ix.kidsOf(n.id)) any = visit(k) || any;
        any = any || hit(n);
      }
      if (any) ok.add(n.id);
      return any;
    };
    ix.roots.forEach(visit);
    return { active, ok };
  }, [G, ix, q, issuesOnly, flagFilter]);
}

function Dots({ w, todo }) {
  return <>{w && <i className={`dot ${w}`} />}{todo && <i className="dot todo" />}</>;
}

function Chip({ n, num }) {
  const { ix, selId, pick, hovered, setHovered, compact } = useApp();
  const refs = ix.refsTo(n.id).length, float = isFloat(n), w = worst(n);
  const near = selId && ix.neighbours(selId).has(n.id), peer = hovered && hovered !== n.id && ix.neighbours(hovered).has(n.id);
  return (
    <button data-unit={n.id} style={flagStyle(n.flag)}
      className={cls("chip", n.kind, w && `sev-${w}`, n.flag && "flagged", float && !refs && "orphan", selId === n.id && "sel", near && "near", peer && "peer")}
      title={`${n.title}\n${n.file}:${n.line ?? ""}${n.flag ? " · " + FLAGS[n.flag].label : ""}`}
      onClick={(e) => { e.stopPropagation(); pick(n.id, e); }}
      onMouseEnter={() => setHovered(n.id)} onMouseLeave={() => setHovered(null)}>
      <Dots w={w} todo={n.todos.length > 0} />
      {n.kind === "paragraph" && <span className="num">¶{num}</span>}
      {!(compact && n.kind === "paragraph") && <span className="text">{n.title}</span>}
      {n.kind === "paragraph" && <span className="count">{n.words}</span>}
      {float && <span className="count">{refs ? `×${refs}` : "unused"}</span>}
      {n.note && <i className="hasnote" title="Has a note" />}
    </button>
  );
}

function Section({ n, maxWords, visible }) {
  const { ix, selId, pick, collapsed, toggleCollapsed, hovered, setHovered } = useApp();
  const kids = ix.kidsOf(n.id).filter((k) => !visible.ok || visible.ok.has(k.id));
  const all = ix.kidsOf(n.id);
  const folded = collapsed.has(n.id) && !visible.active;
  const paras = all.filter((k) => k.kind === "paragraph").length, floats = all.filter(isFloat).length;
  const over = n.target && n.total_words > n.target;
  const st = ix.subtree.get(n.id) || {};
  const peer = hovered && hovered !== n.id && ix.neighbours(hovered).has(n.id);
  const rows = [];
  let row = null, num = 0;
  const numOf = new Map();
  for (const k of all) if (k.kind === "paragraph") numOf.set(k.id, ++num);
  for (const k of kids) {
    if (k.kind === "section") { row = null; rows.push(<Section key={k.id} n={k} maxWords={0} visible={visible} />); continue; }
    if (!row) { row = []; rows.push(<div className="chips" key={`r${k.id}`}>{row}</div>); }
    row.push(<Chip key={k.id} n={k} num={numOf.get(k.id)} />);
  }
  return (
    <section className={cls("sec", `lvl${n.level || 1}`, folded && "folded")}>
      <header data-unit={n.id} style={flagStyle(n.flag)}
        className={cls("sechead", n.flag && "flagged", selId === n.id && "sel", peer && "peer")}
        onClick={(e) => { e.stopPropagation(); pick(n.id, e); }}
        onMouseEnter={() => setHovered(n.id)} onMouseLeave={() => setHovered(null)}>
        <button className="caret" aria-label={folded ? "Expand" : "Collapse"} aria-expanded={!folded}
          onClick={(e) => { e.stopPropagation(); toggleCollapsed(n.id); }}><Icon name="caret" size={16} /></button>
        <Dots w={st.w} todo={st.todo} />
        <h3>{n.title}</h3>
        {folded && (
          <span className="strip">{all.filter((k) => k.kind !== "section").map((k) => {
            const w = worst(k);
            return <i key={k.id} className={w === "error" || w === "warn" ? w : k.todos.length ? "todo" : k.kind} style={k.flag ? { background: FLAGS[k.flag].color } : undefined} />;
          })}</span>
        )}
        <span className={cls("meta", over && "over")}>
          {n.target ? `${n.total_words} / ${n.target}` : n.total_words} words{paras ? ` · ${paras} ¶` : ""}{floats ? ` · ${floats} fig` : ""}
        </span>
      </header>
      {maxWords > 0 && !folded && <div className={cls("wbar", over && "over")}><i style={{ width: `${Math.max(1, (100 * n.total_words) / maxWords)}%` }} /></div>}
      {!folded && rows.length > 0 && <div className="secbody">{rows}</div>}
    </section>
  );
}

function Column({ title, roots, visible }) {
  const { ix } = useApp();
  const shown = roots.filter((n) => (!visible.ok || visible.ok.has(n.id))
    && !(n.kind === "section" && !n.title.replace("(untitled)", "").trim() && !ix.kidsOf(n.id).length && !n.findings.length));
  const maxWords = Math.max(1, ...roots.filter((n) => n.kind === "section").map((n) => n.total_words));
  if (!roots.length) return <div />;
  const out = [];
  let row = null;
  for (const n of shown) {
    if (n.kind === "section") { row = null; out.push(<Section key={n.id} n={n} maxWords={maxWords} visible={visible} />); continue; }
    if (!row) { row = []; out.push(<div className="chips loose" key={`r${n.id}`}>{row}</div>); }
    row.push(<Chip key={n.id} n={n} num={0} />);
  }
  return <div className="col"><h2 className="eyebrow">{title}</h2>{out.length ? out : <p className="empty">Nothing matches the filter.</p>}</div>;
}

/** Curved links, drawn over the columns for the hovered or selected unit (or all of them). */
function Edges({ host }) {
  const { G, ix, selId, hovered, showAll, collapsed, q, issuesOnly, flagFilter, compact } = useApp();
  const [paths, setPaths] = useState({ w: 0, h: 0, items: [] });
  const [tick, setTick] = useState(0);
  useLayoutEffect(() => {
    const el = host.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setTick((t) => t + 1));
    ro.observe(el);
    return () => ro.disconnect();
  }, [host]);
  useLayoutEffect(() => {
    const el = host.current;
    if (!el) return;
    const box = el.getBoundingClientRect();
    const anchor = (id) => {
      let n = ix.byId.get(id), node = el.querySelector(`[data-unit="${CSS.escape(id)}"]`);
      while (!node && n && n.parent) { n = ix.byId.get(n.parent); node = el.querySelector(`[data-unit="${CSS.escape(n.id)}"]`); }
      return node && node.offsetParent !== null ? node : null;
    };
    const focus = [selId, hovered].filter(Boolean);
    const all = [...G.edges, ...G.links.map((k) => ({ source: k.src, target: k.dst, kind: "user", label: k.label, id: k.id }))];
    const seen = new Set(), items = [];
    for (const e of all) {
      const on = focus.includes(e.source) || focus.includes(e.target);
      if (!on && !showAll && e.kind !== "user") continue;
      const a = anchor(e.source), b = anchor(e.target);
      if (!a || !b || a === b) continue;
      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
      const sideways = Math.abs(rb.left + rb.width / 2 - (ra.left + ra.width / 2)) > Math.max(ra.width, rb.width) / 2 + 20;
      let x1, y1, x2, y2, d;
      if (sideways) {
        const ltr = rb.left > ra.left;
        x1 = (ltr ? ra.right : ra.left) - box.left; y1 = ra.top + ra.height / 2 - box.top;
        x2 = (ltr ? rb.left : rb.right) - box.left; y2 = rb.top + rb.height / 2 - box.top;
        const mx = (x1 + x2) / 2;
        d = `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
      } else {
        const down = rb.top > ra.top;
        x1 = ra.left + Math.min(ra.width / 2, 36) - box.left; y1 = (down ? ra.bottom : ra.top) - box.top;
        x2 = rb.left + Math.min(rb.width / 2, 36) - box.left; y2 = (down ? rb.top : rb.bottom) - box.top;
        const my = (y1 + y2) / 2;
        d = `M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2}`;
      }
      const key = `${d}|${e.kind}`;
      if (seen.has(key)) continue;
      seen.add(key);
      items.push({ key, d, kind: e.kind, on, label: e.label, lx: (x1 + x2) / 2, ly: (y1 + y2) / 2 - 4 });
    }
    items.sort((p, r) => Number(p.on || p.kind === "user") - Number(r.on || r.kind === "user"));
    setPaths({ w: el.scrollWidth, h: el.scrollHeight, items });
  }, [G, ix, selId, hovered, showAll, collapsed, q, issuesOnly, flagFilter, compact, tick, host]);
  return (
    <svg className="edges" width={paths.w} height={paths.h} aria-hidden="true">
      {paths.items.map((p) => (
        <g key={p.key}>
          <path d={p.d} className={cls(p.kind, p.on && "on")} />
          {p.kind === "user" && p.label && <text x={p.lx} y={p.ly} textAnchor="middle">{p.label}</text>}
        </g>
      ))}
    </svg>
  );
}

function Outline() {
  const { ix, select, selId, linkFrom } = useApp();
  const host = useRef(null);
  const visible = useVisible();
  const main = ix.roots.filter((n) => n.main), si = ix.roots.filter((n) => !n.main);
  return (
    <div id="map" ref={host} className={cls("map", selId && ix.byId.get(selId)?.kind !== "section" && "focus", linkFrom && "linking")}
      onClick={() => selId && select(null)}>
      <Edges host={host} />
      <Column title="Paper" roots={main} visible={visible} />
      <Column title="Supporting Information" roots={si} visible={visible} />
    </div>
  );
}

/** The Map has two faces: the paper in reading order, and the same units as a graph. */
export default function MapView() {
  const { ix, mapMode, setMapMode, issuesOnly, setIssuesOnly, showAll, setShowAll, compact, setCompact, foldAll,
    graphOpts, setGraphOpts, flagFilter, setFlagFilter } = useApp();
  const graph = mapMode === "graph";
  const hasSI = ix.roots.some((n) => !n.main);
  const set = (key, setter, value) => { store.set(key, value); setter(value); };
  return (
    <div className={cls("mapwrap", graph && "asgraph")}>
      <div className="maptools">
        <span className="seg" role="group" aria-label="Representation">
          <button aria-pressed={!graph} onClick={() => setMapMode("outline")} title="The paper in reading order"><Icon name="outline" size={15} /> Ordered</button>
          <button aria-pressed={graph} onClick={() => setMapMode("graph")} title="The same units as a graph (g)"><Icon name="graph" size={15} /> Graph</button>
        </span>
        <span className="sep" />
        <button className="chipbtn" aria-pressed={issuesOnly} onClick={() => setIssuesOnly(!issuesOnly)} title="Only items with findings or todos">Issues only</button>
        {flagFilter && <button className="chipbtn" aria-pressed="true" onClick={() => setFlagFilter(null)} title="Clear the flag filter">Flag: {FLAGS[flagFilter].label} ×</button>}
        {graph ? (
          <>
            <button className="chipbtn" aria-pressed={graphOpts.cites} onClick={() => setGraphOpts({ ...graphOpts, cites: !graphOpts.cites })} title="Show the references and which paragraphs share them">References</button>
            {hasSI && <button className="chipbtn" aria-pressed={graphOpts.si} onClick={() => setGraphOpts({ ...graphOpts, si: !graphOpts.si })} title="Include the Supporting Information">SI</button>}
            <span className="hint tip">Scroll to zoom, drag to pan, drag a node to move it.</span>
          </>
        ) : (
          <>
            <button className="chipbtn" aria-pressed={showAll} onClick={() => set("pg-links", setShowAll, !showAll)} title="Draw every link, not only those of the selected item">All links</button>
            <button className="chipbtn" aria-pressed={compact} onClick={() => set("pg-compact", setCompact, !compact)} title="Hide the paragraph text">Compact</button>
            <button className="chipbtn" onClick={foldAll} title="Collapse or expand every section"><Icon name="fold" size={15} /> Fold</button>
          </>
        )}
      </div>
      {graph ? <GraphView opts={graphOpts} /> : <Outline />}
    </div>
  );
}
