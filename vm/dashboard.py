#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dashboard.py — 双相机画面 + 关节数据实时仪表盘
在 VM 窗口里运行，能看到：
  左: cam0 (8899)   右: cam1 (8900)
  底部黑条: J1~J6 实时角度(度) + 状态
按 q 退出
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
frame0 = None
frame1 = None
joints_deg = [0.0]*6   # 实时关节角度(度)
running = True

# ===== 相机拉流线程 =====
def pull_cam(host, port, idx):
    global frame0, frame1
    while running:
        try:
            s = socket.create_connection((host, port), timeout=3)
            f = s.makefile('rb')
            while running:
                raw_len = f.read(4)
                if len(raw_len) < 4:
                    break
                length = struct.unpack('>I', raw_len)[0]
                data = f.read(length)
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
            time.sleep(1.0)  # 断线重连

# ===== CAN 关节接收线程 =====
def pull_can():
    global joints_deg
    bus = can.Bus(interface='socketcan', channel=CAN_CHANNEL, receive_own_messages=False)
    while running:
        msg = bus.recv(timeout=0.5)
        if msg is None:
            continue
        d = msg.data[:]
        try:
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
            pass
    bus.shutdown()

# ===== 启动线程 =====
threading.Thread(target=pull_cam, args=(CAM0_HOST, CAM0_PORT, 0), daemon=True).start()
threading.Thread(target=pull_cam, args=(CAM1_HOST, CAM1_PORT, 1), daemon=True).start()
threading.Thread(target=pull_can, daemon=True).start()

print("仪表盘已启动，按 q 退出")
print("左: cam0(8899)  右: cam1(8900)  底: 实时关节角度")

# ===== 主循环：拼接显示 =====
while running:
    # 准备两路画面（没收到就用黑帧占位）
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

    if cv2.waitKey(1) & 0xFF == ord('q'):
        running = False

cv2.destroyAllWindows()
print("仪表盘已关闭")
