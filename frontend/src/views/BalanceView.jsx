import { useApp } from "../App.jsx";
import { FLAGS, cls, isFloat, worst } from "../lib.js";

export default function BalanceView() {
  const { G, ix, pick, selId } = useApp();
  const tops = ix.roots.filter((n) => n.kind === "section" && n.main && (ix.kidsOf(n.id).length || n.total_words));
  const max = Math.max(1, ...tops.map((n) => n.total_words));
  const total = tops.reduce((a, n) => a + n.total_words, 0);
  const floats = G.nodes.filter(isFloat);
  const colOf = (id) => { const t = ix.topOf(id); return t && t.main ? t.id : "__si"; };
  const used = new Set(G.edges.map((e) => colOf(e.source)));
  const cols = [...tops, { id: "__si", title: "SI" }].filter((c) => used.has(c.id));

  return (
    <div className="page">
      <h2 className="eyebrow">Where the words are</h2>
      <p className="lede">{total.toLocaleString()} words in the main text. Each segment is one paragraph; colours are your flags and open findings.</p>
      <div className="bal">
        {tops.map((t) => {
          const over = t.target && t.total_words > t.target;
          return (
            <div className="balrow" key={t.id}>
              <button className="ballab" onClick={(e) => pick(t.id, e)} title={t.title}>{t.title}</button>
              <div className="baltrack">
                <div className="balbar" style={{ width: `${Math.max(1.5, (100 * t.total_words) / max)}%` }}>
                  {ix.paragraphs(t.id).map((p) => {
                    const w = worst(p);
                    return <i key={p.id} onClick={(e) => pick(p.id, e)} title={`${p.title} · ${p.words} words${p.flag ? " · " + FLAGS[p.flag].label : ""}`}
                      className={cls(w === "error" || w === "warn" ? w : null, selId === p.id && "sel")}
                      style={{ flexGrow: Math.max(1, p.words), background: p.flag ? FLAGS[p.flag].color : undefined }} />;
                  })}
                </div>
              </div>
              <span className={cls("balnum", over && "over")}>{t.total_words.toLocaleString()}{t.target ? ` / ${t.target}` : ""}</span>
              <span className="balpct">{Math.round((100 * t.total_words) / Math.max(1, total))}%</span>
            </div>
          );
        })}
      </div>

      <h2 className="eyebrow">Where each figure and table is used</h2>
      <p className="lede">A number is how many paragraphs of that section refer to the item. Click it to open the first one. Rows in red are never referenced.</p>
      <div className="scroll">
        <table className="matrix">
          <thead><tr><th />{cols.map((c) => <th key={c.id} title={c.title}><span>{c.title}</span></th>)}<th>Σ</th></tr></thead>
          <tbody>
            {floats.map((f) => {
              const by = {};
              for (const e of ix.refsTo(f.id)) (by[colOf(e.source)] = by[colOf(e.source)] || []).push(e.source);
              const n = ix.refsTo(f.id).length;
              return (
                <tr key={f.id} className={cls(!n && "unused", selId === f.id && "sel")}>
                  <th scope="row"><button onClick={(e) => pick(f.id, e)}>{f.title}{f.main ? "" : " · SI"}</button></th>
                  {cols.map((c) => by[c.id]
                    ? <td key={c.id} className="hit" style={{ "--n": Math.min(5, by[c.id].length) }} onClick={(e) => pick(by[c.id][0], e)}>{by[c.id].length}</td>
                    : <td key={c.id} />)}
                  <td className="sum">{n || "–"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
