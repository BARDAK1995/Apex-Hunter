/**
 * Stands in for the storage that Claude gives an artifact page, so that the race-day page runs in a test.
 * It keeps documents in localStorage, answers late as the real one does and hands out frozen data.
 * A test sets window.refuseWrites, and in localStorage reads_events or reads_plans to "silent", "old" or "refused".
 */
window.claude = {
  async use(name) {
    if (name !== "db") return null;
    const read = () => JSON.parse(localStorage.getItem("stand_in") || "{}");
    const listeners = new Set();
    const freeze = (value) => {
      if (value && typeof value === "object") Object.values(Object.freeze(value)).forEach(freeze);
      return value;
    };
    const tell = () => listeners.forEach((listener) => listener());
    const store = (change) => new Promise((resolve, reject) => setTimeout(() => {
      if (window.refuseWrites) {
        reject({ code: "unavailable", message: "The store does not answer." });
        return;
      }
      const all = read();
      change(all);
      localStorage.setItem("stand_in", JSON.stringify(all));
      tell();
      resolve();
    }, window.writeTime || 20));
    addEventListener("storage", tell); // Another tab wrote.
    return Object.freeze({
      collection: (collection) => ({
        doc: (id) => {
          const path = `${collection}/${id}`;
          if (!/^[A-Za-z0-9_.~:@+-]{1,200}$/.test(id)) throw new TypeError(`Bad document ID ${id}`);
          return {
            set: (data) => {
              if (JSON.stringify(data).length > 256 * 1024) return Promise.reject({ code: "invalid_argument", message: "The document is over 256 KiB." });
              return store((all) => { all[path] = data; });
            },
            delete: () => store((all) => { delete all[path]; }),
          };
        },
        onSnapshot: (next, failed) => {
          const listener = () => {
            const reads = localStorage.getItem(`reads_${collection}`);
            if (reads === "silent") return;
            if (reads === "refused") {
              if (listeners.delete(listener)) failed({ code: "unavailable", message: "The store does not answer." });
              return;
            }
            const docs = Object.entries(read()).filter(([path]) => path.startsWith(`${collection}/`))
              .map(([path, data]) => ({ id: path.slice(collection.length + 1), exists: true, data: () => freeze(data) }));
            next({ docs, size: docs.length, empty: !docs.length, metadata: { fromCache: reads === "old", hasPendingWrites: false } });
          };
          listeners.add(listener);
          setTimeout(listener, 20);
          return () => listeners.delete(listener);
        },
      }),
    });
  },
};
