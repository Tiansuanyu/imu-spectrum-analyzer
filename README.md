# IMU Spectrum Analyzer

IMU Spectrum Analyzer 是一款轻量级、开源的 IMU 时域与频域分析工具，完全在浏览器中运行。导入 PX4 日志或 IMU 文本记录，即可从陀螺仪和加速度计的六轴波形中选取一段运动，查看振动集中在哪些频率，或比较不同滤波方案的输出。

> **[🌐 在线使用 IMU Spectrum Analyzer](https://tiansuanyu.github.io/imu-spectrum-analyzer/)**

## 核心功能

- **时域与频谱**　框选时间段，查看单边 FFT 幅值谱或 Welch 功率谱密度（PSD）。要看振动频率如何随时间变化，可在「专项分析」中选择 STFT 时频图。
- **多组对比**　叠加多份记录的频谱，同步浏览六轴的同一频段，用频带均方根（RMS）比较振动强弱。同步输入与输出还可用于估计滤波器的增益、相位和群延迟。
- **数据完整性**　检查实际采样率、时间戳间隔、缺口和连续样本数。日志含削波标志时可按轴查看，FIFO 原始计数达到端值时标为疑似饱和。
- **结果导出**　六轴频谱图可保存为 PNG 或 SVG，频谱与峰值可导出为 CSV，数据完整性和本次计算所用的样本信息可导出为 JSON。

## 快速开始

1. 打开网页，拖入一个或多个文件。手边没有日志时，点击「载入模拟示例」即可试用。首次加载计算引擎需要一些时间。
2. 在「当前数据集」选择记录。使用 ULog 时，分别选择 Gyro 和 Accel 的 Topic 与实例。在时域图拖过感兴趣的片段，例如约 2 秒的刹车过程，松开鼠标即可按默认的自动分段设置计算 Welch PSD。
3. 在「六轴频谱」选择频段，例如 80–130 Hz。在「目标峰值对比」中查看各轴的峰频和频带 RMS。比较多份记录时，先核对工况、时间对齐、轴方向和单位，并使用相同的目标频率与搜索半宽。

选区较短时，靠得很近的谱峰可能分不开。参与平均的窗数越少，谱估计的波动通常越大。FFT 使用最长连续段，Welch 仅在连续段内开窗。解读峰值前，可在「本次计算使用的样本与连续片段」核对实际窗数和频点间距（Δf）。[频谱读数与适用条件](docs/dsp-audit.md)

## 界面预览

![六轴时域波形，绿色区域为框选的分析时段](docs/waveform.png)

![三组合成记录在 80–130 Hz 频段的六轴 Welch PSD 对比](docs/spectra.png)

## 数据格式

**PX4 ULog（`.ulg`）**　支持 `sensor_combined`、`sensor_gyro_fifo` 和 `sensor_accel_fifo`。日志中有 `vehicle_angular_velocity` 或 `vehicle_acceleration` 时，也可选择对应的机体输出通道。

**CSV / TXT**　无表头时，依次提供时间戳、陀螺仪 XYZ、加速度计 XYZ，可在第八列附加设备计数器。支持逗号、分号、竖线或空白分隔。带表头时可调整列顺序。下例用 `timestamp_s` 表示秒，陀螺仪和加速度计的物理单位可在「文本导入设置」中指定。

```csv
timestamp_s,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z
0.0000,0.01,0.02,-0.01,0.03,0.02,9.80
0.0025,0.02,0.01,-0.01,0.04,0.01,9.81
```

时间单位支持 s、ms、us 和 ns。串口数据若使用主机批量接收时间，可用设备计数器和已知采样率恢复时间轴。按行序号重建则假设中间没有缺样。

## 本地运行

在仓库根目录运行以下命令。首次构建需要 Python 3、curl 和网络连接，以下载并校验运行资源。

```sh
python3 scripts/build.py
python3 -m http.server 8766 --bind 127.0.0.1 --directory dist
```

打开[本地预览](http://127.0.0.1:8766/)。构建完成后，断网时也可通过本地服务使用工具。

## 技术实现与隐私

Apache ECharts 绘制图表。Web Worker 通过 Pyodide 运行 pyulog、NumPy 和 SciPy，负责日志解析与频谱计算。**导入文件仅在浏览器本地内存中处理，不上传服务器。** 刷新或关闭页面会清空当前会话。[ULog 解析与依赖](docs/parser-comparison.md)

## 贡献与许可证

欢迎通过 [Issues](https://github.com/Tiansuanyu/imu-spectrum-analyzer/issues) 报告问题，或提交 Pull Request。反馈时请附上复现步骤，日志样本应可公开分享。[测试与发布说明](docs/release.md)

项目采用 [MIT 许可证](LICENSE)。依赖的许可见[第三方软件声明](THIRD-PARTY.txt)。
