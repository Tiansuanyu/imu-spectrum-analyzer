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
let spectrumRunning = false;
let nextSpectrum;
function runTask(action, payload) {
  if (action !== "spectrum") return postTask(action, payload);
  return new Promise((resolve, reject) => {
    nextSpectrum?.resolve([]);
    nextSpectrum = {payload, resolve, reject};
    if (!spectrumRunning) drainSpectra();
  });
}
async function drainSpectra() {
  spectrumRunning = true;
  while (nextSpectrum) {
    const task = nextSpectrum;
    nextSpectrum = undefined;
    try { task.resolve(await postTask("spectrum", task.payload)); }
    catch (error) { task.reject(error); }
  }
  spectrumRunning = false;
}
function postTask(action, payload) {
  if (engineFailure) return Promise.reject(engineFailure);
  return new Promise((resolve, reject) => {
    const id = ++requestNumber;
    pending.set(id, {resolve, reject});
    engineWorker.postMessage({id, action, payload});
  });
}
