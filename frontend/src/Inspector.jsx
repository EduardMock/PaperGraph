import { useEffect, useState } from "react";
import { useApp } from "./App.jsx";
import { api, fileUrl, imageUrl } from "./api.js";
import { FLAGS, cls, isFloat, nodeName, obsidianUri, plural } from "./lib.js";
import { Icon } from "./icons.jsx";
import { DataTable } from "./overlays.jsx";
import { Badges } from "./views/ReferencesView.jsx";

// ---------------------------------------------------------------- shared pieces
function Block({ title, count, children }) {
  return <section className="block"><h3 className="eyebrow">{title}{count != null && <span> {count}</span>}</h3>{children}</section>;
}

function UnitRow({ id, extra, sub, onRemove }) {
  const { ix, pick, setHovered } = useApp();
  const n = ix.byId.get(id);
  if (!n) return null;
  return (
    <li className="item link" onClick={(e) => pick(id, e)} onMouseEnter={() => setHovered(id)} onMouseLeave={() => setHovered(null)}>
      {n.flag && <i className="dot" style={{ background: FLAGS[n.flag].color }} />}
      <span className="itemmain">{extra}{nodeName(n)}<small>{sub ?? `${n.file}:${n.line}`}</small></span>
      {onRemove && <button className="x" title="Remove this link" onClick={(e) => { e.stopPropagation(); onRemove(); }}><Icon name="close" size={14} /></button>}
    </li>
  );
}

function Passages({ citekey, initial }) {
  const [query, setQuery] = useState(initial || "");
  const [typed, setTyped] = useState("");
  const [res, setRes] = useState(null);
  useEffect(() => {
    let live = true;
    setRes(null);
    api.passages(citekey, query).then((r) => live && setRes(r.passages)).catch(() => live && setRes([]));
    return () => { live = false; };
  }, [citekey, query]);
  return (
    <Block title="Inside this paper">
      <form onSubmit={(e) => { e.preventDefault(); if (typed.trim()) setQuery(typed.trim()); }}>
        <input className="field" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Words to look for, then Enter" />
      </form>
      {query && <p className="hint">Passages sharing the most words with: “{query.slice(0, 120)}{query.length > 120 ? "…" : ""}”</p>}
      {res === null ? <p className="empty">Searching…</p> : res.length === 0 ? <p className="empty">No passage shares these words.</p>
        : res.map((p, i) => (
          <blockquote className="passage" key={i}>
            <small>page {p.page ?? "?"}{p.hits.length ? ` · ${p.hits.join(", ")}` : ""}</small>{p.text}
          </blockquote>
        ))}
    </Block>
  );
}

function Contexts({ contexts, onSupport }) {
  const { go } = useApp();
  if (!contexts.length) return <p className="empty">Never cited in this paper.</p>;
  return (
    <ul className="items">
      {contexts.map((c, i) => (
        <li className="item link" key={i} onClick={() => go("map", c.unit)}>
          <span className="itemmain quote">{c.sentence || "(in a caption or heading)"}
            <small>{c.main ? c.section : `SI · ${c.section}`}
              {onSupport && c.sentence && <> · <a onClick={(e) => { e.stopPropagation(); onSupport(c.sentence); }}>find support in the paper</a></>}
            </small>
          </span>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- overview
function Overview() {
  const { G, ix, flagFilter, setFlagFilter, go } = useApp();
  const sev = ["error", "warn", "info"];
  const findings = G.nodes.flatMap((n) => n.findings.map((f) => ({ ...f, id: n.id, main: n.main, file: n.file })))
    .sort((a, b) => sev.indexOf(a.severity) - sev.indexOf(b.severity) || Number(b.main) - Number(a.main) || (a.line ?? 0) - (b.line ?? 0));
  const todos = G.nodes.flatMap((n) => n.todos.map((t) => ({ ...t, id: n.id, file: n.file })));
  const flagged = G.flags.map((f) => [f, G.nodes.filter((n) => n.flag === f)]).filter(([, list]) => list.length);
  const orphans = G.nodes.filter((n) => isFloat(n) && !ix.refsTo(n.id).length);
  const { pick, setHovered } = useApp();
  const row = (id, key, dot, text, sub) => (
    <li className="item link" key={key} onClick={(e) => pick(id, e)} onMouseEnter={() => setHovered(id)} onMouseLeave={() => setHovered(null)}>
      {dot}<span className="itemmain">{text}<small>{sub}</small></span>
    </li>
  );
  return (
    <div className="panel">
      <h2 className="paneltitle">Overview</h2>
      <p className="hint">Click a row to jump to it. Hover any item to see its links.</p>

      <Block title="Your flags" count={flagged.reduce((a, [, l]) => a + l.length, 0) || null}>
        {flagged.length === 0 ? <p className="empty">None yet. Select an item and press <kbd>1</kbd>–<kbd>7</kbd>.</p> : (
          <>
            <div className="pills">
              {flagged.map(([f, list]) => (
                <button key={f} className={cls("pill", flagFilter === f && "on")} style={{ "--f": FLAGS[f].color }}
                  onClick={() => { setFlagFilter(flagFilter === f ? null : f); go("map", null); }}>{FLAGS[f].label} {list.length}</button>
              ))}
              {flagFilter && <button className="pill plain" onClick={() => setFlagFilter(null)}>show all</button>}
            </div>
            <ul className="items">{flagged.flatMap(([f, list]) => list.map((n) => <UnitRow key={n.id} id={n.id} sub={`${FLAGS[f].label} · ${n.file}:${n.line}`} />))}</ul>
          </>
        )}
      </Block>

      {G.links.length > 0 && (
        <Block title="Your links" count={G.links.length}>
          <ul className="items">{G.links.map((k) => <UnitRow key={k.id} id={k.src} sub={`→ ${nodeName(ix.byId.get(k.dst))}${k.label ? " · " + k.label : ""}`} />)}</ul>
        </Block>
      )}

      <Block title="Findings" count={findings.length}>
        {findings.length === 0 ? <p className="empty">None open.</p>
          : <ul className="items">{findings.map((f, i) => row(f.id, i, <i className={`dot ${f.severity}`} />, f.message, `${f.rule} · ${f.file}:${f.line}`))}</ul>}
      </Block>

      {todos.length > 0 && (
        <Block title="Todos in the source" count={todos.length}>
          <ul className="items">{todos.map((t, i) => row(t.id, i, <i className="dot todo" />, t.text, `${t.state} · ${t.file}:${t.line}`))}</ul>
        </Block>
      )}

      {orphans.length > 0 && (
        <Block title="Never referenced" count={orphans.length}>
          <ul className="items">{orphans.map((n) => <UnitRow key={n.id} id={n.id} />)}</ul>
        </Block>
      )}

      <Block title="Keys">
        <p className="keys">
          <kbd>/</kbd> filter · <kbd>Ctrl K</kbd> jump · <kbd>j</kbd> <kbd>k</kbd> next, previous<br />
          <kbd>1</kbd>–<kbd>7</kbd> flag · <kbd>0</kbd> clear · <kbd>L</kbd> link, or shift-click<br />
          <kbd>m</kbd> <kbd>b</kbd> <kbd>r</kbd> <kbd>v</kbd> <kbd>z</kbd> views · <kbd>Esc</kbd> back
        </p>
      </Block>
    </div>
  );
}

// ---------------------------------------------------------------- one unit
function NoteEditor({ n }) {
  const { G, act } = useApp();
  const [text, setText] = useState(n.note);
  const [dirty, setDirty] = useState(false);
  const [state, setState] = useState("");
  useEffect(() => { if (!dirty) setText(n.note); }, [n.note, dirty]);
  if (!n.path) return null;
  if (!G.editable) return <Block title="Your note">{n.note ? <p className="noteread">{n.note}</p> : <p className="empty">None.</p>}</Block>;
  const save = async () => {
    setState("Saving…");
    const res = await act("note", { id: n.id, body: text, base_hash: n.note_hash });
    if (!res) return setState("");
    setDirty(false);
    setState(res.reason === "stale-base" ? "Saved. The note had changed elsewhere, so both versions were kept." : "Saved to the vault.");
  };
  return (
    <Block title="Your note">
      <textarea className="note" rows={6} value={text} placeholder="Why is this here? What must change? Notes stay attached when the paper is edited."
        onChange={(e) => { setText(e.target.value); setDirty(true); setState(""); }}
        onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && dirty) save(); }} />
      <div className="actions">
        <button className="primary small" disabled={!dirty} onClick={save}>Save note</button>
        <span className="hint">{state || (dirty ? "Ctrl Enter saves" : "")}</span>
      </div>
    </Block>
  );
}

function UnitPanel({ id }) {
  const { G, ix, go, route, act, setFlag, setLinkFrom, setOverlay } = useApp();
  const n = ix.byId.get(id);
  const [extra, setExtra] = useState(null);
  useEffect(() => {
    let live = true;
    setExtra(null);
    if (["figure", "table", "paragraph", "abstract"].includes(n.kind)) api.unit(id).then((u) => live && setExtra(u)).catch(() => {});
    return () => { live = false; };
  }, [id, G.sha, n.kind]);
  const loc = `${n.file}:${n.line ?? "?"}${n.line_end && n.line_end !== n.line ? "–" + n.line_end : ""}`;
  const words = n.kind === "section" ? `${n.total_words} words${n.words !== n.total_words ? ` (own ${n.words})` : ""}${n.target ? `, target ${n.target}` : ""}` : `${n.words} words`;
  const mine = ix.linksOf(id);
  return (
    <div className="panel">
      <button className="back" onClick={() => go(route.view === "vault" ? "map" : route.view, null)}><Icon name="back" size={15} /> Overview</button>
      <p className="kicker">{n.kind}{n.main ? "" : " · supporting information"}</p>
      <h2 className={cls("paneltitle", n.kind === "paragraph" && "serif")}>{n.kind === "paragraph" ? n.title : n.title}</h2>
      <p className="metaline mono">{loc} · {words}{n.label ? ` · ${n.label}` : ""} · {n.id}</p>

      {G.editable && (
        <div className="flagbar">
          {G.flags.map((f, i) => (
            <button key={f} className="flag" style={{ "--f": FLAGS[f].color }} aria-pressed={n.flag === f} title={`Key ${i + 1}`} onClick={() => setFlag(id, f)}>{FLAGS[f].label}</button>
          ))}
          <button className="flag linkbtn" title="Key L, or shift-click another item" onClick={() => setLinkFrom(id)}><Icon name="link" size={14} /> Link to…</button>
        </div>
      )}

      {mine.length > 0 && (
        <Block title="Your links" count={mine.length}>
          <ul className="items">
            {mine.map((k) => {
              const other = k.src === id ? k.dst : k.src;
              return <UnitRow key={k.id} id={other} extra={<b className="arrow">{k.src === id ? "→ " : "← "}</b>} sub={k.label || "no label"}
                onRemove={G.editable ? () => act("unlink", { id: k.id }) : null} />;
            })}
          </ul>
        </Block>
      )}

      {extra && extra.images > 0 && Array.from({ length: extra.images }, (_, i) => (
        <img key={i} className="shot" alt={n.title} loading="lazy" src={imageUrl(id, i, G.sha)}
          onClick={(e) => setOverlay({ type: "image", src: e.currentTarget.src, title: n.title })} />
      ))}
      {extra && extra.rows.length > 0 && (
        <>
          <DataTable rows={extra.rows} />
          <button className="ghost small" onClick={() => setOverlay({ type: "table", rows: extra.rows, title: n.title })}>Open table large</button>
        </>
      )}
      {extra && isFloat(n) && !extra.images && !extra.rows.length && <p className="empty">No image or table body found for this float.</p>}
      {extra?.caption && <Block title="Caption"><p className="serif body">{extra.caption}</p></Block>}
      {extra?.text && <Block title="Text"><p className="serif body">{extra.text}</p></Block>}
      {extra?.src && <Block title="Made by"><p className="mono small">{extra.src}</p></Block>}

      {n.findings.length > 0 && (
        <Block title="Findings" count={n.findings.length}>
          <ul className="items">{n.findings.map((f, i) => <li className="item" key={i}><i className={`dot ${f.severity}`} /><span className="itemmain">{f.message}<small>{f.rule} · line {f.line}</small></span></li>)}</ul>
        </Block>
      )}
      {n.todos.length > 0 && (
        <Block title="Todos" count={n.todos.length}>
          <ul className="items">{n.todos.map((t, i) => <li className="item" key={i}><i className="dot todo" /><span className="itemmain">{t.text}<small>{t.state} · line {t.line}</small></span></li>)}</ul>
        </Block>
      )}
      {ix.refsFrom(id).length > 0 && (
        <Block title="Refers to" count={ix.refsFrom(id).length}>
          <ul className="items">{ix.refsFrom(id).map((e, i) => <UnitRow key={i} id={e.target} sub={e.kind === "si" ? "mentioned as SI item" : undefined} />)}</ul>
        </Block>
      )}
      {ix.refsTo(id).length > 0 && (
        <Block title="Referenced by" count={ix.refsTo(id).length}>
          <ul className="items">{ix.refsTo(id).map((e, i) => <UnitRow key={i} id={e.source} />)}</ul>
        </Block>
      )}
      {n.kind === "section" && ix.kidsOf(id).some((k) => k.kind === "section") && (
        <Block title="Subsections">
          <ul className="items">{ix.kidsOf(id).filter((k) => k.kind === "section").map((k) => <UnitRow key={k.id} id={k.id} sub={`${k.total_words} words`} />)}</ul>
        </Block>
      )}
      {n.cites.length > 0 && (
        <Block title="Cites" count={n.cites.length}>
          <div className="pills">{n.cites.map((c) => <button key={c} className="pill plain mono" onClick={() => go("refs", c)}>{c}</button>)}</div>
        </Block>
      )}

      <NoteEditor n={n} />
      {n.path && (
        <div className="actions">
          <button className="ghost small" onClick={() => go("vault", n.path)}><Icon name="vault" size={14} /> Open its note</button>
          {G.vault && <a className="ghost small" href={obsidianUri(G.vault, n.path)}><Icon name="external" size={14} /> Obsidian</a>}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- one reference (from the paper's .bib)
function pdfKey(uri) { return uri ? uri.split("/").pop() : null; }

function RefPanel({ refKey }) {
  const { refs, go, setOverlay } = useApp();
  const [support, setSupport] = useState(null);
  if (!refs) return <div className="panel"><p className="empty">Loading…</p></div>;
  const r = refs[refKey];
  if (!r) return <div className="panel"><button className="back" onClick={() => go("refs", null)}><Icon name="back" size={15} /> Overview</button><p className="empty">No reference with the key <span className="mono">{refKey}</span>.</p></div>;
  const link = r.doi ? `https://doi.org/${r.doi}` : r.url;
  const first = r.contexts.find((c) => c.sentence)?.sentence || "";
  return (
    <div className="panel">
      <button className="back" onClick={() => go("refs", null)}><Icon name="back" size={15} /> Overview</button>
      <p className="kicker">reference{r.type ? ` · ${r.type}` : ""}</p>
      <h2 className="paneltitle serif">{r.title || r.key}</h2>
      <p className="metaline">{r.author || r.authors}{r.venue ? ` · ${r.venue}` : ""}{r.year ? ` · ${r.year}` : ""}</p>
      <p className="metaline mono">{r.key} <Badges r={r} /></p>
      <div className="actions wrap">
        {r.has_pdf && pdfKey(r.pdf_uri) && <button className="primary small" onClick={() => setOverlay({ type: "reader", attKey: pdfKey(r.pdf_uri), title: r.title, zotero: r.pdf_uri })}><Icon name="pdf" size={14} /> Read here</button>}
        {r.zotero_key && <button className="ghost small" onClick={() => go("library", r.zotero_key)}><Icon name="library" size={14} /> In library</button>}
        {r.uri && <a className="ghost small" href={r.uri}><Icon name="external" size={14} /> Zotero</a>}
        {link && <a className="ghost small" href={link} target="_blank" rel="noopener"><Icon name="external" size={14} /> DOI</a>}
      </div>
      {!r.in_bib && <p className="warnline"><i className="dot error" /> Cited, but there is no entry for this key in references.bib.</p>}
      {!r.zotero && <p className="hint">Not in the Zotero library on this server, so there is no abstract, PDF or highlight for it here.</p>}

      <Block title="Cited in" count={r.contexts.length}><Contexts contexts={r.contexts} onSupport={r.indexed ? setSupport : null} /></Block>
      {r.indexed ? <Passages key={support || first} citekey={r.key} initial={support || first} />
        : <Block title="Inside this paper"><p className="empty">Its text is not in the ZotPilot index, so passages cannot be searched.</p></Block>}
      {r.abstract && <Block title="Abstract"><p className="serif body">{r.abstract}</p></Block>}
    </div>
  );
}

// ---------------------------------------------------------------- one Zotero item
const FIELD_LABEL = { publicationTitle: "Journal", date: "Date", DOI: "DOI", url: "URL", volume: "Volume", issue: "Issue", pages: "Pages",
  publisher: "Publisher", bookTitle: "Book", repository: "Repository", archiveID: "Archive ID", ISSN: "ISSN", ISBN: "ISBN", language: "Language" };

function ZoteroPanel({ itemKey }) {
  const { refs, go, setOverlay } = useApp();
  const [it, setIt] = useState(null);
  const [failed, setFailed] = useState(false);
  const [support, setSupport] = useState(null);
  useEffect(() => {
    let live = true;
    setIt(null); setFailed(false);
    api.zoteroItem(itemKey).then((d) => live && setIt(d)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [itemKey]);
  const back = <button className="back" onClick={() => go("library", null)}><Icon name="back" size={15} /> Library</button>;
  if (failed) return <div className="panel">{back}<p className="empty">This item is not in the library on this server.</p></div>;
  if (!it) return <div className="panel">{back}<p className="empty">Loading…</p></div>;
  const ref = refs && it.citekey ? refs[it.citekey] : null;
  const pdfs = it.attachments.filter((a) => a.type === "application/pdf");
  const first = ref?.contexts.find((c) => c.sentence)?.sentence || "";
  return (
    <div className="panel">
      {back}
      <p className="kicker">{it.type}</p>
      <h2 className="paneltitle serif">{it.title || "(untitled)"}</h2>
      <p className="metaline">{it.creators.join(", ")}</p>
      {it.citekey && <p className="metaline mono">{it.citekey}</p>}
      <div className="actions wrap">
        {pdfs.filter((a) => a.available).map((a) => (
          <button key={a.key} className="primary small" onClick={() => setOverlay({ type: "reader", attKey: a.key, title: it.title, zotero: a.uri })}><Icon name="pdf" size={14} /> Read here</button>
        ))}
        {pdfs.filter((a) => a.available).map((a) => <a key={a.key} className="ghost small" href={fileUrl(a.key)} target="_blank" rel="noopener"><Icon name="external" size={14} /> PDF in new tab</a>)}
        <a className="ghost small" href={it.uri}><Icon name="external" size={14} /> Zotero</a>
        {it.fields.DOI && <a className="ghost small" href={`https://doi.org/${it.fields.DOI}`} target="_blank" rel="noopener"><Icon name="external" size={14} /> DOI</a>}
        {ref && <button className="ghost small" onClick={() => go("refs", it.citekey)}><Icon name="refs" size={14} /> As reference</button>}
      </div>
      {pdfs.length > 0 && !pdfs.some((a) => a.available) && <p className="hint">The PDF is attached in Zotero, but its file is not on this server.</p>}

      {ref && <Block title="Cited in this paper" count={ref.contexts.length}><Contexts contexts={ref.contexts} onSupport={it.indexed ? setSupport : null} /></Block>}
      {it.annotations.length > 0 && (
        <Block title="Your highlights" count={it.annotations.length}>
          {it.annotations.map((a, i) => (
            <blockquote className="highlight" key={i} style={{ "--f": a.color || "var(--line-strong)" }}>
              {a.text}{a.comment && <em>{a.comment}</em>}<small>page {a.page || "?"}</small>
            </blockquote>
          ))}
        </Block>
      )}
      {it.notes.length > 0 && <Block title="Notes in Zotero" count={it.notes.length}>{it.notes.map((t, i) => <p className="noteread" key={i}>{t}</p>)}</Block>}
      {it.indexed && <Passages key={support || first} citekey={it.citekey} initial={support || first} />}
      {it.abstract && <Block title="Abstract"><p className="serif body">{it.abstract}</p></Block>}
      {it.tags.length > 0 && <Block title="Tags"><div className="pills">{it.tags.map((t) => <span className="pill plain" key={t}>{t}</span>)}</div></Block>}
      <Block title="Details">
        <dl className="fields">
          {Object.entries(it.fields).filter(([k]) => FIELD_LABEL[k]).map(([k, v]) => <div key={k}><dt>{FIELD_LABEL[k]}</dt><dd>{v}</dd></div>)}
        </dl>
      </Block>
    </div>
  );
}

function LibraryHint() {
  const { zotero, refs } = useApp();
  const cited = Object.values(refs || {}).filter((r) => r.contexts.length);
  return (
    <div className="panel">
      <h2 className="paneltitle">Your library</h2>
      <p className="hint">Read from Zotero on this server; nothing here changes it.</p>
      {zotero?.available && (
        <dl className="fields">
          <div><dt>Items</dt><dd>{zotero.items.length.toLocaleString()}</dd></div>
          <div><dt>With a PDF</dt><dd>{zotero.items.filter((i) => i.has_pdf).length.toLocaleString()}</dd></div>
          <div><dt>Searchable text</dt><dd>{zotero.items.filter((i) => i.indexed).length.toLocaleString()}</dd></div>
          {refs && <div><dt>Cited here</dt><dd>{cited.filter((r) => r.zotero).length} of {plural(cited.length, "reference")}</dd></div>}
        </dl>
      )}
      <p className="hint">Select an item to read its abstract, your highlights and notes, and to open its PDF in the app.</p>
    </div>
  );
}

export default function Inspector() {
  const { route, selId } = useApp();
  if (route.view === "refs" && route.id) return <RefPanel key={route.id} refKey={route.id} />;
  if (route.view === "library") return route.id ? <ZoteroPanel key={route.id} itemKey={route.id} /> : <LibraryHint />;
  if (selId) return <UnitPanel key={selId} id={selId} />;
  return <Overview />;
}
