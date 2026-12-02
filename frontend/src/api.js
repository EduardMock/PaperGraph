const enc = encodeURIComponent;

async function json(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}

export const api = {
  graphText: async () => (await fetch("api/graph", { cache: "no-store" })).text(),
  unit: (id) => json(`api/unit?id=${enc(id)}`),
  refs: () => json("api/refs"),
  passages: (key, q) => json(`api/passages?key=${enc(key)}&q=${enc(q)}`),
  vault: () => json("api/vault"),
  note: (path) => json(`api/vault/note?path=${enc(path)}`),
  zotero: () => json("api/zotero"),
  zoteroItem: (key) => json(`api/zotero/item?key=${enc(key)}`),
  /** Run one edit. Resolves with {status, reason}; throws when the server refuses it. */
  async post(route, payload) {
    const r = await fetch(`api/${route}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    if (!r.ok) throw new Error((await r.text()) || r.statusText);
    const res = await r.json();
    if (res.status === "rejected") throw new Error(res.reason || "rejected");
    return res;
  },
};

export const imageUrl = (id, i, sha) => `api/image?id=${enc(id)}&i=${i}&v=${enc(sha)}`;
export const fileUrl = (attachmentKey) => `api/zotero/file?key=${enc(attachmentKey)}`;
