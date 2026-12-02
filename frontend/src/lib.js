import MarkdownIt from "markdown-it";

// ---------------------------------------------------------------- flags
// The user's marks on a unit. Order matters: keys 1-7 follow it.
export const FLAGS = {
  key: { label: "Key point", color: "#b98300" },
  weak: { label: "Weak", color: "#d2452e" },
  unclear: { label: "Unclear", color: "#c2681b" },
  cite: { label: "Needs citation", color: "#7a52c7" },
  cut: { label: "Cut?", color: "#7d7b76" },
  move: { label: "Move?", color: "#2f6fd0" },
  done: { label: "Done", color: "#2a8f66" },
};
export const flagStyle = (flag) => (flag && FLAGS[flag] ? { "--f": FLAGS[flag].color } : undefined);

// ---------------------------------------------------------------- graph index
const SEV = ["error", "warn", "info"];
export const worst = (n) => SEV.find((s) => n.findings.some((f) => f.severity === s)) || null;
export const isFloat = (n) => n.kind === "figure" || n.kind === "table";
export const nodeName = (n) => (n ? (n.kind === "paragraph" ? `¶ ${n.title}` : n.title) : "");

export function indexGraph(G) {
  const byId = new Map(G.nodes.map((n) => [n.id, n]));
  const out = new Map(), inc = new Map(), kids = new Map(), userOf = new Map();
  const push = (m, k, v) => (m.get(k) || m.set(k, []).get(k)).push(v);
  for (const e of G.edges) { push(out, e.source, e); push(inc, e.target, e); }
  for (const n of G.nodes) if (n.parent) push(kids, n.parent, n);
  for (const k of G.links) { push(userOf, k.src, k); push(userOf, k.dst, k); }
  const kidsOf = (id) => kids.get(id) || [];
  const topOf = (id) => { let n = byId.get(id); while (n && n.parent) n = byId.get(n.parent); return n; };
  const neighbours = (id) => new Set([id,
    ...(out.get(id) || []).map((e) => e.target), ...(inc.get(id) || []).map((e) => e.source),
    ...(userOf.get(id) || []).map((k) => (k.src === id ? k.dst : k.src))]);
  const subtree = new Map();
  const walk = (n) => {
    let w = worst(n), todo = n.todos.length > 0;
    for (const k of kidsOf(n.id)) {
      const r = walk(k);
      if (r.w && (!w || SEV.indexOf(r.w) < SEV.indexOf(w))) w = r.w;
      todo = todo || r.todo;
    }
    subtree.set(n.id, { w, todo });
    return { w, todo };
  };
  const roots = G.nodes.filter((n) => !n.parent);
  roots.forEach(walk);
  const paragraphs = (id) => kidsOf(id).flatMap((k) => (k.kind === "section" ? paragraphs(k.id) : k.kind === "paragraph" ? [k] : []));
  return { byId, out, inc, kidsOf, topOf, neighbours, roots, subtree, userOf, paragraphs,
    refsTo: (id) => inc.get(id) || [], refsFrom: (id) => out.get(id) || [], linksOf: (id) => userOf.get(id) || [] };
}

export const matches = (n, q) => !q || [n.title, n.label, n.id, ...(n.cites || [])].some((s) => String(s ?? "").toLowerCase().includes(q));

// ---------------------------------------------------------------- notes as Markdown
const md = new MarkdownIt({ html: false, linkify: true, breaks: false });
const defaultLink = md.renderer.rules.link_open || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options));
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const href = tokens[idx].attrGet("href") || "";
  if (/^https?:/.test(href)) { tokens[idx].attrSet("target", "_blank"); tokens[idx].attrSet("rel", "noopener"); }
  if (href.startsWith("#/vault/") && env.known && !env.known.has(decodeURIComponent(href.slice(8)))) tokens[idx].attrJoin("class", "missing");
  return defaultLink(tokens, idx, options, env, self);
};
md.validateLink = (url) => !/^(javascript|vbscript|data):/i.test(url.trim());

const WIKILINK = /\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]/g;
const CITE = /(^|[\s(·])cite:([A-Za-z0-9][A-Za-z0-9:_.+-]*)/g;

/** Split a vault note into its properties and rendered body. Wikilinks and cite keys become in-app links. */
export function renderNote(text, known) {
  let props = [], body = text || "";
  const fm = /^---\n([\s\S]*?)\n---\n?/.exec(body);
  if (fm) {
    body = body.slice(fm[0].length);
    props = fm[1].split("\n").map((line) => {
      const i = line.indexOf(":");
      return i < 0 ? null : [line.slice(0, i).trim(), line.slice(i + 1).trim().replace(/^"(.*)"$/, "$1")];
    }).filter((p) => p && p[1] !== "");
  }
  body = body.replace(/<!--[\s\S]*?-->/g, "")
    .replace(WIKILINK, (_, target, alias) => {
      const t = target.trim();
      const label = (alias || t.split("/").pop()).replace(/([\[\]])/g, "\\$1");
      return `[${label}](#/vault/${encodeURIComponent(t + ".md")})`;
    })
    .replace(CITE, (_, pre, key) => `${pre}[${key}](#/refs/${encodeURIComponent(key)})`);
  return { props, html: md.render(body, { known }) };
}

// ---------------------------------------------------------------- small things
export const store = {
  get(k, fallback = null) { try { const v = localStorage.getItem(k); return v === null ? fallback : JSON.parse(v); } catch { return fallback; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};
export const cls = (...xs) => xs.filter(Boolean).join(" ");
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
export const obsidianUri = (vault, path) => `obsidian://open?vault=${encodeURIComponent(vault)}&file=${encodeURIComponent(path.replace(/\.md$/, ""))}`;
