/**
 * Stands in for the storage that Claude gives an artifact page, so that the race-day page runs in a test.
 * It keeps documents in localStorage, answers late as the real one does and hands out frozen data.
 * A test sets window.refuseWrites, and in localStorage reads_events, reads_plans or reads_replays to "silent", "old" or "refused".
 */
window.claude = {
  async use(name) {
    if (name !== "db") return null;
    const kept = new Map(); // A document that did not change is the same object in every answer.
    const freeze = (value) => {
      if (value && typeof value === "object") Object.values(Object.freeze(value)).forEach(freeze);
      return value;
    };
    const read = () => Object.keys(localStorage).filter((key) => key.startsWith("stand_in ")).sort().map((key) => {
      const text = localStorage.getItem(key);
      if (kept.get(key)?.text !== text) kept.set(key, { text, data: freeze(JSON.parse(text)) });
      return [key.slice("stand_in ".length), kept.get(key).data];
    });
    const listeners = new Set();
    const tell = () => listeners.forEach((listener) => listener());
    const late = (answer) => new Promise((resolve, reject) => setTimeout(() => {
      try { resolve(answer()); } catch (error) { reject(error); }
    }, window.writeTime || 20));
    const store = (change) => late(() => {
      if (window.refuseWrites) throw { code: "unavailable", message: "The store does not answer." };
      change();
      tell();
    });
    addEventListener("storage", tell); // Another tab wrote.
    const shot = (id, data) => ({ id, exists: data !== undefined, data: () => data });
    const query = (collection, fits) => {
      const found = () => {
        const docs = read().filter(([path, data]) => path.startsWith(`${collection}/`) && fits(data)).map(([path, data]) => shot(path.slice(collection.length + 1), data));
        return { docs, size: docs.length, empty: !docs.length, metadata: { fromCache: localStorage.getItem(`reads_${collection}`) === "old", hasPendingWrites: false } };
      };
      return {
        where: (field, operator, value) => {
          if (operator !== "==") throw new TypeError(`The stand-in has no ${operator}`);
          return query(collection, (data) => fits(data) && data[field] === value);
        },
        get: () => late(found),
        onSnapshot: (next, failed) => {
          const listener = () => {
            const reads = localStorage.getItem(`reads_${collection}`);
            if (reads === "silent") return;
            if (reads === "refused") {
              if (listeners.delete(listener)) failed({ code: "unavailable", message: "The store does not answer." });
              return;
            }
            next(found());
          };
          listeners.add(listener);
          setTimeout(() => { if (listeners.has(listener)) listener(); }, 20);
          return () => listeners.delete(listener);
        },
      };
    };
    return Object.freeze({
      collection: (collection) => ({
        ...query(collection, () => true),
        doc: (id) => {
          const key = `stand_in ${collection}/${id}`;
          if (!/^[A-Za-z0-9_.~:@+-]{1,200}$/.test(id)) throw new TypeError(`Bad document ID ${id}`);
          return {
            get: () => late(() => shot(id, read().find(([path]) => path === `${collection}/${id}`)?.[1])),
            set: (data) => {
              const text = JSON.stringify(data);
              if (text.length > 256 * 1024) return Promise.reject({ code: "invalid_argument", message: "The document is over 256 KiB." });
              return store(() => localStorage.setItem(key, text));
            },
            delete: () => store(() => localStorage.removeItem(key)),
          };
        },
      }),
    });
  },
};
