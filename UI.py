"""机器狗监控台。主窗口负责布局、实时读数和采集操作的结果显示。"""
#导入说明
# Python 标准库提供时间处理、文件路径、后台线程和异常摘要。
# deque 是双端队列，后续用来保存每条实时曲线最近的采样点。
# Matplotlib 的 figure 是图形模块，Figure 是用来创建整张图的类。
# FigureCanvasQTAgg 把 Figure 装进 Qt 画布，再放入「传感器详情」。
# pyplot 的 xlabel 和 ylabel 分别设置当前绘图区的横轴和纵轴标题。
# PySide6 提供窗口、控件、布局、定时器以及信号和槽。
# 项目模块中，HAL 提供采集异常，BLL 管理设备快照、采集启停、CSV 存储和温度报警。
from math import isfinite  # 判断读数是否是有效数字，0 也属于有效读数。
from datetime import datetime
from pathlib import Path
from time import monotonic
from threading import Thread
from traceback import format_exception_only
from collections import deque
from PySide6.QtGui import QImage, QPixmap,QIcon
from matplotlib import style as mpl_style
from HAL_error_queue import take_device_errors
# 导入 Qt 画布控件，让 Matplotlib 的图可以放进 PySide6 布局。
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
# 导入 Figure，用来创建画布上显示的整张图。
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


class UI_MainWindow(QMainWindow):
    # 声明操作结果信号。后台操作完成后调用 emit()，由 UI 主线程的槽接收。
    # 参数依次为按钮、设备名、勾选状态、下一次操作的文字和异常。
    button_result_signal = Signal(object, str, bool, str, object)

    # 新增信号：热像仪每读到一帧，就通过这个信号把图像发给界面。
    # Signal(object) 表示这个信号接收一个 Python 对象。
    # 在这里，这个对象就是 cap.read() 返回的 NumPy 图像数组 frame。
    ircam_frame_ready = Signal(object)

    # ── 主窗口与区域布局 ──────────────────────────────────

    def __init__(self, snapshot):
        """按顶部按钮栏、中部卡片区、底部详情区的顺序组装窗口。"""
        super().__init__()
        self.setWindowTitle("机器狗监控台")
        icon_path = Path(__file__).with_name("robotdog.ico")  # 从 UI.py 同目录找图片
        self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(900, 600)

        # 按信号名称保存读数标签，配置应保证名称全局唯一。
        self.values_labels = {}
        #存储报警状态信息
        self.temperature_alarm_states = {}
        central = QWidget()
        main_layout = QVBoxLayout(central)
        #添加按钮行
        main_layout.addLayout(self._build_button_row())
        #添加实时监控卡片的滚动区
        main_layout.addWidget(self._build_card_scroll(snapshot))
        #添加传感器详情和热成像视频
        main_layout.addLayout(self._build_detail_panels(snapshot), 1)

        main_layout.addWidget(self.status())
        self.setCentralWidget(central)

        self.button_thread = None
        # 后台发出结果后，Qt 将接收槽排到 UI 主线程执行。
        self.button_result_signal.connect(
            self.update_button_after_operation,
            Qt.ConnectionType.QueuedConnection,
        )
        # 建立连接：收到 ircam_frame_ready 信号时，执行 show_ircam_frame。
        self.ircam_frame_ready.connect(
            self.show_ircam_frame,
            # QueuedConnection 会把这次调用放入 UI 主线程的事件队列。
            # 主线程处理到它时，执行 show_ircam_frame(frame)，就可以安全更新 QLabel。
            Qt.ConnectionType.QueuedConnection,
        )

        # 主线程每 100 毫秒读取一次快照。
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_readings)
        self.refresh_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.refresh_timer.start(100)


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
        self.bind_button_click(
            self.csv_button,
            "CSV",
            BLL_CSV_Start,
            BLL_CSV_Stop,
            text_start="开始存储",
            text_stop="结束存储",
        )

        # 热像仪接入后，在这里绑定它的启停函数。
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
        button_row.addStretch(1)
        button_row.addWidget(self.csv_button)
        return button_row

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
        # 从收到的快照里逐个取设备 ID，确认数据确实传到了这里。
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

        #创建一张空白图纸，此张空白纸用来画QT画布
        #让整张图自动安排两个绘图区的位置，给图例留出空间。
        figure = Figure(layout="constrained")
        canvas = FigureCanvasQTAgg(figure)
        canvas.setMinimumHeight(360)  # 给上下两张图和多行温度图例留出足够高度。
        self.canvas = canvas
        # 把画布放进「传感器详情」的布局。
        # 1 是伸缩因子，让画布使用面板里可伸缩的空间。
        sensor_layout.addWidget(canvas,1)
        # Figure 接收行数和列数，返回上下两个绘图区。
        # sharex=True 让两张图使用同一条时间轴。
        current_panel, temp_panel = figure.subfigures(2, 1)  # 整张画布分成上下两块。
        ax_current = current_panel.subplots()  # 上半块放电流坐标轴。
        ax_temp = temp_panel.subplots()  # 下半块放温度坐标轴。
        # 保存下方绘图区，让 redraw_curves() 也能找到它。
        self.curve_axes = (ax_current, ax_temp)  # 保存上方电流图和下方温度图，供重画函数使用。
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

        color_count = len(curve_colors)
        # 前 10 条用实线，接着 10 条用虚线，再接着 10 条用点划线。
        curve_styles = ["-"] * color_count + ["--"] * color_count + ["-."] * color_count

        for ax in self.curve_axes:
            # 颜色列表重复三轮，和上面的 30 个线型一一对应。
            ax.set_prop_cycle(color=curve_colors * 3, linestyle=curve_styles)
        # 以id来保存需要画线的数据
        self.curve_lines = {}
        for device in snapshot["devices"]:
            for signal in device["signals"]:
                # 沿用采集规则，只有明确设为 false 的信号才跳过。
                if signal["enabled"] is False:
                    continue

                if device["id"] == "dog" and signal["unit"] == "A":
                    ax = ax_current
                    label = signal["name"]
                # UT3200 的摄氏温度交给下图，图例用实际通道号。
                elif device["id"] == "ut3200" and signal["unit"] == "°C":
                    ax = ax_temp
                    label = signal["name"]
                else:
                    continue
                # 把空坐标和名称交给 ax，[0] 取出刚创建的那条线。
                line = ax.plot([], [], label=label)[0]
                # 把线交给主窗口保存，后续刷新时用信号 ID 找回它。
                self.curve_lines[signal["id"]] = line

        self.curve_history_seconds = 60 * 60  # 缓存时长：每条信号保留最近 3600 秒。
        self.curve_window_seconds = 60        # 显示时长：上下两张图先显示最近 60 秒。
        self.curve_sample = {sid: deque() for sid in self.curve_lines}
        for ax in self.curve_axes:
            ax.set_xlim(0.0, self.curve_window_seconds)
        # 集合里存放本轮有新采样的信号 ID，同一个 ID 只记一次。
        # 放到 self 上，让收样本和绘图这两个方法都能访问。
        self.dirty_curve_ids = set()

        # 第一笔采样到来时，再确定共用时间轴的起点。
        self.curve_start = None
        ax_current.set(xlabel="Time(s)",ylabel="Current(A)")
        ax_temp.set(xlabel="Time(s)", ylabel="Winding(°C)")
        # 每次循环取一个绘图区及其图例列数。上图两列，下图四列。
        # 每个区域只显示自己那张图的图例。
        for panel, ax in ((current_panel, ax_current), (temp_panel, ax_temp)):
            if ax.lines:
                panel.legend(
                    loc="outside upper left",  # 在区域顶部留一行或多行，图例靠左。
                    ncols=5,  # 每行最多x项
                    columnspacing=1.0,  # 缩小列与列之间的空白。
                    handlelength=1.0,  # 缩短每个条目前面的色线。
                    handletextpad=0.6,  # 缩小色线与通道名称之间的空白。
                    borderpad=0.5,  # 缩小图例四周的内边距。
                    prop={"family": "Microsoft YaHei", "size": 8},
                    frameon=False,
                    borderaxespad=0,
                )

        # 窗口曲线布局，降低延迟
        # 这个布局引擎会根据画布大小、刻度文字和图例，计算上下两张子图的位置。
        # 先把引擎对象保存在 self 上，后面调整窗口大小时，就能重新启用同一个引擎。
        self.curve_layout_engine = figure.get_layout_engine()

        def freeze_layout(event):
            """画完一帧后，如果自动排版仍然开启，就固定这次算好的布局。"""
            # get_layout_engine() 取出当前引擎。
            # Python 的 is 判断它和我们之前保存的引擎是不是同一个对象。
            # 第一次排版完成时，条件成立。后续普通刷新时，布局已经固定，会跳过这里。
            if figure.get_layout_engine() is self.curve_layout_engine:
                # "none" 是 Matplotlib 规定的参数值，表示关闭自动排版。
                # 上下两张子图沿用当前位置，电流和温度曲线仍然可以继续更新。
                figure.set_layout_engine("none")

        def enable_layout_on_resize(event):
            """画布变宽或变窄时，恢复自动排版，让子图适应新的画布尺寸。"""
            # 把刚才保存的引擎重新交给 figure。
            # 下一帧绘制时，引擎会按新的宽高计算子图位置。
            # 等这一帧画完，draw_event 会再次触发 freeze_layout，把新布局固定下来。
            figure.set_layout_engine(self.curve_layout_engine)
        # mpl_connect(事件名, 回调函数) 用来登记“发生什么事，就调用哪个函数”。
        # 这两个函数只需要知道事件已经发生，所以函数体里没有用到 event 的具体内容。
        # 每次画完一帧，检查是否需要固定布局。
        canvas.mpl_connect("draw_event", freeze_layout)
        # 每次画布尺寸变化，重新启用自动排版。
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

        layout.addWidget(QLabel("显示曲线", dialog))  # 下面接你已有的曲线复选框。
        # 1. 创建滚动区。180 是曲线列表的最大高度，单位是像素。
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
            self.curve_window_seconds = time_group.checkedId()  # 新增：读取所选秒数。
            self.redraw_curves(force=True)  # 勾选状态已改变，立即按当前缓存重画。
        dialog.deleteLater()  # 无论点确定、取消还是右上角 ×，都回收这次弹窗。

    def status(self):
        status_log = QPlainTextEdit()
        #给屏幕阅读器取个名字
        status_log.setAccessibleName("设备状态")
        #无消息时的字段是"设备状态"
        status_log.setPlaceholderText("设备状态")
        status_log.setReadOnly(True)
        status_log.setMaximumBlockCount(200)  # 超过 200 条后移除最早的消息

        # 文档上方和下方各留 3 像素，再加上边框和两行文字的高度。
        margin = 3
        status_log.document().setDocumentMargin(margin)
        line_height = status_log.fontMetrics().lineSpacing()
        frame = status_log.frameWidth()
        ## 高度：文字 + 上下留白 + 上下边框，再留 2 像素余量
        status_log.setFixedHeight(3 * line_height + 2 * margin + 2 * frame)
        self.status_log = status_log
        return status_log

    # ── 实时监控卡片与定时刷新 ──────────────────────────────

    #建立数值监视页面
    def build_monitor_page(self, snapshot):
        #各个设备组从上到下使用垂直布局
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
        # 省略第二个参数，page_layout 会使用默认值 None。
        # 这次复用已有卡片，只更新其中的读数。
        self.temperature_alarm_states, alarm_messages = BLL_CheckTemperatureSnapshot(
            snapshot, self.temperature_alarm_states
        )
        # 把共用方法交给卡片循环，由循环逐条传入 signal。
        self.update_monitor_cards(
            snapshot,
            on_signal=lambda signal:self.collect_curve_sample(signal,read_time)
        )
        # 卡片循环结束后，所有新点都已入队，再统一绘图。
        self.redraw_curves()
        for message in alarm_messages:
            self.status_log.appendPlainText(message)
        # 这里已经在 Qt 主线程，可以直接写状态框。
        for message in take_device_errors():
            # 现有消息格式是「日期 时间  设备名 采集异常：……」。
            # 例如「2026-11-25 15:48:49  UT3200 采集异常：……」。
            date, time, device, detail = message.split(maxsplit=3)
            if device == "UDP":
                message = f"{date} {time}  机器狗 {detail}"
            self.status_log.appendPlainText(message)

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

        # 用户点击停止时，按钮会先取消勾选。
        # 这时事件队列里可能还有刚才发出的帧，直接跳过即可。
        if not self.IRCam_button.isChecked():
            return

        # OpenCV 彩色图像的形状通常是 (高度, 宽度, 颜色通道数)。
        # 例如 shape 为 (480, 640, 3)，表示高 480、宽 640、每像素 3 个通道。
        height, width = frame.shape[:2]

        # 告诉 Qt 如何读取 frame 里的像素。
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

        # 用新画面替换标签中上一帧画面。
        self.ircam_label.setPixmap(pixmap)

    def update_monitor_cards(self, snapshot,page_layout=None,*, on_signal=None):
        # 建卡和刷新共用这一组循环，遍历顺序沿用 JSON 中的顺序。
        for device in snapshot["devices"]:
            # 每到一个新设备，就重新准备它自己的网格和卡片编号。
            grid = None
            card_index = 0
            for signal in device["signals"]:
                if signal["enabled"] is False:
                    continue

                # 启动建卡时没有传 on_signal，定时刷新时才会传入。
                #on_signal(signal)等同于self.update_current_curve(signal)
                if on_signal is not None:
                    on_signal(signal)
                signal_name = signal["name"]

                if page_layout is not None:
                    # 遇到该设备第一条可显示的信号时，才创建设备组。
                    # 同一设备接下来的卡使用grid网格布局
                    if grid is None:
                        #按照device的数量分成若干个设备组
                        group = QGroupBox(device["name"])
                        grid = QGridLayout(group)
                        #每个设备组之间垂直布局
                        page_layout.addWidget(group)

                    # 信号名称作为卡片标题。卡片里的QLabel专门显示读数。
                    card = QGroupBox(signal_name)
                    card_layout = QVBoxLayout(card)
                    label = QLabel()
                    card_layout.addWidget(label)
                    # 按信号名称登记读数标签，刷新时直接查找对应控件。
                    self.values_labels[signal_name] = label
                    #每行四张卡片，编号只统计实际显示的卡片，停用项不占位置。
                    row,column = divmod(card_index,8)
                    grid.addWidget(card,row,column)
                    card_index += 1
                else:
                    # 刷新时按名称取出建卡阶段保存的 QLabel。
                    # 当前页面里没有对应卡片时，跳过这条信号。
                    label = self.values_labels.get(signal_name)
                    if label is None:
                        continue
                # label要么是刚创建的，要么是已经存在的。
                # 两种情况都用当前信号的 value、fmt 和 unit 来设置文字。
                value = signal["value"]
                fmt = signal["fmt"]
                unit = signal["unit"]
                if value is None or value =="":
                    text = "-"
                elif fmt:
                    try:
                        # UT3200 提供数字，Dog UDP 可能提供数字字符串。
                        # 转成 float 后，"{:.1f}" 可以把 "25.64" 显示为 "25.6"。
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
        # 用这条信号的 ID 找到它自己的队列。
        sid = signal["id"]
        samples = self.curve_sample.get(sid)
        if samples is None:
            return False

        try:
            value = float(signal["value"])  # 兼容 UDP 的数字字符串和 UT3200 的温度值。
        except (TypeError, ValueError):
            value = float("nan")  # 快照里的 None、空字符串等都按缺测处理。

        if not isfinite(value):
            # 这条线之前有数据、现在第一次缺测：在最后一个点的位置放一个断线标记。
            # 将来设备恢复时，Matplotlib 就会从新点起笔，不会跨过断流期间连线。
            if samples and isfinite(samples[-1][1]):
                samples.append((samples[-1][0], float("nan")))

            return False  # 只跳过当前信号；卡片循环会继续处理下一条信号。

        # 第一笔采样定为 0 秒，上下两张图共用这个起点。
        if self.curve_start is None:
            self.curve_start = read_at
        elapsed = read_at - self.curve_start  # 本轮快照对应的横坐标，单位秒。
        if not samples:  # 这条线即将从空图变成有真实读数的曲线。
            self.canvas.figure.set_layout_engine(self.curve_layout_engine)
        samples.append((elapsed, value))

        # 告诉后面的绘图方法，这条线本轮需要更新。
        self.dirty_curve_ids.add(sid)
        # 临时验收用。每条曲线只打印收到的第一笔。
        if len(samples) == 1:
            print("曲线收到首笔", sid, read_at, value)
        # 告诉调用者，本轮确实存入了一笔新采样。
        return True

    def redraw_curves(self,force=False):
        """集中更新本轮收到新点的曲线，最后请求一次重画。"""
        # 集合为空时，本轮没有曲线收到新点。
        if not self.dirty_curve_ids and not force:
            return

        if force:  # 弹窗确认时传入 True；平时定时刷新使用默认值 False。
            self.canvas.figure.set_layout_engine(self.curve_layout_engine)
        latest_time = max(
            (samples[-1][0] for samples in self.curve_sample.values() if samples),
            default=0)
        keep_form = latest_time - self.curve_history_seconds
        left = max(0.0,latest_time - self.curve_window_seconds)  # 画面的左边界
        right = left+ self.curve_window_seconds                  # 画面的右边界

        for sid,samples in self.curve_sample.items():
            # 队首是最旧的点。只有早于一小时的数据才从队列中删除。
            while samples and samples[0][0] < keep_form:
                samples.popleft()
            # 隐藏期间照常入队；这一轮跳过该线的绘制。
            line = self.curve_lines[sid]
            if not line.get_visible():
                continue

            # 从队尾向前取，遇到一分钟以前的点就停，避免每次遍历整小时。
            xs, ys = [], []
            for elapsed, value in reversed(samples):
                if elapsed < left:
                    break
                xs.append(elapsed)
                ys.append(value)

            # 刚才是从新到旧取点，画线前恢复为从旧到新。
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
    # 绑定点击 → 选择启停函数 → 后台执行 → 发出结果 → 主线程更新按钮。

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
                               self.IRCam_button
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

    # 接收 button_result_signal 发来的启停结果，在 UI 主线程更新按钮。
    # 类型按顺序对应：按钮对象、设备名、点击后的勾选状态、下一次操作的文字、异常对象。
    @Slot(object, str, bool, str, object)
    def update_button_after_operation(self, button, name, checked, next_text, error):
        """在主线程恢复按钮。成功时更新文字，失败时还原勾选状态。"""
        for capture_button in (
                self.udp_button,
                self.ut3200_button,
                self.csv_button,
                self.IRCam_button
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
                # 第一部分是「异常类型: 主要原因」。
                # 如果 HAL 调过 error.add_note()，后面还会带上附加说明。
                parts = format_exception_only(error)
                # 把每部分里的换行和多余空白合成空格，再用分号分隔。
                # 这样一次失败在状态框里仍然是一条日志。
                detail = "；".join(" ".join(part.split()) for part in parts if part.strip())
                result = f"失败（{detail}）"

            timestamp = datetime.now().isoformat(sep=" ", timespec="seconds")
            # appendPlainText() 在末尾追加一条消息，之前的消息仍可向上滚动查看。
            self.status_log.appendPlainText(f"{timestamp}  {name} {action}{result}")

        if error is not None:
            button.setChecked(not checked)
            QMessageBox.warning(self, f"{name} 操作失败", str(error))
            return

        button.setText(f"{name}{next_text}")

        # checked 是用户点击后的状态。取消勾选表示这次执行的是停止。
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
            # 应用已经在退出，把失败原因写到运行终端。
            print(f"退出清理失败：{error}")


# ── 程序入口 ────────────────────────────────────────────

def main():
    """加载同目录的 JSON 配置，用初始快照创建窗口，再进入 Qt 事件循环。"""
    app = QApplication([])
    # 设置 Matplotlib 的默认配色。
    # 后面创建 Figure 和两个子图时，画布和绘图区都会采用黑色背景，
    # 坐标轴、刻度、轴标题和图例文字会使用浅色。
    mpl_style.use("dark_background")

    # 设置 Qt 控件配色。QWidget 规则覆盖主窗口、卡片、标签和状态消息栏。
    app.setStyleSheet("""
        QWidget {
            background-color: #000000;
            color: #eeeeee;
        }
        /* 所有组框使用固定的灰色边线，在黑色背景上清晰可见。 */
        QGroupBox {
            border: 1px solid #888888;
            border-radius: 6px;
            margin-top: 0.7em;  /* 在顶部给组框标题留出空间。 */
        }

        /* 组框标题放在左上角，用黑色背景盖住标题背后的边线。 */
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 10px;
            padding: 0 4px;
            background-color: #000000;
            color: #eeeeee;
        }
        /* 用灰色边框区分黑底上的按钮和周围区域 */
        QPushButton {
            border: 1px solid #666666;
            border-radius: 4px;
            padding: 4px 10px;
        }

        /* 鼠标悬停、采集已启动、按钮暂时禁用时，给出不同的视觉反馈 */
        QPushButton:hover {
            background-color: #222222;
        }
        QPushButton:checked {
            background-color: #303030;
            border-color: #aaaaaa;
        }
        QPushButton:disabled {
            color: #888888;
        }
    """)
    config_path = Path(__file__).with_name("signals_config.json")
    BLL_JSON_InitDevices(str(config_path))
    snapshot = BLL_GetDevicesSnapshot()

    window = UI_MainWindow(snapshot)
    app.aboutToQuit.connect(window.stop_on_quit)
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
