# -*- coding: utf-8 -*-
"""
Windows 端双 RealSense 推流服务器 (RGB-only)
- 相机0 (263122076193) -> TCP :8899
- 相机1 (263022071024) -> TCP :8900
注: 两个 D435 同时插同一 USB 控制器, 深度流带宽不足, 先用 RGB-only

【用途】
在 Windows 宿主机上原生驱动两只 Intel RealSense D435, 把彩色画面编码成 JPEG,
通过 TCP 推送给 VMware 虚拟机内的 lerobot 采集程序 (客户端见 vm/tcp_camera.py)。

【为什么需要这个脚本】
D435 直通进 VMware 后 USB 3.0 链路不稳定 (-EPROTO / -71 错误频发), pipeline 会
随机断流, 采集中途掉帧且无法恢复。宿主机原生的 xHCI 驱动没有这类问题, 因此改成
"宿主机采集 -> TCP 内网推流 -> 虚拟机拉流", 用 TCP 的重传能力替代不可靠的 USB 直通。

【依赖包】
    pip install pyrealsense2 opencv-python numpy
运行前提: Windows 10/11 + Intel RealSense SDK 2.0 驱动 (pyrealsense2 安装包自带)。

【运行命令】
    python cam_stream_server.py
建议用管理员权限的 PowerShell 或计划任务常驻运行; 需在 Windows 防火墙放通
TCP 8899 和 8900 的入站连接, 否则虚拟机侧 connect 会被拒绝。

【输入输出】
输入: 两只 D435 的 color stream, 640x480 @ 30fps, BGR8。
输出: 每个端口一路独立的 TCP 服务, 数据格式为
      [4 字节大端无符号长度][JPEG 数据], 该结构循环发送。

【注意事项】
1. 必须在 Windows 宿主机运行, 这正是规避 USB 直通问题的关键。
2. 相机必须按序列号绑定端口, 不要改成按索引 0/1 枚举 (原因见 CAMERAS 定义处)。
3. 同一 USB 控制器下两只 D435 只开 color 流, 开 depth 会超出带宽直接报错。
4. 本进程需常驻; 虚拟机端断开不会让本进程退出, 会自动重新 accept 新连接。
"""
import socket
import threading
import time
import cv2
import numpy as np
import pyrealsense2 as rs

# 全链路统一的分辨率与帧率。宿主机采集、JPEG 编码、虚拟机解码都按这个常量走,
# 下游 lerobot 的 policy 输入尺寸也依赖它, 改动时需要同步修改虚拟机侧配置。
WIDTH, HEIGHT, FPS = 640, 480, 30

# 相机配置表: 每只相机绑定一个固定的 (序列号, TCP 端口, 日志名)。
# 这里必须用序列号而不是设备索引: 两只 D435 是同型号, 按索引枚举时谁排前面取决于
# USB 枚举顺序, 插拔或重启后顺序会变, 会导致 cam0/cam1 与物理相机错绑, 采集到的
# 两个视角直接互换, ACT 训练数据就全废了。序列号是硬件固化的, 永远指向同一只相机。
CAMERAS = [
    {"serial": "263122076193", "port": 8899, "name": "cam0"},
    {"serial": "263022071024", "port": 8900, "name": "cam1"},
]


def encode_jpeg(img, quality=80):
    """把 BGR 图像编码成 JPEG 字节流。

    参数:
        img: numpy 数组, RealSense color stream 输出的 BGR 图像。
        quality: JPEG 质量, 80 是画质与带宽的折中; 640x480 下约占 30~60KB/帧,
                 千兆内网完全够用, 同时避免低质量块效应影响视觉策略。
    返回:
        JPEG 字节串; 编码失败时返回 b"" 由调用方按空帧处理。
    """
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


def start_camera(cam_cfg):
    """为单只相机启动"采集线程 + TCP 服务线程"。

    参数:
        cam_cfg: CAMERAS 中的一项, 含 serial / port / name 三个键。
    返回:
        无。所有线程均为 daemon, 随主进程一起退出。
    """
    serial = cam_cfg["serial"]
    port = cam_cfg["port"]
    name = cam_cfg["name"]

    pipeline = rs.pipeline()
    config = rs.config()
    # 用序列号精确指定设备: 同一进程要同时打开两只同型号 D435, 不指定就会都抢到
    # 先枚举出来的那台, 表现为第二个 pipeline.start() 直接抛 "device busy"。
    config.enable_device(serial)
    # 只使能 color 流。两只 D435 挂在同一个 USB 控制器上时带宽是共享的, 再叠加
    # depth/infrared 会超出控制器上限, 触发 "Couldn't resolve requests" 或频繁断流。
    config.enable_stream(rs.stream.color, WIDTH, HEIGHT, rs.format.bgr8, FPS)
    pipeline.start(config)
    print(f"[{name}] RealSense started, serial={serial}")

    # 采集线程与网络线程之间的共享槽位。用 dict 而不是 nonlocal 变量, 是因为锁和
    # 数据需要成对管理, 放在同一个容器里不容易漏掉加锁; 且这里存的是"最新一帧"
    # 而不是队列 —— 推流场景允许丢帧, 只保留最新帧可以天然避免延迟越积越大。
    latest = {"color": None, "lock": threading.Lock()}

    def capture_loop():
        """持续从 pipeline 取帧并覆盖 latest。与发送线程分离的原因:
        wait_for_frames() 是阻塞调用, 且 RealSense 内部 frame queue 容量很小, 若和
        socket.sendall 放在同一线程, 一旦网络卡顿 (客户端消费慢 / TCP 窗口满),
        取帧节奏被打断, 帧队列溢出会直接丢帧甚至让 pipeline 报错。
        """
        while True:
            frames = pipeline.wait_for_frames()
            color = frames.get_color_frame()
            # 偶尔会出现 frame 组合不完整的情况, 跳过而不是抛异常,
            # 否则整个采集线程会退出, 该路相机就永久黑屏了。
            if not color:
                continue
            cimg = np.asanyarray(color.get_data())
            with latest["lock"]:
                latest["color"] = cimg

    def handle_client(conn, addr):
        """单个客户端的推流循环: 编码 -> 加长度头 -> sendall。

        参数:
            conn: accept 返回的 socket 连接。
            addr: 客户端地址, 仅用于日志。
        返回:
            无。连接断开后自动关闭 socket。
        """
        print(f"[{name}][CONN] client: {addr}")
        try:
            while True:
                # 只在锁内取引用, 不把耗时的 JPEG 编码放进临界区,
                # 否则会阻塞采集线程写最新帧。
                with latest["lock"]:
                    c = latest["color"]
                # 相机刚启动还没吐出第一帧, 让出 CPU 等一会儿, 避免忙等空转。
                if c is None:
                    time.sleep(0.05)
                    continue
                # 每帧单独编码: 先编码后加头, 因为 TCP 是字节流没有消息边界,
                # 必须靠"长度前缀"让对端知道这一帧到哪里结束。
                c_bytes = encode_jpeg(c)
                header = len(c_bytes).to_bytes(4, "big") + c_bytes
                # 用 sendall 而不是 send: send 可能只发出一部分, 剩下的字节如果丢掉,
                # 对端的长度头就会和数据错位, 之后每一帧都会解不出来。
                conn.sendall(header)
                # 主动限速到 FPS: pipeline 若因重连等原因跑得更快, 会造成不必要的
                # 编码 CPU 占用和网络带宽消耗。
                time.sleep(1.0 / FPS)
        except (BrokenPipeError, ConnectionResetError):
            # 客户端 (虚拟机侧) 关闭窗口或重启时会走到这里, 属于正常断开, 不当作错误。
            print(f"[{name}][CONN] disconnect: {addr}")
        finally:
            # 无论正常还是异常退出都要释放连接, 否则会残留 fd 泄漏。
            conn.close()

    def server_loop():
        """监听端口并为每个新连接开一个独立的推流线程。

        多连接是必要的: 虚拟机侧除了 lerobot 采集, 往往还同时开着预览窗口
        (cam_view_vm.py / preview_stream.py), 两路都要能同时收到画面。
        """
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # SO_REUSEADDR: 进程重启时上一次的连接还处于 TIME_WAIT, 不设这个选项
        # bind 会报 "Address already in use", 导致服务起不来。
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # 绑定 0.0.0.0 而不是具体网卡地址: VMware 虚拟网卡地址可能变化,
        # 绑 0.0.0.0 才能让 192.168.169.1 这个宿主侧地址自动可用。
        s.bind(("0.0.0.0", port))
        s.listen(5)
        print(f"[{name}][SERVER] listening on 0.0.0.0:{port}")
        while True:
            conn, addr = s.accept()
            # 每个客户端一个线程, 保证一个客户端卡住 (比如长时间不读数据) 时
            # 不会阻塞其他客户端的推流。
            threading.Thread(target=handle_client, args=(conn, addr), daemon=True).start()

    threading.Thread(target=capture_loop, daemon=True).start()
    threading.Thread(target=server_loop, daemon=True).start()


if __name__ == "__main__":
    # 逐台启动并单独捕获异常: 某一只相机被占用或被拔掉时, 不能让另一只也跟着起不来,
    # 否则双视角采集会整体不可用。
    for cam in CAMERAS:
        try:
            start_camera(cam)
        except Exception as e:
            print(f"[{cam['name']}] FAILED to start: {e}")

    print("[MAIN] All cameras started, serving...")
    # 主线程必须保持存活: 上面全部是 daemon 线程, 主线程一旦结束进程就退出了。
    # 用长时间 sleep 而不是 busy loop, 避免空占一个 CPU 核心。
    while True:
        time.sleep(10)
