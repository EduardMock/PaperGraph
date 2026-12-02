import { useApp } from "../App.jsx";
import { cls } from "../lib.js";

export function Badges({ r }) {
  return (
    <span className="badges">
      <i className={cls("badge", r.zotero && "ok")} title={r.zotero ? "In the Zotero library on this server" : "Not in the Zotero library on this server"}>Z</i>
      <i className={cls("badge", r.has_pdf && "ok")} title={r.has_pdf ? "Has a PDF" : "No PDF attached"}>PDF</i>
      <i className={cls("badge", r.indexed && "ok")} title={r.indexed ? "Full text can be searched here" : "Full text is not indexed"}>text</i>
    </span>
  );
}

export default function ReferencesView() {
  const { refs, route, go, q } = useApp();
  if (!refs) return <div className="page"><p className="empty">Loading references…</p></div>;
  const needle = q.trim().toLowerCase();
  const all = Object.values(refs).filter((r) => !needle || [r.key, r.title, r.author, r.year, r.venue].some((x) => String(x ?? "").toLowerCase().includes(needle)));
  const groups = [
    ["Cited, but missing from references.bib", all.filter((r) => !r.in_bib), "err"],
    ["Cited", all.filter((r) => r.in_bib && r.contexts.length)],
    ["In references.bib, never cited", all.filter((r) => r.in_bib && !r.contexts.length)],
  ];
  const cited = Object.values(refs).filter((r) => r.contexts.length);
  return (
    <div className="page">
      <h2 className="eyebrow">References</h2>
      <p className="lede">
        {cited.length} cited · {cited.filter((r) => r.zotero).length} in Zotero · {cited.filter((r) => r.indexed).length} with searchable text ·{" "}
        {Object.values(refs).filter((r) => r.in_bib && !r.contexts.length).length} in the .bib but never cited
      </p>
      {all.length === 0 && <p className="empty">No reference matches the filter.</p>}
      {groups.map(([title, rows, tone]) => rows.length > 0 && (
        <section key={title} className="group">
          <h3 className={cls("grouphead", tone)}>{title} <span>{rows.length}</span></h3>
          <ul className="rows">
            {rows.map((r) => (
              <li key={r.key} className={cls("row", route.id === r.key && "sel")} onClick={() => go("refs", r.key)}>
                <Badges r={r} />
                <div className="rowmain">
                  <div className="rowtitle"><b>{r.authors || "?"}{r.year ? ` ${r.year}` : ""}</b> {r.title}</div>
                  <div className="rowsub mono">{r.key}{r.venue ? <span className="sans"> · {r.venue}</span> : null}</div>
                </div>
                <div className="rowside">
                  {r.contexts.length > 0 && <span className="times">×{r.contexts.length}</span>}
                  {[...new Set(r.contexts.map((c) => (c.main ? c.section : "SI")))].map((s) => <span className="tag" key={s}>{s}</span>)}
                </div>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
