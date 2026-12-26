#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dashboard.py — 双相机画面 + 关节数据实时仪表盘
在 VM 窗口里运行，能看到：
  左: cam0 (8899)   右: cam1 (8900)
  底部黑条: J1~J6 实时角度(度) + 状态
按 q 退出

用途
----
采集前的一屏自检工具：一次看清「两路相机是否都出图」和「关节角度是否随摇臂变化」，
避免盲采一整批数据后才发现某路相机黑屏或关节反馈没上来。

依赖
----
    pip install numpy opencv-python python-can
    系统侧需要 socketcan 已起 can0（ip link set can0 up type can bitrate 1000000）

运行命令
--------
    python dashboard.py

预期输出示例
------------
    终端：
        仪表盘已启动，按 q 退出
        左: cam0(8899)  右: cam1(8900)  底: 实时关节角度
    窗口 "Piper Dashboard"：
        上半部分 1280x480：左 cam0 / 右 cam1 的实时画面
        下半部分 1280x110：黑条上一行绿色 J1=..J6= 角度，按 q 后打印「仪表盘已关闭」
"""
import socket, struct, time, threading
import cv2
import numpy as np
import can

# ===== 配置 =====
CAM0_HOST, CAM0_PORT = "192.168.169.1", 8899   # VM 经 NAT 访问 Windows
CAM1_HOST, CAM1_PORT = "192.168.169.1", 8900
CAN_CHANNEL = "can0"
W, H = 640, 480

# ===== 全局帧缓冲 =====
# 用模块级全局变量做线程间数据交接而不是队列：显示端只关心「最新一帧」，
# 队列会积压出延迟，直接覆盖最新值反而能让画面永远跟手
frame0 = None
frame1 = None
joints_deg = [0.0]*6   # 实时关节角度(度)
running = True

# ===== 相机拉流线程 =====
def pull_cam(host, port, idx):
    """拉取一路相机的 MJPEG-over-TCP 流，持续刷新全局 frame0 / frame1。

    协议是自定义的：每帧先发 4 字节大端长度，再跟这么长的 JPEG 数据
    （Windows 端推流脚本与本文件配套，改协议时两边必须同时改）。

    参数:
        host, port: 推流端地址；VM 里是 Windows 的 NAT 地址。
        idx: 0 表示写到 frame0，其余值写到 frame1。

    返回:
        None。函数体是 while running 的死循环，靠 running=False 或线程被杀退出。
    """
    global frame0, frame1
    while running:
        try:
            # 每轮重连都新建 socket：断线（网线拔掉、Windows 推流重启）后能从干净状态恢复
            s = socket.create_connection((host, port), timeout=3)
            # 包成文件对象，read(n) 保证凑满 n 字节，省掉手动处理半包/粘包的循环
            f = s.makefile('rb')
            while running:
                raw_len = f.read(4)
                if len(raw_len) < 4:
                    break
                length = struct.unpack('>I', raw_len)[0]
                data = f.read(length)
                # 数据不足说明对端提前关闭，跳出内层循环回去重连
                if len(data) < length:
                    break
                img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    if idx == 0:
                        frame0 = img
                    else:
                        frame1 = img
            s.close()
        except Exception:
            # 吞掉异常只打日志会刷屏（断线时每秒一条），这里静默后 1s 重试即可
            time.sleep(1.0)  # 断线重连

# ===== CAN 关节接收线程 =====
def pull_can():
    """监听 socketcan 上的关节反馈帧，把角度拆成 J1~J6 写入全局 joints_deg。

    帧格式：0x2A5 / 0x2A6 / 0x2A7 三帧合起来覆盖 6 个关节，每帧 8 字节装 2 个关节，
    每个关节是有符号整数、单位 0.001°（毫度制），x0.001 后即得度。

    参数:
        无。

    返回:
        None。同样是死循环，退出前会 shutdown 总线。
    """
    global joints_deg
    # receive_own_messages=False：只收总线上其他节点发的帧，避免把自己发的指令帧也当反馈解析
    bus = can.Bus(interface='socketcan', channel=CAN_CHANNEL, receive_own_messages=False)
    while running:
        # 带 0.5s 超时而非永久阻塞：否则按 q 之后线程要等下一帧才能真正结束
        msg = bus.recv(timeout=0.5)
        if msg is None:
            continue
        d = msg.data[:]
        try:
            # '>i' = 大端 int32：Piper 反馈是高位在前的定长整数，
            # 用有符号解析才能正确表示负角度（关节反方向）
            if msg.arbitration_id == 0x2A5:
                joints_deg[0] = struct.unpack('>i', d[0:4])[0] * 0.001
                joints_deg[1] = struct.unpack('>i', d[4:8])[0] * 0.001
            elif msg.arbitration_id == 0x2A6:
                joints_deg[2] = struct.unpack('>i', d[0:4])[0] * 0.001
                joints_deg[3] = struct.unpack('>i', d[4:8])[0] * 0.001
            elif msg.arbitration_id == 0x2A7:
                joints_deg[4] = struct.unpack('>i', d[0:4])[0] * 0.001
                joints_deg[5] = struct.unpack('>i', d[4:8])[0] * 0.001
        except Exception:
            # 单帧长度异常（短帧/被裁剪的帧）直接丢弃，不能让解码错误杀掉整个仪表盘
            pass
    bus.shutdown()

# ===== 启动线程 =====
# daemon=True：主循环退出后这两个阻塞在 recv 上的线程不会留住进程
threading.Thread(target=pull_cam, args=(CAM0_HOST, CAM0_PORT, 0), daemon=True).start()
threading.Thread(target=pull_cam, args=(CAM1_HOST, CAM1_PORT, 1), daemon=True).start()
threading.Thread(target=pull_can, daemon=True).start()

print("仪表盘已启动，按 q 退出")
print("左: cam0(8899)  右: cam1(8900)  底: 实时关节角度")

# ===== 主循环：拼接显示 =====
while running:
    # 准备两路画面（没收到就用黑帧占位）
    # 必须给一个固定尺寸的数组：np.hstack / np.vstack 要求两侧高度、宽度可对齐，
    # 缺一路时直接用 None 会崩
    f0 = frame0 if frame0 is not None else np.zeros((H, W, 3), np.uint8)
    f1 = frame1 if frame1 is not None else np.zeros((H, W, 3), np.uint8)

    # 拼左右
    combo = np.hstack([f0, f1])

    # 底部黑条 + 关节数值
    bar = np.zeros((110, combo.shape[1], 3), np.uint8)
    j = joints_deg
    txt = f"J1={j[0]:7.2f}  J2={j[1]:7.2f}  J3={j[2]:7.2f}  J4={j[3]:7.2f}  J5={j[4]:7.2f}  J6={j[5]:7.2f}  (deg)"
    cv2.putText(bar, txt, (10, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
    cv2.putText(bar, "Left: cam0(8899)   Right: cam1(8900)   q=quit",
                (10, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1)

    out = np.vstack([combo, bar])
    cv2.imshow("Piper Dashboard", out)

    # waitKey(1) 兼两个作用：驱动 HighGUI 刷新，以及从键盘队列取键；
    # 不调用 waitKey 时 OpenCV 窗口会白屏不刷新
    if cv2.waitKey(1) & 0xFF == ord('q'):
        running = False

cv2.destroyAllWindows()
print("仪表盘已关闭")
