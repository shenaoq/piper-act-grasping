#!/usr/bin/env python3
"""
两路相机实时预览（在 Ubuntu 虚拟机内运行，窗口显示在 VM 桌面）
拉流地址：Windows 宿主机 192.168.169.1 的 8899 / 8900
启动：
    DISPLAY=:1 python3 /home/shenao/cam_view_vm.py
退出：窗口上按 ESC 或 q；也可以 pkill -f cam_view_vm.py

【用途】
在虚拟机内部验证"Windows 推流 -> 虚拟机拉流"这条链路是否通畅, 并把两路画面
显示在 VMware 的 Ubuntu 桌面上, 便于标定和观察相机视角是否被遮挡。

【与 windows/cam_view.py 的区别】
逻辑几乎相同, 仅目标地址与显示环境不同: 本脚本跑在没有真实桌面的虚拟机里,
必须显式指定 DISPLAY; 且画面要经 VMware 的 X 转发显示到 VM 控制台。

【依赖包】
    pip install opencv-python numpy
必须是带 GUI 的 opencv-python (opencv-python-headless 没有 imshow)。

【运行命令】
    DISPLAY=:1 python3 cam_view_vm.py
DISPLAY 必须显式给: 通过 SSH 启动时 shell 里没有继承图形环境的 DISPLAY 变量,
不指定会报 "cannot open display"。

【输入输出】
输入: TCP 连接 192.168.169.1 的 8899 / 8900, 读取 [4 字节大端长度][JPEG] 帧。
输出: 两个 OpenCV 窗口 (cam0 / cam1) 显示在 VM 桌面, 并在终端打印实际预览帧率。

【注意事项】
1. 运行前 Windows 宿主机必须已启动 cam_stream_server.py, 且防火墙放通这两个端口。
2. 直接在 VM 控制台里可以正常运行; 若在 Windows 侧用 X11 转发 (MobaXterm 等),
   窗口会回到 Windows, 延迟会明显变大, 不代表真实采集性能。
3. 预览帧率受"每帧新建一次 TCP 连接"限制, 约 10~15 帧/秒属于正常现象。
"""
import socket, struct, time
import cv2
import numpy as np

# Windows 宿主侧地址 (VMware 虚拟网卡在宿主机上的 IP), 不是网关也不是 VM 自身 IP。
# 因为推流服务绑定了 0.0.0.0, 用这个地址即可从 VM 访问到宿主机的服务。
HOST = "192.168.169.1"
# 端口与 windows/cam_stream_server.py 中的 CAMERAS 一一对应, 两边改动要保持同步。
CAMS = [("cam0", 8899), ("cam1", 8900)]

def recvn(s, n):
    """从 socket 精确读取 n 个字节, 处理 TCP 半包。

    参数:
        s: 已连接的 socket。
        n: 期望字节数。
    返回:
        bytes (长度恰为 n); 连接提前关闭时返回 None。
    """
    buf = b""
    # 一次 recv 不保证拿满: 长度头只差 1 个字节, 后续解析出的帧长就会全错,
    # 所以这里必须循环拼到够数为止。
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            # 空 bytes 表示对端关闭了连接。
            return None
        buf += c
    return buf

def read_one_frame(port, timeout=2.0):
    """新建 TCP 连接并从中读取一帧 JPEG, 解码为 BGR 图像。

    参数:
        port: 目标端口 (8899 / 8900)。
        timeout: 建连与每次 recv 的超时秒数, 默认 2 秒 (预览场景宁可丢帧也不要卡住)。
    返回:
        (H, W, 3) 的 BGR numpy 数组; 任何失败返回 None。
    """
    s = None
    try:
        # 每帧都重新建连、读完就断开。这不是性能最优写法, 但换来"无状态":
        # 一旦某次读到半截数据或连接被重置, 下一轮会自动从干净连接重新开始,
        # 不会像长连接那样错位后所有后续帧都解不出来。
        s = socket.create_connection((HOST, port), timeout=timeout)
        s.settimeout(timeout)
        hdr = recvn(s, 4)
        if not hdr:
            return None
        n = struct.unpack(">I", hdr)[0]
        # 合理性检查: 640x480 的 JPEG 通常 20KB~200KB。读到 0 或超大值说明二进制
        # 已经错位, 丢掉这一帧, 避免用垃圾长度去读取巨量数据。
        if n < 1000 or n > 800000:
            return None
        data = recvn(s, n)
        if not data:
            return None
        # 推流端发的是 BGR (RealSense format_bgr8), 解码后原样显示, 不做通道转换,
        # 否则 OpenCV 窗口里的红蓝色会互换。
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        # 预览是辅助工具, 单帧异常不应中断窗口, 交给上层退化显示旧帧。
        return None
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass

def blank(name):
    """生成一张"无信号"占位图, 在该路相机从未成功出流时显示。

    参数:
        name: 相机名 (cam0 / cam1), 会画到图上便于区分是哪一路没接上。
    返回:
        240x320x3 的黑色底图, 带红色提示文字。
    """
    img = np.zeros((240, 320, 3), np.uint8)
    cv2.putText(img, f"{name} no signal", (25, 120),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
    return img

def main():
    """主循环: 轮流拉取两路画面并显示, 直到按下 ESC 或 q。

    参数:
        无。
    返回:
        无。
    """
    # flush=True 不能省: 输出被重定向到日志文件时 Python 默认走块缓冲,
    # 不加 flush 在 tail 日志时会长时间看不到任何内容。
    print("启动预览窗口（VM 桌面）... ESC 或 q 退出", flush=True)
    # 缓存最近一次成功解码的帧, 网络抖动时用旧帧顶替, 窗口不会闪烁或黑屏,
    # 便于肉眼分辨"偶尔掉帧"与"彻底断流"。
    last = {}
    fps_t0, frames = time.time(), 0

    while True:
        # 两路串行拉取: 单帧耗时只有毫秒级, 串行足够, 也避免多线程争抢 HighGUI。
        for name, port in CAMS:
            img = read_one_frame(port)
            if img is not None:
                last[name] = img
                cv2.imshow(name, img)
            else:
                # 有历史帧就显示历史帧, 没有才显示占位图 (用 get 一行兼顾两种情况)。
                cv2.imshow(name, last.get(name, blank(name)))
            frames += 1

        # waitKey 既是键盘事件读取入口, 也是 HighGUI 刷新窗口消息循环的必要调用,
        # 缺了它窗口不会重绘。参数给 1 毫秒以保证不阻塞拉流。
        key = cv2.waitKey(1) & 0xFF
        if key in (27, ord('q')):
            break

        # 每秒统计一次实际预览帧率, 用于快速判断链路是否明显掉速。
        if time.time() - fps_t0 >= 1.0:
            print(f"预览速率 ≈ {frames/(time.time()-fps_t0):.1f} 帧/秒", flush=True)
            frames, fps_t0 = 0, time.time()

    # 显式销毁窗口, 否则残留的 HighGUI 窗口可能让进程在退出时挂住。
    cv2.destroyAllWindows()
    print("已关闭预览", flush=True)

if __name__ == "__main__":
    main()
