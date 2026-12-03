const databaseName = "setta-fechamento-baixas";
const storeName = "manual";
const recordKey = "sources-v1";
const maxEncoded = 64 * 1024 * 1024;

function openStorage() {
    return new Promise((resolve, reject) => {
        const req = indexedDB.open(databaseName, 1);
        req.onupgradeneeded = () => req.result.createObjectStore(storeName);
        req.onsuccess = () => resolve(req.result);
        req.onerror = req.onblocked = () => reject(new Error("Armazenamento indisponível"));
    });
}

async function localSources(command) {
    const db = await openStorage();
    try {
        return await new Promise((resolve, reject) => {
            const action = command.action;
            const tx = db.transaction(storeName, action === "restore" ? "readonly" : "readwrite");
            const store = tx.objectStore(storeName);
            let result = null;
            tx.oncomplete = () => resolve(result);
            tx.onabort = tx.onerror = () => reject(new Error("Armazenamento indisponível"));
            if (action === "clear") {
                store.delete(recordKey);
                return;
            }
            const request = store.get(recordKey);
            request.onsuccess = () => {
                try {
                    const current = request.result || {};
                    if (action === "restore") {
                        result = current;
                    } else {
                        const next = {...current, ...command.files};
                        const size = Object.values(next).reduce((total, file) => total + file.raw.length, 0);
                        if (size > maxEncoded) throw new Error("Limite do navegador");
                        store.put(next, recordKey);
                    }
                } catch (_) {
                    tx.abort();
                }
            };
        });
    } finally {
        db.close();
    }
}

export default function (component) {
    const {data, parentElement, setTriggerValue} = component;
    if (!data?.id || parentElement.settaStorageJob === data.id) return;
    parentElement.settaStorageJob = data.id;
    localSources(data).then(
        files => setTriggerValue("receipt", {id: data.id, ok: true, files}),
        () => setTriggerValue("receipt", {id: data.id, ok: false}),
    );
}
