import { useMemo, useState } from "react";
import { useApp } from "../App.jsx";
import { cls } from "../lib.js";

const LIMIT = 300;
const SORTS = { author: "Author", year: "Year", added: "Added", title: "Title" };

function Collections({ collections, counts, active, pick }) {
  const byParent = useMemo(() => {
    const m = new Map();
    for (const c of collections) (m.get(c.parent ?? `lib:${c.library}`) || m.set(c.parent ?? `lib:${c.library}`, []).get(c.parent ?? `lib:${c.library}`)).push(c);
    return m;
  }, [collections]);
  const libs = [...new Set(collections.map((c) => c.library))];
  const branch = (key, depth) => (byParent.get(key) || []).map((c) => (
    <div key={c.id}>
      <button className={cls("file", active === c.id && "on")} style={{ paddingLeft: 12 + depth * 12 }} onClick={() => pick(c.id)}>
        {c.name}<span className="n">{counts.get(c.id) || ""}</span>
      </button>
      {branch(c.id, depth + 1)}
    </div>
  ));
  return libs.map((lib) => (
    <div className="folder" key={lib}>
      <div className="folderhead static">{lib}</div>
      {branch(`lib:${lib}`, 0)}
    </div>
  ));
}

export default function LibraryView() {
  const { zotero, refs, route, go, q } = useApp();
  const [scope, setScope] = useState("all");
  const [sort, setSort] = useState("author");
  const cited = useMemo(() => {
    const m = new Map();
    for (const r of Object.values(refs || {})) if (r.contexts.length) m.set(r.key, r.contexts.length);
    return m;
  }, [refs]);
  const counts = useMemo(() => {
    const m = new Map();
    for (const it of zotero?.items || []) for (const c of it.collections) m.set(c, (m.get(c) || 0) + 1);
    return m;
  }, [zotero]);
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    let list = (zotero?.items || []).filter((it) =>
      (scope === "all" || (scope === "cited" && cited.has(it.citekey)) || (scope === "pdf" && it.has_pdf)
        || (scope === "text" && it.indexed) || it.collections.includes(scope))
      && (!needle || `${it.title} ${it.creators.join(" ")} ${it.year} ${it.venue} ${it.citekey} ${it.tags.join(" ")}`.toLowerCase().includes(needle)));
    const key = { author: (it) => (it.creators[0] || "~").toLowerCase(), year: (it) => -Number(it.year || 0),
      added: (it) => it.added, title: (it) => it.title.toLowerCase() }[sort];
    list = [...list].sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0));
    if (sort === "added") list.reverse();
    return list;
  }, [zotero, scope, sort, q, cited]);

  if (!zotero) return <div className="page"><p className="empty">Loading the Zotero library…</p></div>;
  if (!zotero.available) return <div className="page"><p className="empty">No Zotero library is configured on this server. Set <code>zotero_dir</code> in <code>config.toml</code>.</p></div>;

  const items = zotero.items;
  const smart = [["all", "All items", items.length], ["cited", "Cited in this paper", items.filter((it) => cited.has(it.citekey)).length],
    ["pdf", "With a PDF", items.filter((it) => it.has_pdf).length], ["text", "Searchable text", items.filter((it) => it.indexed).length]];
  return (
    <div className="vault">
      <div className="vaultside">
        <div className="vaulthead"><span className="eyebrow">Zotero</span></div>
        <nav className="tree" aria-label="Collections">
          <div className="folder">
            {smart.map(([id, label, n]) => (
              <button key={id} className={cls("file", scope === id && "on")} onClick={() => setScope(id)}>{label}<span className="n">{n}</span></button>
            ))}
          </div>
          <Collections collections={zotero.collections} counts={counts} active={scope} pick={setScope} />
        </nav>
      </div>
      <div className="notepane wide">
        <div className="notebar">
          <span>{rows.length.toLocaleString()} item{rows.length === 1 ? "" : "s"}</span>
          <div className="grow" />
          <span className="hint">Sort</span>
          {Object.entries(SORTS).map(([id, label]) => (
            <button key={id} className="chipbtn" aria-pressed={sort === id} onClick={() => setSort(id)}>{label}</button>
          ))}
        </div>
        <ul className="rows">
          {rows.slice(0, LIMIT).map((it) => (
            <li key={it.key} className={cls("row", route.id === it.key && "sel")} onClick={() => go("library", it.key)}>
              <span className="badges">
                <i className={cls("badge", it.has_pdf && "ok")} title={it.has_pdf ? "Has a PDF" : "No PDF"}>PDF</i>
                <i className={cls("badge", it.indexed && "ok")} title={it.indexed ? "Full text can be searched here" : "Not indexed"}>text</i>
              </span>
              <div className="rowmain">
                <div className="rowtitle"><b>{it.authors || "—"}{it.year ? ` ${it.year}` : ""}</b> {it.title || "(untitled)"}</div>
                <div className="rowsub">{it.venue}{it.citekey ? <span className="mono"> · {it.citekey}</span> : null}</div>
              </div>
              <div className="rowside">
                {cited.has(it.citekey) && <span className="tag cited">cited ×{cited.get(it.citekey)}</span>}
                {it.tags.slice(0, 3).map((t) => <span className="tag" key={t}>{t}</span>)}
              </div>
            </li>
          ))}
        </ul>
        {rows.length > LIMIT && <p className="hint pad">Showing the first {LIMIT}. Type in the filter to narrow the list.</p>}
        {rows.length === 0 && <p className="empty pad">Nothing matches.</p>}
      </div>
    </div>
  );
}
