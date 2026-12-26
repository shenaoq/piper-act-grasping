#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live preview window: keep pulling frames from Windows stream and show them.

【用途】
最小化的单路实时预览脚本: 连上 Windows 宿主机的一路推流端口, 持续拉取 JPEG 帧
并显示在窗口里, 同时定期打印累计帧数与实测 fps。用来做最"裸"的链路验证。

【与 cam_view_vm.py 的区别】
1. 只预览一路 (默认 8899 / cam0), 适合只接一只相机或只想看某一路时使用。
2. 使用长连接 (只建一次连接, 之后一直复用它), 因此开销更小、刷新更流畅;
   代价是一旦中途出现半帧或连接被重置, 就无法恢复, 需要重跑脚本。
   这也是它只用于调试、不用于正式采集的原因。

【依赖包】
    pip install opencv-python numpy
必须是带 GUI 的 opencv-python, headless 版本没有 imshow。

【运行命令】
    DISPLAY=:1 python3 preview_stream.py
DISPLAY 必须显式指定: SSH 启动时 shell 没有 X 环境变量, 否则报 cannot open display。

【输入输出】
输入: TCP 连接 192.168.169.1:8899, 协议为 [4 字节大端长度][JPEG 数据] 循环。
输出: 一个 OpenCV 窗口 "D435 live (q=quit)"; 每 30 帧向终端打印一次累计帧数和 fps。

【注意事项】
1. 运行前宿主机必须已启动 cam_stream_server.py, 且防火墙放通该端口。
2. 本脚本没有任何断线重连逻辑, 连接断开后会直接抛 EOFError 退出, 属预期行为。
3. 脚本为单文件顺序执行 (无 main 函数), import 时就会发起连接, 不要作为模块导入。
"""
import socket, struct, sys, time
import numpy as np
import cv2

# 同上: 这里是 Windows 宿主侧地址 (VMware 虚拟网卡的宿主机端), 由推流服务绑定的
# 0.0.0.0 暴露出来。PORT 固定为 cam0 的 8899, 想看另一路把端口改成 8900 即可。
HOST, PORT = "192.168.169.1", 8899

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
# 5 秒超时同时作用于 connect 与后续 recv: 正常情况下 30fps 意味着每 33ms 就有数据,
# 超过 5 秒收不到说明链路已经死了, 及时抛错比无限等待更利于调试。
s.settimeout(5)
s.connect((HOST, PORT))
# flush=True: 输出重定向到文件时默认是块缓冲, 不加就看不到实时日志。
print(f"connected {HOST}:{PORT}", flush=True)

def recv_all(n):
    """从全局连接 s 精确读取 n 个字节。

    参数:
        n: 期望字节数。
    返回:
        bytes, 长度恰为 n。
    异常:
        EOFError: 对端提前关闭连接 (流已断)。
    """
    buf = b""
    # TCP 是字节流, 单次 recv 可能只返回一部分数据; 少读一个字节就会让后续
    # 所有帧的长度头错位, 因此必须循环累积到 n 字节为止。
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            # 这里直接抛异常而不是返回 None: 长连接模式下流断了无法自愈,
            # 快速失败并让 finally 清理资源是唯一合理的选择。
            raise EOFError("stream closed")
        buf += chunk
    return buf

# 用 WINDOW_NORMAL 而不是默认的 AUTOSIZE: 窗口可以自由拉伸, 方便观察细节。
cv2.namedWindow("D435 live (q=quit)", cv2.WINDOW_NORMAL)
count = 0
t0 = time.time()
try:
    while True:
        # 按协议严格顺序读: 先 4 字节长度头, 再按长度读 JPEG 数据, 不能颠倒。
        header = recv_all(4)
        length = struct.unpack(">I", header)[0]
        jpg = recv_all(length)
        # 解码可能失败 (例如数据被截断), 此时 imdecode 返回 None, 必须判空,
        # 否则 imshow 会抛错直接终止预览。
        img = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            count += 1
            # 每 30 帧才打印一次, 避免每帧 print 把终端刷爆、反过来拖慢预览。
            if count % 30 == 0:
                fps = count / (time.time() - t0)
                print(f"frames={count} fps={fps:.1f}", flush=True)
            cv2.imshow("D435 live (q=quit)", img)
        # waitKey 除了读按键, 还负责驱动 HighGUI 的消息循环把图像真正刷到窗口上,
        # 所以每帧都必须调用; 参数 1 表示最多等 1 毫秒。
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break
finally:
    # 放在 finally: 无论是按 q 正常退出、异常断开还是 Ctrl+C, 都要释放 socket
    # 并销毁窗口, 否则端口处于半开状态、窗口残留在桌面上。
    s.close()
    cv2.destroyAllWindows()
    print(f"exit, total frames={count}", flush=True)
