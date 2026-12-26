import { useEffect, useMemo, useState } from "react";
import { useApp } from "../App.jsx";
import { api } from "../api.js";
import { cls, obsidianUri, renderNote, store } from "../lib.js";
import { Icon } from "../icons.jsx";

const FOLDER_LABEL = { "": "Paper", sections: "Sections", paragraphs: "Paragraphs", figures: "Figures and tables", equations: "Equations", reports: "Reports", notes: "My notes" };
const FOLDER_ORDER = ["", "notes", "sections", "figures", "equations", "paragraphs", "reports"];
const WIKI = "wiki/";                                    // the generated notes; the author's own notes are outside
const inside = (path) => path.startsWith(WIKI) ? path.slice(WIKI.length) : path;
// a link in the older layout, [[sections/intro]] or [[0_paper]], still opens its note (as current_path in vault/render.py)
const nowPath = (path) => /^0_[^/]*\.md$/.test(path) ? `${WIKI}index.md` : WIKI + path;
const folderOf = (path) => path && inside(path).includes("/") ? inside(path).split("/")[0] : "";

function Tree({ files, current, open, q, order }) {
  const [closed, setClosed] = useState(() => new Set(store.get("pg-vault-closed", ["paragraphs"])));
  const needle = q.trim().toLowerCase();
  const groups = useMemo(() => {
    const by = new Map();
    for (const f of files) {
      if (needle && !`${f.title} ${f.path}`.toLowerCase().includes(needle)) continue;
      const folder = folderOf(f.path);
      (by.get(folder) || by.set(folder, []).get(folder)).push(f);
    }
    // generated notes follow the paper's order, not the alphabet
    const pos = (f) => (f.owner && order.has(f.owner) ? order.get(f.owner) : 1e9);
    for (const list of by.values()) list.sort((a, b) => pos(a) - pos(b) || a.title.localeCompare(b.title));
    return [...by.entries()].sort((a, b) => {
      const ia = FOLDER_ORDER.indexOf(a[0]), ib = FOLDER_ORDER.indexOf(b[0]);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a[0].localeCompare(b[0]);
    });
  }, [files, needle, order]);
  const toggle = (folder) => setClosed((old) => {
    const next = new Set(old);
    if (next.has(folder)) next.delete(folder); else next.add(folder);
    store.set("pg-vault-closed", [...next]);
    return next;
  });
  return (
    <nav className="tree" aria-label="Vault files">
      {groups.map(([folder, list]) => {
        const shut = closed.has(folder) && !needle && !list.some((f) => f.path === current);
        return (
          <div className="folder" key={folder}>
            <button className="folderhead" onClick={() => toggle(folder)} aria-expanded={!shut}>
              <span className={cls("twist", shut && "shut")}><Icon name="caret" size={14} /></span>
              {FOLDER_LABEL[folder] ?? folder}<span className="n">{list.length}</span>
            </button>
            {!shut && list.map((f) => (
              <button key={f.path} className={cls("file", f.path === current && "on")} onClick={() => open(f.path)} title={f.path}>
                {f.title}
              </button>
            ))}
          </div>
        );
      })}
      {groups.length === 0 && <p className="empty">No note matches.</p>}
    </nav>
  );
}

export default function VaultView() {
  const { G, vault, route, go, version, q, act, loadVault, obsidian, setObsidian } = useApp();
  const remote = !["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);   // the browser is not on the server
  const sshHost = `${G.server_user ? G.server_user + "@" : ""}${location.hostname}`;
  const vaultsRoot = (G.vault_path || "").replace(/\/[^/]+\/?$/, "");
  const mountCmd = `mkdir -p ~/obsidian && sshfs ${sshHost}:${vaultsRoot} ~/obsidian -o reconnect,ServerAliveInterval=15`;
  const [note, setNote] = useState(null);
  const [missing, setMissing] = useState(false);
  const [draft, setDraft] = useState(null);           // {path, content, base} while editing one of the user's notes
  const [saving, setSaving] = useState(false);
  const [tree, setTree] = useState(() => store.get("pg-vault-tree", true));        // the file list on the left
  const files = vault?.files || [];
  const paths = useMemo(() => new Set(files.map((f) => f.path)), [files]);
  const known = useMemo(() => ({ has: (p) => paths.has(p) || paths.has(nowPath(p)) }), [paths]);
  const asked = route.id && !paths.has(route.id) && paths.has(nowPath(route.id)) ? nowPath(route.id) : route.id;
  const path = asked || (paths.has(`${WIKI}index.md`) ? `${WIKI}index.md` : files[0]?.path) || null;
  const meta = files.find((f) => f.path === path);
  const order = useMemo(() => new Map(G.nodes.map((n, i) => [n.id, i])), [G]);
  const isNew = draft && draft.base === null && draft.path === path;

  useEffect(() => {
    if (!path || isNew) return;
    let live = true;
    api.note(path).then((n) => { if (live) { setNote(n); setMissing(false); } }).catch(() => { if (live) { setNote(null); setMissing(true); } });
    return () => { live = false; };
  }, [path, version, isNew]);

  const guard = () => !draft || draft.content === (note?.content ?? "") || confirm("Discard the unsaved changes to this note?");
  const open = (p) => { if (guard()) { setDraft(null); go("vault", p); } };
  const create = () => {
    if (!guard()) return;
    const name = prompt("Name of the new note");
    if (!name || !name.trim()) return;
    const slug = name.trim().replace(/[\\/:*?"<>|#^[\]]/g, " ").replace(/\s+/g, " ").replace(/^\.+/, "").trim();
    if (!slug) return;
    const p = `${vault.own_dir}/${slug}.md`;
    if (paths.has(p)) return go("vault", p);
    setNote(null);
    setDraft({ path: p, content: `# ${name.trim()}\n\n`, base: null });
    go("vault", p);
  };
  const save = async () => {
    setSaving(true);
    const res = await act("vault/save", { path: draft.path, content: draft.content, base_sha: draft.base });
    setSaving(false);
    if (res) { setDraft(null); await loadVault(); }
  };

  if (!vault) return <div className="page"><p className="empty">Loading the vault…</p></div>;
  if (!files.length) return <div className="page"><p className="empty">The vault is empty. Run <code>papergraph sync</code> first.</p></div>;

  const editing = draft && draft.path === path;
  const rendered = note && !editing ? renderNote(note.content.replace(/(\[\[[^\]|]*)\\\|/g, "$1|"), known) : null;   // \| in a table
  const backlinks = files.filter((f) => f.links.includes(path));
  const folder = folderOf(path);

  return (
    <div className={cls("vault", !tree && "notree")}>
      <div className="vaultside">
        <div className="vaulthead">
          <span className="eyebrow">{G.vault || "Vault"}</span>
          {G.editable && <button className="ghost small" onClick={create} title={`New note in ${vault.own_dir}/`}><Icon name="plus" size={14} /> New note</button>}
        </div>
        <Tree files={files} current={path} open={open} q={q} order={order} />
        {G.vault_path && (
          <details className="setup">
            <summary>Opening this vault in Obsidian</summary>
            <p>Obsidian follows a link only into a vault it has opened before, and the folder must be on the same device as Obsidian.</p>
            <p><b>On the server:</b> in Obsidian open the vault list, choose <b>Open folder as vault</b> and pick</p>
            <code>{G.vault_path}</code>
            {remote && (
              <>
                <p><b>On this device:</b> the folder is not here. Mount the server's Obsidian folder, then open <code className="inline">~/obsidian/{G.vault}</code> as a vault:</p>
                <code>{mountCmd}</code>
                <p>To mount it at every login, run <code className="inline">scripts/mount-vaults.sh {sshHost}:{vaultsRoot} --auto</code> from the PaperGraph repository on this device.</p>
              </>
            )}
            <div className="actions">
              <button className="ghost small" onClick={() => navigator.clipboard?.writeText(remote ? mountCmd : G.vault_path)}>Copy</button>
              <a className="ghost small" href="obsidian://choose-vault">Vault list</a>
            </div>
            <label className="check"><input type="checkbox" checked={obsidian} onChange={(e) => setObsidian(e.target.checked)} /> Show Obsidian buttons on this device</label>
          </details>
        )}
      </div>

      <article className="notepane">
        <div className="notebar">
          <button className="iconbtn" aria-pressed={tree} title={tree ? "Hide the file list" : "Show the file list"} onClick={() => { store.set("pg-vault-tree", !tree); setTree(!tree); }}><Icon name="tree" size={18} /></button>
          <span className="mono path">{path}</span>
          <span className={cls("kind", meta?.own || isNew ? "own" : "gen")}>{meta?.own || isNew ? "your note" : "generated from the paper"}</span>
          <div className="grow" />
          {meta?.owner && <button className="ghost small" onClick={() => go("map", meta.owner)}><Icon name="map" size={14} /> Show on map</button>}
          {G.vault && obsidian && !isNew && <a className="ghost small" href={obsidianUri(G.vault, path)}><Icon name="external" size={14} /> Obsidian</a>}
          {G.editable && meta?.own && !editing && note && (
            <button className="primary small" onClick={() => setDraft({ path, content: note.content, base: note.sha })}>Edit</button>
          )}
        </div>

        {editing ? (
          <div className="editor">
            <textarea value={draft.content} autoFocus spellCheck onChange={(e) => setDraft({ ...draft, content: e.target.value })}
              onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") save(); }} />
            <div className="editbar">
              <button className="primary" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save"}</button>
              <button className="ghost" onClick={() => { setDraft(null); if (isNew) go("vault", null); }}>Cancel</button>
              <span className="hint">Markdown. Link other notes with <code>[[wiki/sections/sec-intro]]</code> or <code>[[wiki/paragraphs/u0005]]</code>. <kbd>Ctrl Enter</kbd> saves.</span>
            </div>
          </div>
        ) : missing ? (
          <p className="empty">This note is not in the vault.</p>
        ) : !rendered ? (
          <p className="empty">Loading…</p>
        ) : (
          <>
            {rendered.props.length > 0 && (
              <dl className="props">
                {rendered.props.filter(([k]) => !["generated", "paper"].includes(k)).map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}
              </dl>
            )}
            <div className={cls("prose", folder && `in-${folder}`)} dangerouslySetInnerHTML={{ __html: rendered.html }} />
            {meta?.owner && G.editable && <p className="hint notehint">Write your notes for this item in the panel on the right; they are saved into this file.</p>}
            {backlinks.length > 0 && (
              <section className="backlinks">
                <h3 className="eyebrow">Linked from</h3>
                <ul>{backlinks.map((f) => <li key={f.path}><a href={`#/vault/${encodeURIComponent(f.path)}`}>{f.title}</a> <span className="mono">{f.path}</span></li>)}</ul>
              </section>
            )}
          </>
        )}
      </article>
    </div>
  );
}
