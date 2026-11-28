// A single queue preserves recording order and exclusive use of the Python VM.
let engineReady;
async function asset(url) {
  const response = await fetch(url);
  if (!response.ok) throw Error("资源加载失败 " + url + " (" + response.status + ")");
  return response;
}

async function initEngine() {
  const indexURL = new URL("../runtime/", self.location.href).href;
  importScripts(indexURL + "pyodide.js");
  const py = await loadPyodide({ indexURL });
  await py.loadPackage(["scipy"]);
  py.unpackArchive(await (await asset(indexURL + "pyulog.whl")).arrayBuffer(), "zip",
    {extractDir: py.FS.cwd()});
  for (const name of ["imu_io.py", "spectrum.py", "engine.py"]) {
    py.FS.writeFile(name, await (await asset(name)).text());
  }
  return py.pyimport("engine");
}

async function handle({id, action, payload}) {
  try {
    engineReady ??= initEngine().catch(error => { engineReady = undefined; throw error; });
    const engine = await engineReady;
    let result;
    if (action === "import") {
      const {file, options} = payload;
      result = engine.ingest(file.name, JSON.stringify(options), new Uint8Array(await file.arrayBuffer()));
    } else if (action === "wave") {
      result = engine.wave(payload.id, payload.key, JSON.stringify(payload.bounds));
    } else if (action === "spectrum") {
      result = engine.spectrum(JSON.stringify(payload));
    } else {
      throw Error("未知的分析请求");
    }
    postMessage({id, value: JSON.parse(result)});
  } catch (error) {
    const lines = String(error.message || error).trim().split("\n");
    postMessage({id, error: lines[lines.length - 1]});
  }
}
let queue = Promise.resolve();
self.onmessage = event => { queue = queue.then(() => handle(event.data)); };
