import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";
import { FLAGS, cls, indexGraph, store } from "./lib.js";
import { Icon, Logo } from "./icons.jsx";
import MapView from "./views/MapView.jsx";
import BalanceView from "./views/BalanceView.jsx";
import ReferencesView from "./views/ReferencesView.jsx";
import VaultView from "./views/VaultView.jsx";
import Inspector from "./Inspector.jsx";
import { Gallery, Lightbox, Palette, Reader } from "./overlays.jsx";

const Ctx = createContext(null);
export const useApp = () => useContext(Ctx);

const VIEWS = [
  { id: "map", label: "Map", key: "m", hint: "Sections, paragraphs, figures and the links between them" },
  { id: "balance", label: "Balance", key: "b", hint: "Where the words are and where each figure is used" },
  { id: "refs", label: "References", key: "r", hint: "Every reference, where it is cited, and its paper" },
  { id: "vault", label: "Vault", key: "v", hint: "The Obsidian vault built from this graph" },
];

function parseHash() {
  const h = decodeURI(location.hash.replace(/^#\/?/, ""));
  if (!h) return { view: store.get("pg-view", "map"), id: null };
  const i = h.indexOf("/");
  const view = i < 0 ? h : h.slice(0, i);
  if (!VIEWS.some((v) => v.id === view)) return { view: "map", id: h };   // old links: #<unit id>
  const rest = i < 0 ? "" : h.slice(i + 1);
  let id = rest || null;
  try { id = rest ? decodeURIComponent(rest) : null; } catch { /* keep raw */ }
  return { view, id };
}
const toHash = (view, id) => `#/${view}${id ? "/" + encodeURIComponent(id) : ""}`;

export default function App() {
  const [G, setG] = useState(null);
  const [error, setError] = useState(null);
  const [loadedAt, setLoadedAt] = useState("");
  const [route, setRoute] = useState(parseHash);
  const [q, setQ] = useState("");
  const [issuesOnly, setIssuesOnly] = useState(false);
  const [flagFilter, setFlagFilter] = useState(null);
  const [showAll, setShowAll] = useState(() => store.get("pg-links", false));
  const [compact, setCompact] = useState(() => store.get("pg-compact", false));
  const [collapsed, setCollapsed] = useState(() => new Set());
  const [mapMode, setMapModeState] = useState(() => new URLSearchParams(location.search).get("mode") || store.get("pg-mapmode", "outline"));
  const [graphOpts, setGraphOptsState] = useState(() => ({ cites: true, si: true, ...store.get("pg-graph", {}) }));
  const [panel, setPanelState] = useState(() => store.get("pg-panel", true));        // the inspector on the right
  const setMapMode = useCallback((m) => { store.set("pg-mapmode", m); setMapModeState(m); }, []);
  const setGraphOpts = useCallback((o) => { store.set("pg-graph", o); setGraphOptsState(o); }, []);
  const setPanel = useCallback((on) => { store.set("pg-panel", on); setPanelState(on); }, []);
  const [hovered, setHovered] = useState(null);
  const [linkFrom, setLinkFrom] = useState(null);
  const [theme, setTheme] = useState(() => new URLSearchParams(location.search).get("theme") || store.get("pg-theme", "auto"));
  const [obsidian, setObsidianState] = useState(() => store.get("pg-obsidian", true));   // this device has the vault
  const setObsidian = useCallback((on) => { store.set("pg-obsidian", on); setObsidianState(on); }, []);
  const [refs, setRefs] = useState(null);
  const [vault, setVault] = useState(null);
  const [version, setVersion] = useState(0);            // bumps whenever stored state may have changed
  const [overlay, setOverlay] = useState(null);          // {type: 'image'|'table'|'gallery'|'reader'|'palette', ...}
  const raw = useRef("");
  const searchRef = useRef(null);

  // ---- data
  const load = useCallback(async () => {
    const text = await api.graphText();
    if (text === raw.current) return;
    raw.current = text;
    const g = JSON.parse(text);
    setG((old) => {
      if (!old) setCollapsed(new Set(store.get(`pg-collapsed-${g.paper}`, [])));
      if (old && old.sha !== g.sha) setRefs(null);
      return g;
    });
    setLoadedAt(new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
    setVersion((v) => v + 1);
  }, []);
  useEffect(() => {
    load().catch((e) => setError(String(e.message || e)));
    const t = setInterval(() => { if (!document.hidden) load().catch(() => {}); }, 60000);
    return () => clearInterval(t);
  }, [load]);

  const ix = useMemo(() => (G ? indexGraph(G) : null), [G]);

  const loadRefs = useCallback(async () => { if (!refs) setRefs((await api.refs()).refs); }, [refs]);
  const loadVault = useCallback(async () => setVault(await api.vault()), []);
  const wantRefs = route.view === "refs" || (route.view === "map" && mapMode === "graph" && graphOpts.cites);
  useEffect(() => { if (G && wantRefs) loadRefs().catch(() => {}); }, [G, wantRefs, loadRefs]);
  useEffect(() => { if (G) loadVault().catch(() => {}); }, [G, version, loadVault]);

  // ---- routing
  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const go = useCallback((view, id = null, opts = {}) => {
    const hash = toHash(view, id);
    store.set("pg-view", view);
    if (opts.replace) history.replaceState(null, "", hash); else if (location.hash !== hash) history.pushState(null, "", hash);
    setRoute({ view, id });
  }, []);

  // ---- selection: the unit the inspector shows
  const selId = useMemo(() => {
    if (!ix) return null;
    if (route.view === "map" || route.view === "balance") return ix.byId.has(route.id) ? route.id : null;
    if (route.view === "vault" && vault) {
      const f = vault.files.find((x) => x.path === route.id);
      return f && f.owner && ix.byId.has(f.owner) ? f.owner : null;
    }
    return null;
  }, [ix, route, vault]);
  const select = useCallback((id) => go(route.view === "balance" ? "balance" : "map", id), [go, route.view]);

  // ---- edits
  const act = useCallback(async (name, payload) => {
    try { const res = await api.post(name, payload); await load(); setVersion((v) => v + 1); return res; }
    catch (e) { alert(`Not saved: ${e.message || e}`); return null; }
  }, [load]);
  const setFlag = useCallback((id, flag) => {
    const n = ix?.byId.get(id);
    if (n) act("flag", { id, flag: n.flag === flag ? null : flag });
  }, [act, ix]);
  const finishLink = useCallback(async (dst) => {
    const src = linkFrom;
    setLinkFrom(null);
    if (!src || src === dst) return;
    const label = prompt("What connects them? (optional, for example: repeats, needs this, contradicts)", "");
    if (label !== null) await act("link", { src, dst, label });
  }, [act, linkFrom]);
  /** Click on a unit anywhere: finish a link when one is being drawn, else select it. */
  const pick = useCallback((id, e) => {
    if (linkFrom) return finishLink(id);
    if (e?.shiftKey && selId && G.editable && selId !== id) { setLinkFrom(null); return (async () => {
      const label = prompt("What connects them? (optional)", "");
      if (label !== null) await act("link", { src: selId, dst: id, label });
    })(); }
    select(id);
  }, [G, act, finishLink, linkFrom, selId, select]);

  const toggleCollapsed = useCallback((id, on) => setCollapsed((old) => {
    const next = new Set(old);
    if (on ?? !next.has(id)) next.add(id); else next.delete(id);
    if (G) store.set(`pg-collapsed-${G.paper}`, [...next]);
    return next;
  }), [G]);
  const foldAll = useCallback(() => setCollapsed((old) => {
    const all = G.nodes.filter((n) => n.kind === "section").map((n) => n.id);
    const next = new Set(all.some((id) => !old.has(id)) ? all : []);
    store.set(`pg-collapsed-${G.paper}`, [...next]);
    return next;
  }), [G]);

  // ---- theme
  useEffect(() => {
    const el = document.documentElement;
    if (theme === "auto") el.removeAttribute("data-theme"); else el.setAttribute("data-theme", theme);
    store.set("pg-theme", theme);
  }, [theme]);
  const dark = theme === "dark" || (theme === "auto" && window.matchMedia("(prefers-color-scheme: dark)").matches);

  // ---- keyboard
  useEffect(() => {
    const step = (dir) => {
      const els = [...document.querySelectorAll("#map [data-unit]")].filter((el) => el.offsetParent !== null);
      if (!els.length) return;
      const i = els.findIndex((el) => el.dataset.unit === selId);
      const next = els[Math.max(0, Math.min(els.length - 1, i < 0 ? 0 : i + dir))];
      go("map", next.dataset.unit);
      next.scrollIntoView({ block: "center", behavior: "smooth" });
    };
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setOverlay({ type: "palette" }); return; }
      if (e.key === "Escape") {
        if (overlay) return setOverlay(null);
        if (linkFrom) return setLinkFrom(null);
        if (document.activeElement === searchRef.current) { setQ(""); searchRef.current.blur(); return; }
        if (["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) return document.activeElement.blur();
        if (route.id && route.view !== "vault") return go(route.view, null);
        return;
      }
      if (overlay || e.ctrlKey || e.metaKey || e.altKey) return;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName) || e.target.isContentEditable) return;
      const k = e.key;
      if (k === "/") { e.preventDefault(); searchRef.current?.focus(); searchRef.current?.select(); return; }
      if (k === "g") { setMapMode(route.view === "map" && mapMode === "graph" ? "outline" : "graph"); if (route.view !== "map") go("map", null); return; }
      if (k === "i") return setPanel(!panel);
      const view = VIEWS.find((v) => v.key === k);
      if (view) return go(view.id, view.id === route.view ? route.id : null);
      if (route.view === "map" && (k === "j" || k === "ArrowDown")) { e.preventDefault(); return step(1); }
      if (route.view === "map" && (k === "k" || k === "ArrowUp")) { e.preventDefault(); return step(-1); }
      if (selId && G?.editable) {
        if (/^[1-7]$/.test(k)) return setFlag(selId, G.flags[+k - 1]);
        if (k === "0") return act("flag", { id: selId, flag: null });
        if (k.toLowerCase() === "l") return setLinkFrom(selId);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [G, act, go, linkFrom, mapMode, overlay, panel, route, selId, setFlag, setMapMode, setPanel]);

  if (error) return <div className="boot"><Logo size={44} /><p>Could not load the graph.</p><code>{error}</code></div>;
  if (!G || !ix) return <div className="boot"><Logo size={44} /><p>Loading…</p></div>;

  const findings = G.nodes.flatMap((n) => n.findings);
  const count = (sev) => findings.filter((f) => f.severity === sev).length;
  const todos = G.nodes.reduce((a, n) => a + n.todos.length, 0);
  const flagged = G.nodes.filter((n) => n.flag).length;

  const app = {
    G, ix, route, go, selId, select, pick, q, setQ, issuesOnly, setIssuesOnly, flagFilter, setFlagFilter,
    showAll, setShowAll, compact, setCompact, collapsed, toggleCollapsed, foldAll, hovered, setHovered, linkFrom, setLinkFrom, act, setFlag,
    mapMode, setMapMode, graphOpts, setGraphOpts,
    refs, vault, version, setOverlay, loadVault, obsidian, setObsidian,
  };
  const View = { map: MapView, balance: BalanceView, refs: ReferencesView, vault: VaultView }[route.view];
  const current = VIEWS.find((v) => v.id === route.view);

  return (
    <Ctx.Provider value={app}>
      <div className={cls("shell", !panel && "nopanel")}>
        <nav className="rail" aria-label="Views">
          <a className="brand" href="#/map" title="PaperGraph"><Logo /></a>
          {VIEWS.map((v) => (
            <button key={v.id} className={cls("railbtn", route.view === v.id && "on")} title={`${v.label} — ${v.hint} (${v.key})`}
              onClick={() => go(v.id, v.id === route.view ? route.id : null)}>
              <Icon name={v.id} size={20} /><span>{v.label}</span>
            </button>
          ))}
          <div className="grow" />
          <button className="railbtn" title="Figures and tables" onClick={() => setOverlay({ type: "gallery" })}><Icon name="images" size={20} /><span>Figures</span></button>
          <button className="railbtn" title={dark ? "Light theme" : "Dark theme"} onClick={() => setTheme(dark ? "light" : "dark")}>
            <Icon name={dark ? "sun" : "moon"} size={20} /><span>Theme</span>
          </button>
        </nav>

        <header className="top">
          <div className="title">
            <h1>{G.paper}</h1>
            <span className="crumb">{current.label}</span>
          </div>
          <label className="search">
            <Icon name="search" size={16} />
            <input ref={searchRef} value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Filter ${current.label.toLowerCase()}`} aria-label="Filter" />
            <kbd>/</kbd>
          </label>
          <button className="ghost" onClick={() => setOverlay({ type: "palette" })} title="Jump to anything">Jump <kbd>Ctrl K</kbd></button>
          <div className="stats">
            <span className="stat" data-tone="err"><b>{count("error")}</b> errors</span>
            <span className="stat" data-tone="warn"><b>{count("warn")}</b> warnings</span>
            <span className="stat" data-tone="todo"><b>{todos}</b> todos</span>
            <span className="stat" data-tone="flag"><b>{flagged}</b> flags</span>
            <span className="stat mono" title="Overleaf commit · data loaded at">{G.sha} · {loadedAt}</span>
          </div>
          <button className="iconbtn" aria-pressed={panel} title={panel ? "Hide the details panel (i)" : "Show the details panel (i)"} onClick={() => setPanel(!panel)}><Icon name="panel" size={18} /></button>
        </header>

        {linkFrom && (
          <div className="banner">
            Linking from <b>{ix.byId.get(linkFrom)?.title}</b>. Click the item to link to.
            <button className="ghost" onClick={() => setLinkFrom(null)}>Cancel <kbd>Esc</kbd></button>
          </div>
        )}

        <main className="stage" data-view={route.view}><View /></main>
        {panel && <aside className="inspector"><Inspector /></aside>}
      </div>

      {overlay?.type === "palette" && <Palette views={VIEWS} onClose={() => setOverlay(null)} />}
      {overlay?.type === "gallery" && <Gallery onClose={() => setOverlay(null)} />}
      {overlay?.type === "reader" && <Reader {...overlay} onClose={() => setOverlay(null)} />}
      {(overlay?.type === "image" || overlay?.type === "table") && <Lightbox {...overlay} onClose={() => setOverlay(null)} />}
    </Ctx.Provider>
  );
}

export { FLAGS };
