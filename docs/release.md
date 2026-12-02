# 测试与发布

构建只需要 Python 3 和 curl。可用 `python3 scripts/build.py` 生成静态目录 `dist/`，或运行等价的 `npm run build`。生产页面使用相对路径，支持站点根目录和项目子目录。

## 本地检查

在虚拟环境安装测试依赖。先按 README 启动静态预览，再运行浏览器验收。

```sh
python -m pip install -r tests/requirements.txt
python -m playwright install chromium
python -m unittest discover -s tests
python tests/browser_acceptance.py http://127.0.0.1:8766/
```

浏览器测试生成多实例、双采样率 FIFO 输入，验证拖拽、图例切换、时域与频域联动、锁宽滚轮及五种导出。使用 `--output 空目录` 可保留测试产物。单元测试覆盖短选区自动 N、含缺口的逐段窗数加权、严格模式与同组参数协调，并核对 SciPy 的频率网格和谱值。浏览器用例直接框选约 2 秒，再切换 FFT、手动值与自动值，检查导出中的实际 N 和 Δf。

可选的本地长窗回归需要设置 `IMU_HOVER_ULOG`（悬停原始文件）和 `IMU_REFERENCE_SPECTRUM`（旧版 spectrum.py），再运行上述单元测试。用例逐频点比较 30–60 秒选区的 FIFO 和 sensor_combined，使用严格模式、N=1024、50% 重叠。

## GitHub Pages

本项目采用 MIT 许可证。第三方许可随各自的资源保留。

在独立仓库的 **Settings → Pages → Build and deployment** 选择 **GitHub Actions**。工作流会对 PR 和 main 运行测试，在项目子路径验收生产构建；main 测试通过后发布 `dist/`，然后在部署返回的 URL 载入模拟示例，检查六轴频谱。实际网址通过上线测试后再加入 README。[GitHub Pages 工作流说明](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)

专项分析的浏览器用例为 `python tests/browser_diagnostics.py http://127.0.0.1:8766/`。它在生产构建中操作显示设置、累计 RMS、STFT、Allan、双通道配对与白噪声检验。CI 同时执行基础和专项浏览器用例。
