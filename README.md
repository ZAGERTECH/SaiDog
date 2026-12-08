# 四足机器狗能量测试管理平台

SaiDog 是用于试验数据监控的桌面程序。通过 [UI.py](UI_main.py) 启动「机器狗监控台」，可独立启停机器狗 UDP 接收、UT3200 串口测温、IRCam 热成像和 CSV 存储。

| 数据来源 | 实时读数 | 曲线 | CSV |
| --- | --- | --- | --- |
| 机器狗 UDP | 左前腿髋关节绕组温度、壳体温度、电流 | 电流 | 已启用的数值信号 |
| UT3200 | 已启用通道的温度 | 各启用通道的温度 | 已启用的数值信号 |
| IRCam | 热成像视频及摄像机叠加的温标 | — | — |

## 安装与启动

验证环境为 **Windows 64 位、Python 3.13.5**。在项目根目录打开 PowerShell，确认第一条命令显示 Python 3.13 后再创建虚拟环境。

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\UI.py
```

如果本机使用 Windows Python 启动器管理多个版本，可用 `py -3.13 -m venv .venv` 指定版本。已有 Python 3.13 的 `.venv` 时，可直接执行安装依赖和启动命令。

[requirements.txt](requirements.txt) 列出五项直接运行依赖。

| 依赖 | 用途 |
| --- | --- |
| `PySide6` | 主窗口、设备按钮、读数卡片和设置弹窗 |
| `matplotlib` | 嵌入 Qt 的电流与温度曲线 |
| `pyserial` | 枚举 COM 端口并与 UT3200 通信 |
| `opencv-python` | 解码 RTSP 视频及运行独立热像预览 |
| `readerwriterlock` | 协调 DataHub 的采集写入与快照读取 |

## 设备接入

### 机器狗 UDP

点击「机器狗开始采集」，程序监听 `0.0.0.0:8080`。在设备或网络调试助手中，把目标地址设为运行监控台的电脑 IPv4 地址，端口填 `8080`。同一台电脑联调时使用 `127.0.0.1:8080`。

报文为 UTF-8 文本，字段用英文逗号分隔。按现有机器狗信号配置，三列依次是绕组温度（°C）、壳体温度（°C）和电流（A）。没有实机时，启动机器狗采集后，可在同一台电脑的另一个 PowerShell 中发送三包测试数据。

```powershell
$udp = [System.Net.Sockets.UdpClient]::new()
try {
    foreach ($sample in @('23.0,22.0,0.60', '23.1,22.1,1.00', '23.2,22.2,0.60')) {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($sample)
        [void]$udp.Send($bytes, $bytes.Length, '127.0.0.1', 8080)
        Start-Sleep -Milliseconds 300
    }
} finally {
    $udp.Dispose()
}
```

收到数据后检查机器狗卡片和电流曲线。终端中的 `[Dog UDP]` 日志记录本机接收时间和解析后的字段，可用来核对报文是否到达。

### UT3200 串口测温

1. 连接仪器和热电偶。确认 Windows 设备管理器中已出现 COM 端口，并关闭占用该端口的串口调试工具。
2. 在 [signals_config.json](signals_config.json) 中按实际接线启用通道。`ch` 是从 1 开始的物理通道号。停用通道时保留原通道号。
3. 点击「UT3200开始采集」。程序使用 `*IDN?` 自动识别 UT3208+，串口参数为 `9600 8N1`。启动时配置 K 型热电偶和快速采样模式，随后按约 0.5 秒的目标周期发送 `FETCH?`。

串口参数和 SCPI 命令由 [HAL_ut3200_serial.py](HAL_ut3200_serial.py) 管理。启用的通道应有有效探头，采集按仪器回复中的通道顺序取值。

### IRCam 热成像

确认监控电脑能访问 PRE203 热像仪，在 [HAL_pre203_rtsp.py](HAL_pre203_rtsp.py) 中按实机设置 `DEVICE_IP`、`USERNAME` 和 `PASSWORD`。当前使用 RTSP 端口 `554` 和主码流路径 `/Streaming/Channels/101`。现场账号和密码请保留在本机配置中。

点击「IRCam开始采集」，收到视频帧后右侧显示热成像画面。温度数字和彩色温标由摄像机叠加在视频中。点击「IRCam结束采集」后，视频区域显示「未开始采集」。

## 操作与数据说明

1. 启动本次试验需要的设备。在底部「设备状态」确认启停结果，并查看数值卡片或视频是否已更新。
2. 点击「曲线显示设置」，按需勾选电流与温度曲线，并选择最近 **1、5、10 或 60 分钟**。点击「确定」应用，点击「取消」保留本次打开前的设置。隐藏期间，曲线对应的历史仍会积累。
3. 需要保存数值时，确认读数已更新后点击「CSV开始存储」。试验结束时，先点「CSV结束存储」并等待状态栏出现「CSV 关闭成功」，再分别结束各设备采集，最后关闭窗口。

界面约每 100 ms 读取一次 DataHub 快照，曲线横轴使用界面读取快照时的相对时间，内存中保留最近约 60 分钟的曲线数据。温度超出信号配置的限值时，读数变红，底部记录报警。机器狗或 UT3200 启动后，看门狗每 5 秒检查一次，将超过 5 秒未更新的读数清空，界面显示 `-`。

### CSV 存储

- 文件自动写入项目下的 `csv_data/`，文件名为 `YYYY-MM-DD-HH-MM-SS.csv`，编码为带 BOM 的 UTF-8。
- 每个启用信号占两列，依次为「信号名称（单位）」和「时间」。时间是该读数的本机采集时间，缺失数值写为 `None`。
- 存储线程约每 0.1 秒独立取一次最新值。更新较慢的信号可能在连续行重复，同一次取值间隔内有多次更新时，只能记录取值时看到的最新一笔。曲线的勾选和显示时长只控制界面显示。

**请勿连续快速按 CSV 按钮。** 开始和结束各点一次。如果在同一秒内开始、结束并再次开始，第二次会按相同文件名写入并覆盖第一次的内容。重新开始前，建议在看到「CSV 关闭成功」后等约 2 秒。

## 信号配置

编辑 [signals_config.json](signals_config.json) 后，结束采集和存储并重启 UI，使卡片、曲线和设备路由一起按新配置生成。

| 字段 | 作用 |
| --- | --- |
| 设备 `id`、`api` | `id` 标识设备。`api` 用于选择硬件路由，机器狗使用 `udp.parse_frame`，UT3200 使用 `ut3200.fetch_all`。 |
| 信号 `id`、`name` | `id` 在全部信号中唯一。`name` 用于卡片、曲线标签和 CSV 表头，新增信号时应使用不同的显示名称。 |
| `enabled` | 写 `false` 停用。机器狗的 `null` 在现有逻辑中仍参与采集。 |
| `ch` | UT3200 的物理通道号。配置中提供通道 1–8，实际显示项由 `enabled` 决定。 |
| `unit`、`fmt` | 显示单位及卡片数值格式。上图选择机器狗的 `A` 信号，下图选择 UT3200 的 `°C` 信号。 |
| `min`、`max` | 温度报警的下限和上限。 |

机器狗报文位置与配置中的 `signals` 顺序一致。即使停用某字段，也要在报文中保留对应位置。CAN 设备是预留配置。

### json可视化工具
https://github.com/ZAGERTECH/SaiDog/issues/10

## 模块与独立调试

数值采集由 HAL 接收并提交给 BLL，UI 和 CSV 分别读取 DataHub 中的最新值。IRCam 视频帧经回调交给 Qt 界面。

| 文件 | 职责 |
| --- | --- |
| [UI.py](UI_main.py) | 主程序入口、读数与曲线、热成像视频、设备操作与状态提示 |
| [BLL_datahub_v.py](BLL_datahub_v.py) | 加载信号配置、维护最新读数、生成快照、检查温度报警、管理超时清空和 CSV |
| [HAL_startup_shutdown.py](HAL_startup_shutdown.py) | 管理设备线程、停止事件与硬件句柄 |
| [HAL_udp_receive.py](HAL_udp_receive.py) | 接收机器狗 UDP 报文并按字段位置映射信号 |
| [HAL_ut3200_serial.py](HAL_ut3200_serial.py) | 枚举串口、配置测温仪并查询温度 |
| [HAL_pre203_rtsp.py](HAL_pre203_rtsp.py) | 打开 RTSP 视频、接收帧并在断流后尝试重连 |
| [HAL_error_queue.py](HAL_error_queue.py) | 将后台采集异常传给 UI |
| [signals_config.json](signals_config.json)、[robotdog.ico](robotdog.ico) | 设备与信号配置、主窗口图标 |

需要单独验证设备时，在项目根目录运行对应脚本。使用调试脚本前，先在 UI 中结束同一设备的采集，释放端口或连接。

| 命令 | 用途及退出方式 |
| --- | --- |
| `.\.venv\Scripts\python.exe .\HAL_udp_receive.py` | 监听 UDP 8080 并打印报文，`Ctrl+C` 退出。 |
| `.\.venv\Scripts\python.exe .\HAL_ut3200_serial.py` | 查询温度仪，按 `Enter` 或 `Ctrl+C` 退出。 |
| `.\.venv\Scripts\python.exe .\HAL_pre203_rtsp.py` | 打开 OpenCV 热成像预览，在预览窗按 `Q` 或 `Esc` 退出。 |
| `.\.venv\Scripts\python.exe .\BLL_datahub_v.py` | 加载配置并打印 DataHub，用于检查初始化。设备采集通过 UI 或对应 HAL 调试脚本启动。`Ctrl+C` 退出。 |

## 常见问题

| 现象 | 检查方法 |
| --- | --- |
| 启动时提示缺少模块 | 用运行 UI 的同一个 `.venv\Scripts\python.exe` 重新执行依赖安装。 |
| 机器狗启动后无读数 | 核对目标 IP、端口 8080 和报文三列的顺序。先试本机回环，再检查发送端和 Windows 防火墙。 |
| 机器狗提示地址已占用 | 关闭另一个监控台实例或独立 UDP 接收脚本。 |
| UT3200 未找到仪器 | 检查串口驱动、仪器电源和 COM 端口是否被占用。 |
| IRCam 无画面 | 检查网络连通性、RTSP 端口、码流路径及登录配置。 |
| 启动时出现 `JSONDecodeError` | 检查错误中给出的行和列，尤其是数组或对象末尾的多余逗号。可运行 `.\.venv\Scripts\python.exe -m json.tool .\signals_config.json` 检查 JSON 语法。 |
