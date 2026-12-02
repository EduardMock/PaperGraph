import { useEffect, useMemo, useRef, useState } from "react";
import { useApp } from "./App.jsx";
import { fileUrl, imageUrl } from "./api.js";
import { cls, isFloat, nodeName } from "./lib.js";
import { Icon } from "./icons.jsx";

export function DataTable({ rows }) {
  return (
    <div className="tablewrap">
      <table className="data"><tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody></table>
    </div>
  );
}

function Sheet({ title, onClose, children, className, actions }) {
  return (
    <div className={cls("sheet", className)} role="dialog" aria-label={title}>
      <header className="sheetbar">
        <h2>{title}</h2>
        <div className="grow" />
        {actions}
        <button className="ghost small" onClick={onClose}><Icon name="close" size={15} /> Close <kbd>Esc</kbd></button>
      </header>
      <div className="sheetbody">{children}</div>
    </div>
  );
}

export function Lightbox({ type, src, rows, title, onClose }) {
  return (
    <div className="scrim" onClick={onClose}>
      {type === "image"
        ? <img className="zoomed" src={src} alt={title || ""} />
        : <div className="zoomtable" onClick={(e) => e.stopPropagation()}><DataTable rows={rows} /></div>}
    </div>
  );
}

export function Gallery({ onClose }) {
  const { G, ix, go } = useApp();
  const floats = G.nodes.filter(isFloat);
  const card = (n) => {
    const refs = ix.refsTo(n.id).length;
    return (
      <button key={n.id} className={cls("card", !refs && "orphan")} onClick={() => { onClose(); go("map", n.id); }}>
        <span className="thumb">{n.images ? <img loading="lazy" alt="" src={imageUrl(n.id, 0, G.sha)} /> : n.kind === "table" ? "Table" : "No image"}</span>
        <span className="cardcap"><b>{n.title}</b><small>{n.file}:{n.line} · {refs ? `referenced ×${refs}` : "never referenced"}</small></span>
      </button>
    );
  };
  const part = (title, list) => list.length > 0 && <section key={title}><h3 className="eyebrow">{title} <span>{list.length}</span></h3><div className="cards">{list.map(card)}</div></section>;
  return (
    <Sheet title={`Figures and tables · ${G.paper}`} onClose={onClose}>
      {part("Paper", floats.filter((n) => n.main))}
      {part("Supporting Information", floats.filter((n) => !n.main))}
    </Sheet>
  );
}

/** A PDF from the Zotero folders, shown by the browser's own viewer. */
export function Reader({ attKey, title, zotero, onClose }) {
  const url = fileUrl(attKey);
  return (
    <Sheet title={title || "PDF"} onClose={onClose} className="reader" actions={<>
      <a className="ghost small" href={url} target="_blank" rel="noopener"><Icon name="external" size={15} /> New tab</a>
      {zotero && <a className="ghost small" href={zotero}><Icon name="external" size={15} /> Zotero</a>}
    </>}>
      <iframe title={title || "PDF"} src={url} />
    </Sheet>
  );
}

/** Jump to anything: a view, a section, a paragraph, a figure, a reference, a note, a library item. */
export function Palette({ views, onClose }) {
  const { G, refs, vault, zotero, go } = useApp();
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const input = useRef(null);
  useEffect(() => { input.current?.focus(); }, []);
  const all = useMemo(() => {
    const items = views.map((v) => ({ kind: "view", label: v.label, sub: v.hint, run: () => go(v.id) }));
    for (const n of G.nodes) items.push({ kind: n.kind, label: nodeName(n), sub: `${n.file}:${n.line ?? ""}${n.label ? " · " + n.label : ""}`, hay: `${n.title} ${n.label || ""} ${n.id}`, run: () => go("map", n.id) });
    for (const r of Object.values(refs || {})) items.push({ kind: "reference", label: `${r.authors || "?"} ${r.year} — ${r.title}`, sub: r.key, hay: `${r.key} ${r.title} ${r.author}`, run: () => go("refs", r.key) });
    for (const f of vault?.files || []) if (!f.owner) items.push({ kind: "note", label: f.title, sub: f.path, hay: `${f.title} ${f.path}`, run: () => go("vault", f.path) });
    for (const it of zotero?.items || []) items.push({ kind: "library", label: `${it.authors || "—"} ${it.year} — ${it.title}`, sub: it.citekey || it.venue, hay: `${it.title} ${it.creators.join(" ")} ${it.citekey}`, run: () => go("library", it.key) });
    return items;
  }, [G, refs, vault, zotero, views, go]);
  const hits = useMemo(() => {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return all.slice(0, 12);
    return all.filter((it) => { const hay = `${it.hay || it.label} ${it.kind}`.toLowerCase(); return words.every((w) => hay.includes(w)); }).slice(0, 40);
  }, [all, text]);
  useEffect(() => setAt(0), [text]);
  const run = (it) => { if (it) { onClose(); it.run(); } };
  const onKey = (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setAt((i) => Math.min(hits.length - 1, i + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setAt((i) => Math.max(0, i - 1)); }
    else if (e.key === "Enter") { e.preventDefault(); run(hits[at]); }
  };
  return (
    <div className="scrim top" onClick={onClose}>
      <div className="palette" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Jump to">
        <label className="search big"><Icon name="search" size={18} />
          <input ref={input} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} placeholder="Jump to a section, paragraph, figure, reference, note…" />
        </label>
        <ul>
          {hits.map((it, i) => (
            <li key={i} className={cls(i === at && "on")} onMouseEnter={() => setAt(i)} onClick={() => run(it)}>
              <span className="pkind">{it.kind}</span><span className="plabel">{it.label}<small>{it.sub}</small></span>
            </li>
          ))}
          {hits.length === 0 && <li className="none">Nothing matches.</li>}
        </ul>
      </div>
    </div>
  );
}
