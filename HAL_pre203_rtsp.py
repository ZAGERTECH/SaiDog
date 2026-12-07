# -*- coding: utf-8 -*-
"""
PRE203 实时画面 + 温度显示（纯 RTSP 方案，最终推荐版）

原理：
    PRE203 的 RTSP 主码流里已经叠加了温度数字（最高温/最低温）、
    彩色温标条和伪彩画面。所以只拉 RTSP 一条流，画面和温度就都齐了。

    无需 ISAPI 轮询，也不会触发设备限流，实时性最好（视频帧率）。

依赖：opencv-python
运行：python HAL_pre203_rtsp.py
操作：q 或 Esc 退出
"""
import time
import cv2
from HAL_error_queue import report_device_error

# ---- 设备参数 ----
DEVICE_IP = "192.168.1.64"
USERNAME = "admin"
PASSWORD = "Password;;"

# 主码流（画面带温度叠加）；网络差可用子码流 /Streaming/Channels/102
RTSP_URL = f"rtsp://{USERNAME}:{PASSWORD}@{DEVICE_IP}:554/Streaming/Channels/101"

def HAL_IRCam_Open():
    return cv2.VideoCapture(
        RTSP_URL,
        cv2.CAP_FFMPEG,
        [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 2000,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2000,
        ],
    )

def HAL_IRCam_ReceiveThread(cap, stop_event, frame_callback):
    disconnect_reported = False
    try:
        while not stop_event.is_set():
            ok, frame = cap.read()

            if stop_event.is_set():
                break  # 手动停止时直接退出。

            if ok:
                disconnect_reported = False
                if not stop_event.is_set():
                    frame_callback(frame)
                continue

            if not disconnect_reported:
                report_device_error(
                    "IRCam",
                    RuntimeError("热像仪视频断流，正在尝试重连"),
                )
                disconnect_reported = True
            cap.release()
            # 接入 HAL 时可用 stop_event.wait(1)，这样收到停止通知就能提前结束等待。
            cap = None
            if stop_event.wait(1):
                break
            cap = HAL_IRCam_Open()
        # 回到循环开头，下一轮用新建的 cap 读帧。
    except Exception as error:
        report_device_error("IRCam", error)  # 交给 UI 的异常队列。
    finally:
        stop_event.set()  # 标记本次采集已退出。
        if cap is not None:
            try:
                cap.release()  # 释放当前的视频连接。
            except Exception as error:
                report_device_error("IRCam", error)


def main():
    print("PRE203 实时画面 + 温度（RTSP）")
    print(f"取流地址: rtsp://...@{DEVICE_IP}:554/Streaming/Channels/101")
    print("操作：q 或 Esc 退出\n")

    # cap 保存电脑端的 RTSP 连接，后续通过它读画面和关闭连接。
    # 接入 HAL 时，可在创建 cap 时指定 cv2.CAP_FFMPEG 和两项超时。
    # CAP_PROP_OPEN_TIMEOUT_MSEC 对应打开连接，CAP_PROP_READ_TIMEOUT_MSEC
    # 对应等待读帧。单位都是毫秒，例如 2000 表示 2 秒。
    cap = cv2.VideoCapture(RTSP_URL)
    # isOpened() 只检查视频流是否打开，每次读帧的结果由下面的 ok 判断。
    if not cap.isOpened():
        print("RTSP 打开失败，请检查：")
        print("  1. 网线是否连接、IP 是否同网段")
        print("  2. 账号密码是否正确")
        print("  3. RTSP 端口是否为 554")
        return
    #设置窗口名称以及允许用户手动调整窗口大小
    win = "PRE203 Thermal"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)

    # 查询视频流报告的帧率，供启动日志显示。
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    print(f"已连接，视频帧率约 {fps:.0f} fps\n")

    while True:
        # 每次取出并解码下一帧。ok 表示读帧成功，frame 是这一帧的图像数据。
        ok, frame = cap.read()
        if not ok:
            print("视频断流，尝试重连...")
            cap.release()
            # 接入 HAL 时可用 stop_event.wait(1)，这样收到停止通知就能提前结束等待。
            time.sleep(1)
            cap = cv2.VideoCapture(RTSP_URL)
            # 回到循环开头，下一轮用新建的 cap 读帧。
            continue

        # 伪彩和温度数字已经叠在这一帧里，直接显示整张图即可。
        # HAL 采集循环在这里用 frame_callback(frame) 把画面交给 BLL，供 UI 取用。
        cv2.imshow(win, frame)
        # 处理窗口事件并检测按键，& 0xFF 取键码低 8 位。27 是 Esc 的键码。
        key = cv2.waitKey(1) & 0xFF
        if key == ord('q') or key == 27:
            break

    # 按键退出后关闭取流连接和预览窗口。HAL 采集线程在 finally 中释放连接，
    # 这样收到 stop_event 或遇到异常退出时都能清理。
    cap.release()
    cv2.destroyAllWindows()
    print("已退出")


# 直接运行脚本时启动独立预览。HAL 导入这个模块时只加载模块中的定义和配置。
if __name__ == "__main__":
    main()
