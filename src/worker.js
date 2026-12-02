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
  for (const name of ["imu_io.py", "spectrum.py", "diagnostics.py", "engine.py"]) {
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
      const proxy = engine.spectrum(JSON.stringify(payload), true);
      try {
        const rows = proxy.toJs({dict_converter: Object.fromEntries, create_pyproxies: false});
        const transfers = rows.flatMap(({result}) => result.freq ?
          [result.freq, ...result.values].map(array => array.buffer) : []);
        // Cache extrema for wide FFT views; retain exact double precision for export.
        for (const {result} of rows) if (result.freq?.length > 16384) {
          result.blocks = result.values.map(axis => {
            const indices = new Uint32Array(2 * Math.ceil(axis.length / 128));
            for (let i=0; i<axis.length; i+=128) {
              let low=i, high=i;
              for(let j=i+1; j<Math.min(axis.length,i+128); j++) {
                if(axis[j]<axis[low]) low=j;
                if(axis[j]>axis[high]) high=j;
              }
              indices[i/64]=low; indices[i/64+1]=high;
            }
            transfers.push(indices.buffer);
            return indices;
          });
        }
        postMessage({id, value: rows}, transfers);
      } finally {
        proxy.destroy();
      }
      return;
    } else if (action === "diagnose") {
      result = engine.diagnose(JSON.stringify(payload));
    } else if (action === "forget") {
      engine.forget(payload.id);
      result = "null";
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
