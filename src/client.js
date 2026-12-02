// File objects are structured-cloned to a dedicated worker, never sent to HTTP.
const engineWorker = new Worker(new URL("src/worker.js", document.baseURI));
let requestNumber = 0;
const pending = new Map();
let engineFailure;
engineWorker.onmessage = ({data}) => {
  const task = pending.get(data.id);
  if (!task) return;
  pending.delete(data.id);
  if (data.error) task.reject(Error(data.error));
  else task.resolve(data.value);
};
engineWorker.onerror = () => {
  engineFailure = Error("计算线程已停止，请刷新页面并重新导入。");
  for (const task of pending.values()) task.reject(engineFailure);
  pending.clear();
};
// Python is synchronous. Keep just the latest waiting spectrum request while
// the current one finishes; imports and explicit releases stay ordered.
const streams = new Map();
function runTask(action, payload) {
  const key = action === "wave" && payload.bounds?.start != null
    ? "wave/" + payload.id + "/" + payload.key : action;
  if (key === "wave" || ["import", "forget"].includes(action)) return postTask(action, payload);
  return new Promise((resolve, reject) => {
    const task = {payload, resolve, reject};
    const stream = streams.get(key);
    if (stream) {
      stream.next?.resolve([]);
      stream.next = task;
    } else {
      const queue = {next: task};
      streams.set(key, queue);
      drain(key, action, queue);
    }
  });
}
async function drain(key, action, queue) {
  while (queue.next) {
    const task = queue.next;
    queue.next = null;
    try { task.resolve(await postTask(action, task.payload)); }
    catch (error) { task.reject(error); }
  }
  streams.delete(key);
}
function postTask(action, payload) {
  if (engineFailure) return Promise.reject(engineFailure);
  return new Promise((resolve, reject) => {
    const id = ++requestNumber;
    pending.set(id, {resolve, reject});
    engineWorker.postMessage({id, action, payload});
  });
}
