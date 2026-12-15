"""机器狗监控台。主窗口负责布局、实时读数和采集操作的结果显示。"""
# 标准库用于时间、路径、线程、异常摘要和曲线缓存。
# PySide6 提供控件、布局和事件机制，Matplotlib 通过 Qt 画布嵌入窗口。
# 项目模块中，HAL 提供采集异常，BLL 管理设备快照、采集启停、CSV 存储和温度报警。
from math import isfinite  # 判断读数是否是有效数字，0 也属于有效读数。
import sys                     # 用来判断当前是源码运行，还是打包后的 EXE 运行。
from subprocess import Popen    # 启动外部编辑器，并取得它的进程对象。
from datetime import datetime
from pathlib import Path
from time import monotonic
from threading import Thread
from traceback import format_exception_only
from collections import deque
from PySide6.QtGui import QImage, QPixmap,QIcon
from matplotlib import style as mpl_style
from HAL_error_queue import take_device_errors
# Qt 画布承载 Figure，并嵌入「传感器详情」面板。
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
    QPlainTextEdit,
    QDialog,  # 对话框，作为「曲线显示设置」的小窗口。
    QDialogButtonBox,  # 按钮区，负责放置「确定」「取消」并发出对应信号。
    QCheckBox,  # 复选框。每条曲线对应一项，可以独立勾选。
    QButtonGroup,  # 管理一组按钮
)

from BLL_datahub_v import (
    BLL_CSV_Start,
    BLL_CSV_Stop,
    BLL_GetDevicesSnapshot,
    BLL_JSON_InitDevices,
    BLL_StartDog,
    BLL_StartUT3200,
    BLL_StopDog,
    BLL_StopUT3200,
    BLL_ShutDowmAll,
    BLL_CheckTemperatureSnapshot,
    BLL_StarIRCam,
    BLL_StopIRCam,
)

# ── 程序运行目录及配置文件路径 ──────────────────────────
# 判断当前程序是否已经通过 PyInstaller 打包成 EXE。
if getattr(sys, "frozen", False):
    # 打包运行时，获取主程序 EXE 所在的文件夹。
    APP_DIR = Path(sys.executable).resolve().parent

else:
    # 源码运行时，获取 UI_main.py 所在的文件夹。
    APP_DIR = Path(__file__).resolve().parent

# 配置文件路径，供 BLL 初始化、配置编辑器和窗口重置共同使用。
CONFIG_PATH = APP_DIR / "signals_config.json"

# 配置编辑器的可执行文件路径。
EDITOR_PATH = APP_DIR / "SignalConfigEditor.exe"

# ── UI 主窗口 ─────────────────────────────────────────
class UI_MainWindow(QMainWindow):
    # 后台启停结果交给 UI 主线程。
    # 参数依次为按钮、设备名、勾选状态、下一次操作的文字和异常。
    button_result_signal = Signal(object, str, bool, str, object)
    # 重置任务执行完成后，将设备快照、失败步骤、异常信息交给主线程。
    reset_result_signal = Signal(object,str,object)
    # 热像仪通过此信号将 OpenCV 图像帧交给界面。
    ircam_frame_ready = Signal(object)

    # ── 区域布局 ──────────────────────────────────

    def __init__(self, snapshot):
        """按顶部按钮栏、中部卡片区、底部详情区的顺序组装窗口。"""
        super().__init__()
        self.setWindowTitle("机器狗监控台")
        icon_path = Path(__file__).with_name("robotdog.ico")  # 从 UI_main.py 同目录找图片
        self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(900, 600)

        # 按信号名称保存读数标签，配置应保证名称全局唯一。
        self.values_labels = {}

        self._build_window_content(snapshot)

        self.button_thread = None
        self.config_editor_process = None  # 主窗口刚打开时，尚未启动编辑器。
        # 启停结果和热像帧都通过 Qt 排队连接交给主线程。
        self.button_result_signal.connect(
            self.update_button_after_operation,
            Qt.ConnectionType.QueuedConnection,
        )
        # 后台重置任务完成后，将执行结果交给 UI 主线程处理。
        self.reset_result_signal.connect(
            self._on_reset_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self.ircam_frame_ready.connect(
            self.show_ircam_frame,
            Qt.ConnectionType.QueuedConnection,
        )

        # 主线程每 100 毫秒读取一次快照。
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_readings)
        self.refresh_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.refresh_timer.start(100)

    def _build_window_content(self, snapshot):
        """根据设备快照创建窗口内容，供首次启动和窗口重置使用。"""
        self.temperature_alarm_states = {}
        central = QWidget()
        main_layout = QVBoxLayout(central)
        # 添加按钮行
        main_layout.addLayout(self._build_button_row())
        # 添加实时监控卡片的滚动区
        main_layout.addWidget(self._build_card_scroll(snapshot))
        # 添加传感器详情和热成像视频
        # 伸缩因子 1 表示该区域优先使用窗口剩余的垂直空间。
        main_layout.addLayout(self._build_detail_panels(snapshot), 1)
        # 添加状态栏
        main_layout.addWidget(self.status())
        self.setCentralWidget(central)

    def _build_button_row(self):
        """创建顶部按钮栏，并为各按钮绑定对应的 BLL 启停函数。"""
        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        button_row.addStretch()

        self.udp_button = QPushButton()
        self.bind_button_click(self.udp_button, "机器狗", BLL_StartDog, BLL_StopDog)

        self.ut3200_button = QPushButton()
        self.bind_button_click(self.ut3200_button, "UT3200", BLL_StartUT3200, BLL_StopUT3200)

        self.csv_button = QPushButton()
        self.json_button = QPushButton("配置文件")
        self.json_button.clicked.connect(self.open_config_editor)

        self.reset_button = QPushButton("重新启动窗口")
        self.reset_button.clicked.connect(self.reset_window)

        self.bind_button_click(
            self.csv_button,
            "CSV",
            BLL_CSV_Start,
            BLL_CSV_Stop,
            text_start="开始存储",
            text_stop="结束存储",
        )

        # IRCam 按钮绑定 BLL 启停接口，启动时传入帧回调。
        self.IRCam_button = QPushButton()
        self.bind_button_click(
            self.IRCam_button,
            "IRCam",
            lambda :BLL_StarIRCam(self.ircam_frame_ready.emit),
            BLL_StopIRCam
        )

        button_row.addWidget(self.udp_button)
        button_row.addWidget(self.ut3200_button)
        button_row.addWidget(self.IRCam_button)
        button_row.addWidget(self.json_button)
        button_row.addWidget(self.reset_button)
        button_row.addStretch(1)
        button_row.addWidget(self.csv_button)
        return button_row

    def config_editor_is_open(self):
        process = self.config_editor_process
        return process is not None and process.poll() is None

    @Slot()
    def open_config_editor(self):
        if self.config_editor_is_open():
            QMessageBox.information(self,"配置文件","配置编辑器已打开")
            return
        try:
            # 列表第一项是启动哪个 EXE，第二项是让它打开哪个 JSON。
            # cwd 指定编辑器的工作目录。Popen 启动后便返回，界面可以继续响应。
            self.config_editor_process = Popen(
                [str(EDITOR_PATH), str(CONFIG_PATH)],
                cwd=str(APP_DIR),
            )
        except OSError as error:
            # 文件找不到或 Windows 无法启动时，在监控台显示原因。
            QMessageBox.warning(self, "配置编辑器启动失败", str(error))

    @Slot()
    def reset_window(self):
        """检查窗口重置条件，确认配置编辑器已经关闭。"""
        # 判断配置编辑器进程是否仍在运行。
        if self.config_editor_is_open():
            # 提醒操作人员保存配置文件并关闭编辑器。
            QMessageBox.information(
                self,
                "重置窗口",
                "请先保存配置文件并关闭配置编辑器，再点击重置窗口。"
            )
            # 结束本次操作，避免继续执行后面的重置流程。
            return
        # 记录定时器原来的运行状态，供线程启动失败时恢复。
        was_active = self.refresh_timer.isActive()
        # 暂停数据刷新，避免 BLL 初始化期间读取设备快照。
        self.refresh_timer.stop()
        try:
            # 启动上一小切片创建的后台重置线程。
            self._start_reset_thread()
        except RuntimeError as error:
            # 如果线程没有启动成功，恢复定时器原来的状态。
            if was_active:
                self.refresh_timer.start()
            QMessageBox.warning(self, "重置线程启动失败", str(error))
            return
        # 禁用当前界面中的所有按钮，避免重复点击和其他操作。
        for button in self.centralWidget().findChildren(QPushButton):
            button.setEnabled(False)
        # 当前只表示任务已经启动。
        self.status_log.appendPlainText("正在重置窗口，请稍候……")

    def _start_reset_thread(self):
        reset_thread = Thread(
            target = self._reset_operation,
            name = "ui_reset",
            daemon = True,
        )
        reset_thread.start()
        self.button_thread = reset_thread

    def _reset_operation(self):
        """在后台停止所有采集任务，重新初始化 BLL 并获取设备快照。"""
        # 记录当前执行步骤，发生异常时用于定位失败原因。
        step = "停止设备采集及数据存储"
        try:
            # 第一步：停止机器狗、UT3200、IRCam、CSV 和看门狗。
            BLL_ShutDowmAll()
            # 第二步：重新读取配置文件并初始化 DataHub。
            step = "加载配置文件"
            BLL_JSON_InitDevices(str(CONFIG_PATH))
            # 第三步：获取重新初始化后的设备快照。
            step = "获取设备快照"
            snapshot = BLL_GetDevicesSnapshot()
            # 任意步骤发生异常，将失败步骤和异常对象发送给 UI 主线程。
        except Exception as error:
            self.reset_result_signal.emit(None, step, error)
            # 中止本次重置，避免继续发送成功信号。
            return
        #全部执行成功，将新的设备快照发送给 UI 主线程。
        self.reset_result_signal.emit(snapshot,"", None)

    @Slot(object,str,object)
    def _on_reset_finished(self,snapshot,step,error):
        """在 UI 主线程接收重置结果，成功后重建窗口内容。"""
        if error is None:
            # 暂时保留旧界面的配置按钮、重置按钮及状态栏。
            old = self.json_button, self.reset_button, self.status_log
            try:
                self._build_window_content(snapshot)
            except  Exception as exc:
                # 界面构建失败时，保留原界面的重试入口。
                self.json_button, self.reset_button, self.status_log = old
                # 记录界面创建阶段发生的异常。
                step, error = "重建窗口", exc
        # 后台任务或界面重建过程中发生异常。
        if error is not None:
            # 允许操作人员修改配置文件和重新执行重置。
            self.json_button.setEnabled(True)
            self.reset_button.setEnabled(True)
            # 将失败步骤及具体原因显示在状态栏和弹窗中。
            message = f"重置失败（{step}）：{error}"
            self.status_log.appendPlainText(message)
            QMessageBox.warning(self, "重置窗口失败", message)
            # 保持数据刷新暂停，避免新旧配置不一致。
            return

        # 显示重置期间尚未处理的旧设备异常。
        for message in take_device_errors():
            self.status_log.appendPlainText(f"[重置前] {message}")
        # 所有步骤执行成功，更新新界面的状态栏。
        self.status_log.appendPlainText("窗口重置成功，请重新启动所需设备。")
        # 恢复原来的 100 ms 刷新定时器。
        self.refresh_timer.start()

    def _build_card_scroll(self, snapshot):
        """把实时监控卡片装进滚动区，统一设置滚动和尺寸。"""
        monitor_page = self.build_monitor_page(snapshot)
        card_scroll = QScrollArea()
        card_scroll.setWidgetResizable(True)
        card_scroll.setWidget(monitor_page)
        card_scroll.setMaximumHeight(280)
        card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        card_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # 最小宽度包含卡片页、竖向滚动条和两侧边框。
        card_min_width = monitor_page.minimumSizeHint().width()
        scrollbar_width = card_scroll.verticalScrollBar().sizeHint().width()
        frame_width = 2 * card_scroll.frameWidth()
        card_scroll.setMinimumWidth(card_min_width + scrollbar_width + frame_width)
        return card_scroll

    def _build_detail_panels(self,snapshot):
        """布置传感器详情和热成像视频，两个面板平分宽度。"""
        print("详情面板收到的设备", [device["id"] for device in snapshot["devices"]])
        panel_row = QHBoxLayout()
        panel_row.setSpacing(12)

        sensor = QGroupBox("传感器详情")
        sensor_layout = QVBoxLayout(sensor)
        # sensor 是现有的「传感器详情」面板。第二个参数表示按钮属于这个面板。
        settings_button = QPushButton("曲线显示设置", sensor)
        # 0 表示按钮不主动分配额外高度；AlignRight 让它靠面板右侧显示。
        sensor_layout.addWidget(settings_button, 0, Qt.AlignmentFlag.AlignRight)
        settings_button.clicked.connect(self.show_curve_settings)

        # Figure 自动布局为上下坐标轴和图例预留空间。
        figure = Figure(layout="constrained")
        canvas = FigureCanvasQTAgg(figure)
        canvas.setMinimumHeight(360)  # 给上下两张图和多行温度图例留出足够高度。
        self.canvas = canvas
        # 把画布放进「传感器详情」的布局。
        # 1 是伸缩因子，让画布使用面板里可伸缩的空间。
        sensor_layout.addWidget(canvas,1)
        current_panel, temp_panel = figure.subfigures(2, 1)  # 整张画布分成上下两块。
        ax_current = current_panel.subplots()  # 上半块放电流坐标轴。
        ax_voltage = ax_current.twinx()
        # 创建第三个 Y 轴，与电流和电压共用时间轴。
        ax_power = ax_current.twinx()
        # 将功率坐标轴向右外移 55 个排版点，避免与电压轴重叠。
        ax_power.spines["right"].set_position(("outward", 55))
        ax_temp = temp_panel.subplots()  # 下半块放温度坐标轴。
        self.curve_axes = (ax_current, ax_voltage, ax_power,ax_temp)  # 保存上方电流，电压，功率和下方温度图，供重画函数使用。
        # 黑底用的 10 种亮色。每张图都从浅青开始分配。
        curve_colors = [
            "#55DDE0",  # 浅青
            "#FFD166",  # 金黄
            "#FF86A6",  # 粉红
            "#86B8FF",  # 浅蓝
            "#B2F078",  # 黄绿
            "#C7A4FF",  # 浅紫
            "#FFAA70",  # 浅橙
            "#76F0BA",  # 薄荷绿
            "#FF7777",  # 珊瑚红
            "#F1F5F9",  # 银白
        ]

        # 为三个坐标轴分别分配颜色，保证电流与电压的颜色互不重复。
        for ax, colors in (
                (ax_current, curve_colors[:5]),  # 电流轴使用前 5 种颜色。
                (ax_voltage, curve_colors[5:]),  # 电压轴使用剩余 5 种颜色。
                (ax_temp, curve_colors),  # 温度轴使用全部 10 种颜色。
        ):
            # 获取当前坐标轴可使用的颜色数量。
            color_count = len(colors)
            # 同一组颜色依次搭配实线、虚线、点划线。
            curve_styles = ["-"] * color_count + ["--"] * color_count + ["-."] * color_count
            # 将颜色与线型一一对应，交给当前坐标轴自动分配。
            ax.set_prop_cycle(color=colors * 3, linestyle=curve_styles)
        # 按信号 ID 保存曲线对象，供刷新和弹窗共用。
        self.curve_lines = {}
        for device in snapshot["devices"]:
            for signal in device["signals"]:
                # 沿用采集规则，只有明确设为 false 的信号才跳过。
                if signal["enabled"] is False:
                    continue
                if device["id"] == "dog" and signal["unit"] == "A":
                    ax = ax_current
                elif device["id"] == "dog" and signal["unit"] == "V":
                    ax = ax_voltage
                # UT3200 的摄氏温度显示在下图，图例使用信号名称。
                elif device["id"] in ("ut3200","dog") and signal["unit"] == "°C":
                    ax = ax_temp
                else:
                    continue
                label = signal["name"]
                line = ax.plot([], [], label=label)[0]
                self.curve_lines[signal["id"]] = line

        self.curve_history_seconds = 60 * 60  # 缓存时长：每条信号保留最近 3600 秒。
        self.curve_window_seconds = 60        # 显示时长：上下两张图先显示最近 60 秒。
        self.curve_sample = {sid: deque() for sid in self.curve_lines}
        for ax in self.curve_axes:
            ax.set_xlim(0.0, self.curve_window_seconds)
        # 标记本轮新增样本的信号。
        self.dirty_curve_ids = set()

        # 第一笔采样到来时，再确定共用时间轴的起点。
        self.curve_start = None
        ax_current.set(xlabel="Time(s)",ylabel="Current(A)")
        ax_voltage.set_ylabel("voltage(V)", color="#76F0BA")
        # 设置电压坐标轴的刻度线及刻度数字颜色。
        ax_voltage.tick_params(axis="y", colors="#76F0BA")
        # 设置电压坐标轴右侧边框的颜色。
        ax_voltage.spines["right"].set_color("#76F0BA")
        # 设置功率坐标轴标题。
        ax_power.set_ylabel("Power (W)", color="#FFEB3B")
        ax_power.tick_params(axis="y", colors="#FFEB3B")
        ax_temp.set(xlabel="Time(s)", ylabel="Temperature(°C)")
        # 每个区域只显示自己那张图的图例。
        # 分别遍历上方电气数据区域和下方温度区域。
        for panel in (current_panel, temp_panel):
            # 当前区域内任意一个坐标轴存在曲线，就创建该区域的图例。
            if any(axis.lines for axis in panel.axes):
                panel.legend(
                    loc="outside upper left",  # 在区域顶部留一行或多行，图例靠左。
                    ncols=5,  # 图例列数上限。
                    columnspacing=1.0,  # 缩小列与列之间的空白。
                    handlelength=1.0,  # 缩短每个条目前面的色线。
                    handletextpad=0.6,  # 缩小色线与通道名称之间的空白。
                    borderpad=0.5,  # 缩小图例四周的内边距。
                    prop={"family": "Microsoft YaHei", "size": 8},
                    frameon=False,
                    borderaxespad=0,
                )

        # 保留自动布局引擎，供尺寸变化或设置更新时恢复。
        self.curve_layout_engine = figure.get_layout_engine()

        def freeze_layout(event):
            """画完一帧后，如果自动排版仍然开启，就固定这次算好的布局。"""
            if figure.get_layout_engine() is self.curve_layout_engine:
                figure.set_layout_engine("none")

        def enable_layout_on_resize(event):
            """画布变宽或变窄时，恢复自动排版，让子图适应新的画布尺寸。"""
            figure.set_layout_engine(self.curve_layout_engine)
        # 尺寸变化时恢复自动布局，下一帧绘完后重新固定。
        canvas.mpl_connect("draw_event", freeze_layout)
        canvas.mpl_connect("resize_event", enable_layout_on_resize)


        ircam = QGroupBox("热成像视频")
        ircam_layout = QVBoxLayout(ircam)
        self.ircam_label = QLabel()
        self.ircam_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ircam_layout.addWidget(self.ircam_label)

        panel_row.addWidget(sensor, 1)
        panel_row.addWidget(ircam, 1)
        return panel_row

    def show_curve_settings(self):
        """点击「曲线显示设置」时，打开设置弹窗。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("曲线显示设置")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("显示最近", dialog))
        time_row = QHBoxLayout()
        layout.addLayout(time_row)
        time_group = QButtonGroup(dialog)
        time_group.setExclusive(True)  # 选择一个档位时，自动取消上一个。
        for minutes in (1,5,10,60):
            seconds = minutes * 60
            button = QPushButton(f'{minutes}分钟', dialog)
            button.setCheckable(True)
            time_group.addButton(button, seconds)
            # 每次打开弹窗时，选中主界面当前正在使用的档位。
            button.setChecked(seconds == self.curve_window_seconds)
            time_row.addWidget(button)  # 把按钮放到刚才创建的横向布局中。

        layout.addWidget(QLabel("显示曲线", dialog))  # 下方为曲线复选框列表。
        # 滚动区承载复选框列表，最大高度由下方设置。
        curve_scroll = QScrollArea(dialog)
        curve_scroll.setWidgetResizable(True)  # 列表宽度跟随弹窗调整。
        curve_scroll.setMaximumHeight(300)     # 内容超出这个高度时，可以向下滚动。
        # 2. 创建滚动区的内容页。所有复选框都放在这一页上。
        curve_list = QWidget()
        list_layout = QVBoxLayout(curve_list)
        list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)  # 项目少时靠上排列。
        # 3. 按现有信号创建复选框，继续用信号 ID 记录对应关系。
        checkboxes = {}
        for sid, line in self.curve_lines.items():
            # line.get_label() 取出建线时用的信号名称，例如“UT3200+ 通道2 温度”。
            checkbox = QCheckBox(line.get_label())
            # 打开弹窗时，按曲线当前的可见状态打勾。上次隐藏的线，这次打开仍是空框。
            checkbox.setChecked(line.get_visible())
            list_layout.addWidget(checkbox)  # 把这一项放进弹窗的纵向布局。
            checkboxes[sid] = checkbox  # 点“确定”时，通过同一个 ID 找回对应的线
        # 4. 把整页交给滚动区，再把滚动区放到弹窗的“显示曲线”标题下方
        curve_scroll.setWidget(curve_list)
        layout.addWidget(curve_scroll)

        # 创建标准按钮区。竖线 | 表示同时需要「确定」和「取消」两种按钮。
        standard = QDialogButtonBox.StandardButton
        buttons = QDialogButtonBox(standard.Ok | standard.Cancel, parent=dialog)
        buttons.button(standard.Ok).setText("确定")
        buttons.button(standard.Cancel).setText("取消")
        layout.addWidget(buttons)               # 把按钮区放进弹窗自己的布局。

        # 按钮区发出信号，弹窗接收信号并记录用户的选择。
        buttons.accepted.connect(dialog.accept)  # 点「确定」，以“接受”结果关闭。
        buttons.rejected.connect(dialog.reject)  # 点「取消」，以“取消”结果关闭。
        # exec() 等到弹窗关闭才返回。点“确定”时，返回值为 Accepted。
        if dialog.exec() == QDialog.DialogCode.Accepted:
            for sid, checkbox in checkboxes.items():
                # isChecked() 读出用户的选择，再交给同一 ID 对应的曲线。
                self.curve_lines[sid].set_visible(checkbox.isChecked())
            self.curve_window_seconds = time_group.checkedId()  # 按钮 ID 对应显示时长（秒）。
            self.redraw_curves(force=True)  # 勾选状态已改变，立即按当前缓存重画。
        dialog.deleteLater()  # 无论点确定、取消还是右上角 ×，都回收这次弹窗。

    def status(self):
        status_log = QPlainTextEdit()
        # 要让屏幕阅读器识别设备状态框。
        status_log.setAccessibleName("设备状态")
        # 无消息时显示占位文字。
        status_log.setPlaceholderText("设备状态")
        status_log.setReadOnly(True)
        status_log.setMaximumBlockCount(200)  # 超过 200 条后移除最早的消息

        margin = 3
        status_log.document().setDocumentMargin(margin)
        line_height = status_log.fontMetrics().lineSpacing()
        frame = status_log.frameWidth()
        # 状态框高度预留三行文字、上下留白和边框。
        status_log.setFixedHeight(3 * line_height + 2 * margin + 2 * frame)
        self.status_log = status_log
        return status_log

    # ── 实时监控卡片与定时刷新 ──────────────────────────────

    def build_monitor_page(self, snapshot):
        # 创建「实时监控」页。各个设备组会从上往下放进这个布局。
        page = QWidget()
        page_layout = QVBoxLayout(page)

        # 字典里的标签属于当前页面。以后初始化重建页面时，要重新登记新标签。
        self.values_labels.clear()

        # 传入 page_layout，表示这次需要建卡，并用启动快照填上初始读数。
        self.update_monitor_cards(snapshot, page_layout)

        # 底部留出伸缩空间，让设备组靠页面顶部排列。
        page_layout.addStretch()
        return page

    def refresh_readings(self):
        snapshot = BLL_GetDevicesSnapshot()
        read_time = monotonic()
        # 同一份快照供报警、卡片和曲线共用。
        self.temperature_alarm_states, alarm_messages = BLL_CheckTemperatureSnapshot(
            snapshot, self.temperature_alarm_states
        )
        # 所有曲线共用本轮快照的读取时刻。
        self.update_monitor_cards(
            snapshot,
            on_signal=lambda signal:self.collect_curve_sample(signal,read_time)
        )
        # 卡片循环结束后，所有新点都已入队，再统一绘图。
        self.redraw_curves()
        for message in alarm_messages:
            self.status_log.appendPlainText(message)

        for message in take_device_errors():
            # 按「日期 时间 设备名 详情」拆分采集异常，详情保留原文。
            date, time, device, detail = message.split(maxsplit=3)
            if device == "UDP":
                message = f"{date} {time}  机器狗 {detail}"
            self.status_log.appendPlainText(message)

            if device == "IRCam":
                continue
            button = {
                "UT3200": self.ut3200_button,
                "UDP": self.udp_button,
            }.get(device)

            # 只有正在采集的按钮才点。已复原的按钮再点就会重新启动。
            if button is not None and button.isChecked():
                button.click()

    @Slot(object)
    def show_ircam_frame(self, frame):
        """在 UI 主线程中，把 HAL 发来的一帧 OpenCV 图像显示到视频面板。"""

        # 停止采集后丢弃 Qt 队列里尚未送达的帧。
        if not self.refresh_timer.isActive() or not self.IRCam_button.isChecked():
            return

        height, width = frame.shape[:2]
        image = QImage(
            frame.data,  # NumPy 数组的像素缓冲区
            width,  # QImage 的参数顺序是先宽、后高
            height,
            frame.strides[0],  # 从一行像素的起点到下一行起点的字节数
            QImage.Format.Format_BGR888,  # OpenCV 默认通道顺序为蓝、绿、红，各 8 位
        )
        # 把图像转成 QLabel 可以显示的 QPixmap，再缩放到视频面板当前的大小。
        pixmap = QPixmap.fromImage(image).scaled(
            self.ircam_label.contentsRect().size(),  # 标签内部可用于显示的区域
            Qt.AspectRatioMode.KeepAspectRatio,  # 保持原始宽高比，避免画面变形
            Qt.TransformationMode.SmoothTransformation,  # 缩放时平滑处理
        )
        self.ircam_label.setPixmap(pixmap)

    def update_monitor_cards(self, snapshot,page_layout=None,*, on_signal=None):
        # 建卡和刷新共用这一组循环，遍历顺序沿用 JSON 中的顺序。
        for device in snapshot["devices"]:
            grid = None
            card_index = 0
            for signal in device["signals"]:
                if signal["enabled"] is False:
                    continue

                # 定时刷新通过回调采集曲线样本，初次建卡不传回调。
                if on_signal is not None:
                    on_signal(signal)
                signal_name = signal["name"]

                if page_layout is not None:
                    # 遇到该设备第一条可显示的信号时，才创建设备组。
                    # 同一设备的读数卡共用一个网格。
                    if grid is None:
                        group = QGroupBox(device["name"])
                        grid = QGridLayout(group)
                        page_layout.addWidget(group)

                    # 信号名称作为卡片标题。卡片里的QLabel专门显示读数。
                    card = QGroupBox(signal_name)
                    card_layout = QVBoxLayout(card)
                    label = QLabel()
                    card_layout.addWidget(label)
                    # 按信号名称登记读数标签，刷新时直接查找对应控件。
                    self.values_labels[signal_name] = label
                    # 每行八张卡片，停用信号不占用位置。
                    row,column = divmod(card_index,8)
                    grid.addWidget(card,row,column)
                    card_index += 1
                else:
                    # 刷新时按名称取出建卡阶段保存的 QLabel。
                    # 当前页面里没有对应卡片时，跳过这条信号。
                    label = self.values_labels.get(signal_name)
                    if label is None:
                        continue
                value = signal["value"]
                fmt = signal["fmt"]
                unit = signal["unit"]
                if value is None or value =="":
                    text = "-"
                elif fmt:
                    try:
                        # 统一按数字格式化温度值和 UDP 数字字符串。
                        text = fmt.format(float(value))
                    except (TypeError, ValueError, IndexError, KeyError):
                        text = str(value)
                else:
                    text = str(value)
                label.setText(f'{text}{unit}')
                # 越限时用红色。空样式会恢复标签的默认字体颜色。
                is_alarm = signal["id"] in self.temperature_alarm_states
                style = "color: #ff6b6b;" if is_alarm else ""

                # 颜色变化时才设置，避免每次定时刷新都重复设置。
                if label.styleSheet() != style:
                    label.setStyleSheet(style)

    def collect_curve_sample(self, signal,read_at):
        sid = signal["id"]
        samples = self.curve_sample.get(sid)
        if samples is None:
            return False

        try:
            value = float(signal["value"])  # 兼容 UDP 的数字字符串和 UT3200 的温度值。
        except (TypeError, ValueError):
            value = float("nan")  # 快照里的 None、空字符串等都按缺测处理。

        if not isfinite(value):
            # 首次缺测时追加 NaN，避免恢复后跨断流区间连线。
            if samples and isfinite(samples[-1][1]):
                samples.append((samples[-1][0], float("nan")))

            return False

        # 第一笔采样定为 0 秒，上下两张图共用这个起点。
        if self.curve_start is None:
            self.curve_start = read_at
        elapsed = read_at - self.curve_start  # 本轮快照对应的横坐标，单位秒。
        if not samples:  # 这条线即将从空图变成有真实读数的曲线。
            self.canvas.figure.set_layout_engine(self.curve_layout_engine)
        samples.append((elapsed, value))

        self.dirty_curve_ids.add(sid)
        # 每条曲线只记录首个样本的调试日志。
        if len(samples) == 1:
            print("曲线收到首笔", sid, read_at, value)
        return True

    def redraw_curves(self,force=False):
        """集中更新本轮收到新点的曲线，最后请求一次重画。"""
        if not self.dirty_curve_ids and not force:
            return

        if force:  # 设置变化时重新计算布局。
            self.canvas.figure.set_layout_engine(self.curve_layout_engine)
        latest_time = max(
            (samples[-1][0] for samples in self.curve_sample.values() if samples),
            default=0)
        keep_form = latest_time - self.curve_history_seconds
        left = max(0.0,latest_time - self.curve_window_seconds)
        right = left+ self.curve_window_seconds

        for sid,samples in self.curve_sample.items():
            # 队首是最早的点。只有早于一小时的数据才从队列中删除。
            while samples and samples[0][0] < keep_form:
                samples.popleft()
            # 隐藏期间照常入队；这一轮跳过该线的绘制。
            line = self.curve_lines[sid]
            if not line.get_visible():
                continue

            # 从队尾向前取当前显示时窗内的样点。
            xs, ys = [], []
            for elapsed, value in reversed(samples):
                if elapsed < left:
                    break
                xs.append(elapsed)
                ys.append(value)

            # 按时间正序交给曲线对象。
            xs.reverse()
            ys.reverse()
            line.set_data(xs, ys)

        for ax in self.curve_axes:
            ax.set_xlim(left, right)  # 两张图共用同一段显示时间。
            ax.relim(visible_only=True)  # 根据当前可见曲线重新计算数据范围。
            ax.autoscale_view(scalex=False)  # 自动调整纵轴，横轴由上一行 set_xlim 指定。

        self.dirty_curve_ids.clear()
        self.canvas.draw_idle()

    # ── 按钮启停与后台结果 ─────────────────────────────────

    def bind_button_click(
        self, button, name, start, stop,
        text_start="开始采集", text_stop="结束采集",
    ):
        """设置按钮的初始状态，并在点击时传入对应的启停函数。"""
        button.setCheckable(True)
        button.setText(f"{name}{text_start}")
        # Qt 提供 checked，lambda 补齐 button_clicked 所需的其余参数。
        button.clicked.connect(
            lambda checked: self.button_clicked(
                button,
                name,
                checked,
                start,
                stop,
                start_text=text_start,
                stop_text=text_stop,
            )
        )

    def button_clicked(
        self, button, name, checked, start, stop, *,
        start_text="开始采集", stop_text="结束采集",
    ):
        """在 UI 主线程处理点击，把本次启停交给后台。"""
        operation = start if checked else stop
        next_text = stop_text if checked else start_text

        # 等待操作结果期间暂停其他启停点击。
        for capture_button in (self.udp_button,
                               self.ut3200_button,
                               self.csv_button,
                               self.IRCam_button,
                               self.reset_button,
                               ):
            capture_button.setEnabled(False)

        # 这个线程只执行本次启停，持续采集和存储由 BLL 与 HAL 管理。
        button_thread = Thread(
            target=self.button_operation,
            args=(operation, button, name, checked, next_text),
            daemon=True,
        )
        try:
            button_thread.start()
            self.button_thread = button_thread
        except RuntimeError as error:
            # 线程启动失败时，当前仍在 UI 主线程，可以直接恢复按钮。
            self.update_button_after_operation(button, name, checked, next_text, error)

    def button_operation(self, operation, button, name, checked, next_text):
        """在后台调用 BLL 启停函数，并把结果发给主线程。"""
        error = None
        try:
            operation()
        except Exception as caught:
            error = caught
        self.button_result_signal.emit(button, name, checked, next_text, error)

    @Slot(object, str, bool, str, object)
    def update_button_after_operation(self, button, name, checked, next_text, error):
        """在主线程恢复按钮。成功时更新文字，失败时还原勾选状态。"""
        for capture_button in (
                self.udp_button,
                self.ut3200_button,
                self.csv_button,
                self.IRCam_button,
                self.reset_button,
                ):
            capture_button.setEnabled(True)

        if button in (
                self.udp_button,
                self.ut3200_button,
                self.csv_button,
                self.IRCam_button
                ):
            action = "启动" if checked else "关闭"
            if error is None:
                result = "成功"
            else:
                # 异常摘要保留 HAL 附加说明，并合并为单行状态消息。
                parts = format_exception_only(error)
                detail = "；".join(" ".join(part.split()) for part in parts if part.strip())
                result = f"失败（{detail}）"

            timestamp = datetime.now().isoformat(sep=" ", timespec="seconds")
            self.status_log.appendPlainText(f"{timestamp}  {name} {action}{result}")

        if error is not None:
            button.setChecked(not checked)
            QMessageBox.warning(self, f"{name} 操作失败", str(error))
            return

        button.setText(f"{name}{next_text}")

        if button is self.IRCam_button and not checked:
            # QLabel 设置文字时会替换原来的 pixmap。
            self.ircam_label.setText("未开始采集")

    @Slot()
    def stop_on_quit(self):
        if self.button_thread is not None:
            self.button_thread.join()
        try:
            BLL_ShutDowmAll()
        except RuntimeError as error:
            print(f"退出清理失败：{error}")

# ── 全局界面样式 ──────────────────────────────────────

def apply_app_style(app: QApplication) -> None:
    """为整个 Qt 应用设置深色主题，保留原有控件布局。"""

    app.setStyleSheet("""

        /* ==================== 1. 全局背景 ==================== */
        /* 设置整个应用程序的默认背景颜色和文字颜色 */
        QWidget {
            background-color: #0F1218;
            color: #E8EDF5;
        }
        /* ==================== 2. 设备分组及功能面板 ==================== */

        /* 四足机器狗、UT3200、传感器详情、热成像视频等外层组框 */
        QGroupBox {
            background-color: #161B23;
            border: 1px solid #303946;
            border-radius: 6px;
            margin-top: 0.7em;
        }
        /* 保留原来的标题位置和留白，用面板底色遮住标题背后的边线 */
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 10px;
            padding: 0 4px;
            background-color: #161B23;
            color: #67D3FF;
        }
        /* ==================== 3. 实时数据卡片 ==================== */
        /* 设备组内的信号卡片，沿用外层组框的边框宽度和圆角 */
        QGroupBox > QGroupBox {
            background-color: #1D2530;
            border-color: #354253;
        }

        /* 卡片标题，显示 JSON 中配置的信号名称 */
        QGroupBox > QGroupBox::title {
            background-color: #1D2530;
            color: #B7C5D8;
        }

        /* 正常读数使用亮白色，报警时由 update_monitor_cards() 单独标红 */
        QGroupBox > QGroupBox > QLabel {
            background-color: transparent;
            color: #F5F8FF;
        }

        /* ==================== 4. 操作按钮 ==================== */

        /* 按钮默认状态，保留原来的边框宽度、圆角和内边距 */
        QPushButton {
            background-color: #1B2531;
            border: 1px solid #3B4A5C;
            border-radius: 4px;
            padding: 4px 10px;
        }

        /* 鼠标悬停时，提高按钮背景和边框的亮度 */
        QPushButton:hover {
            background-color: #243749;
            border-color: #59C7FF;
        }

        /* 采集、存储按钮被选中，或者曲线时间档位被选中 */
        QPushButton:checked {
            background-color: #103B55;
            color: #79DCFF;
            border-color: #299ACD;
        }

        /* 设备启停或窗口重置期间，禁用按钮的文字变暗 */
        QPushButton:disabled {
            color: #728092;
        }

    """)

# ── 程序入口 ────────────────────────────────────────────

def main():
    """加载同目录的 JSON 配置，用初始快照创建窗口，再进入 Qt 事件循环。"""
    app = QApplication([])
    # 设置 Matplotlib 曲线图的黑色背景及浅色坐标轴。
    mpl_style.use("dark_background")
    # 将当前应用对象传给样式函数，统一设置 Qt 控件的外观。
    apply_app_style(app)

    BLL_JSON_InitDevices(str(CONFIG_PATH))
    snapshot = BLL_GetDevicesSnapshot()

    window = UI_MainWindow(snapshot)
    app.aboutToQuit.connect(window.stop_on_quit)
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
