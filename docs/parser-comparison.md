# ULog 解析与依赖

浏览器中的 Worker 使用 pyulog 1.4.0 读取 ULog。主题实例、FIFO 样本展开、设备分组、加速度计相对时间戳和连续片段都由同一套 Python 代码处理，随后由 NumPy 和 SciPy 计算频谱。这样，读取文件和估计频谱之间只需要一种时间与单位约定。

## TypeScript 备选方案

`@foxglove/ulog` 提供浏览器用的 `BlobReader`。它可以按消息 ID 迭代，并按消息时间顺序返回数据。接入时仍要实现 FIFO 展开、单位换算、无效样本和设备切换处理。若要检测源顺序中的时间倒退，还要保留文件内记录顺序。将解析器移到 TypeScript 后，Welch 仍需要加载当前的 SciPy 运行时，并将样本传入 WebAssembly。[Foxglove ULog reader](https://github.com/foxglove/ulog)

合成多实例 FIFO 用例可用于比较两条路径。对每个设备和实例，按顺序将相对时间与三轴值编码为小端 float64，再比对每条流的样本数和 SHA-256。pyulog 和 Foxglove 2.3.2 的 BlobReader 在该用例中都匹配原生 Python 参考。Foxglove 同版本的 DataReader 在该用例中读取 int16 时出现 DataView 越界。项目采用 pyulog，并沿用经过测试的完整性判定。

## 第三方软件

静态构建按清单校验下载资源的 SHA-256。更新依赖时应同步更新版本、哈希、版权声明与相应源码地址。[构建资源清单](../scripts/assets.json)

| 组件 | 随构建保留的许可说明 |
| --- | --- |
| Apache ECharts | `src/vendor/` 中含 Apache License 2.0、NOTICE 与 D3 许可。 |
| Pyodide 0.27.7 | `runtime/PYODIDE-LICENSE` 保留 MPL 2.0。构建使用该版本的上游分发包。[对应版本源码](https://github.com/pyodide/pyodide/tree/0.27.7) |
| CPython 3.12.7、Emscripten 3.1.58 | `runtime/` 含两个对应版本的上游许可。 |
| NumPy 2.0.2、SciPy 1.14.1、pyulog 1.4.0 | 保留完整 wheel，内含 BSD 许可及各自附带的第三方声明。 |
| OpenBLAS 0.3.26、LAPACK | `runtime/` 保留 OpenBLAS 和该版本随附 LAPACK 的上游许可。 |

Foxglove 的比较探针使用 MIT 许可库。发布产物仅包含所选的 Python 解析路径。
