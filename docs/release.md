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

浏览器测试生成多实例、双采样率 FIFO 输入，验证拖拽、图例切换、时域与频域联动、锁宽滚轮及五种导出。使用 `--output 空目录` 可保留测试产物。单元测试覆盖时间单位、采样中断、重采样、FFT 幅值和 PSD 功率。

## GitHub Pages

公开前由代码权利人确认仓库归属、公开范围与项目许可证。第三方许可随各自的资源保留。

在独立仓库的 **Settings → Pages → Build and deployment** 选择 **GitHub Actions**。工作流会对 PR 和 main 运行测试，在项目子路径验收生产构建；main 测试通过后发布 `dist/`，然后在部署返回的 URL 载入模拟示例，检查六轴频谱。实际网址通过上线测试后再加入 README。[GitHub Pages 工作流说明](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
