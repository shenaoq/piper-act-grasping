#!/usr/bin/env python3
r"""
两路相机实时预览窗口（Windows 端运行）
用法：
    F:\comda\python.exe F:\TreaProject\Lo-robot\cam_view.py            # 正常预览
    F:\comda\python.exe F:\TreaProject\Lo-robot\cam_view.py --test     # 只测拉帧不弹窗
退出：在窗口上按 ESC 或 q

【用途】
在 Windows 宿主机本地自查推流链路是否正常: 连上本机 cam_stream_server.py 的两个
端口, 各拉一路 MJPEG 画面显示出来。它不参与训练, 只用于调试和连通性验证。

【依赖包】
    pip install opencv-python numpy
必须使用带 GUI 支持的 opencv-python (不是 opencv-python-headless), 否则 imshow
会直接报 "The function is not implemented"。

【运行命令】
    python cam_view.py           # 打开两个窗口实时预览
    python cam_view.py --test    # 无窗口模式, 只统计成功率和实际帧率

【输入输出】
输入: TCP 连接 Windows 本机 (VM_IP:8899 / 8900), 读取 [4 字节大端长度][JPEG] 帧。
输出: 两个 OpenCV 窗口 (分别命名 cam0 / cam1); --test 模式下只打印成功率与 fps。

【注意事项】
1. 运行前必须先启动 cam_stream_server.py, 否则 --test 模式会全部失败。
2. 退出方式是在任意窗口按 ESC 或 q; 直接关掉窗口不会退出, 需要按键。
3. 预览窗口每轮都是"新建连接只读一帧", 因此刷新率受 TCP 建连开销限制,
   实际显示约 10~15 帧/秒, 并不代表推流端只有这么低的帧率。
"""
import socket, struct, sys, time
import cv2
import numpy as np

# 注意变量名虽叫 VM_IP, 但这里存的其实是 VMware 虚拟网卡在 Windows 宿主侧的地址。
# 推流服务绑的是 0.0.0.0, 所以宿主机用这个地址也能连上自己, 无需特殊处理。
# 之所以不写 127.0.0.1: 这样同一份脚本改成虚拟机版只需改几行, 且能顺带验证
# 虚拟网卡本身是否可用。
VM_IP = "192.168.169.1"
# 端口与 cam_stream_server.py 中的 CAMERAS 一一对应, 改端口需要两边同步。
CAMS = [("cam0", 8899), ("cam1", 8900)]

def recvn(s, n):
    """从 socket 精确读取 n 个字节。

    参数:
        s: 已连接的 socket。
        n: 期望读取的字节数。
    返回:
        bytes (长度恰好为 n); 连接提前断开时返回 None。
    """
    buf = b""
    # TCP 是字节流, recv 可能只返回部分数据 (内核缓冲区不足 / 网络分片),
    # 因此必须循环累积到凑够 n 字节, 否则解析长度头会读到半截数据。
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            # 收到空 bytes 说明对端已关闭连接, 无法继续读取。
            return None
        buf += c
    return buf

def read_one_frame(port, timeout=3.0):
    """新建连接拉一帧 JPEG"""
    s = None
    try:
        # 每次都重新建立连接、读一帧就断开。这样做看起来低效, 但换来的是"无状态":
        # 一旦中途出现半帧或连接被重置, 下个循环会自动从干净的连接重新开始,
        # 不会像长连接那样二进制错位后导致后续所有帧都解不出来。
        s = socket.create_connection((VM_IP, port), timeout=timeout)
        s.settimeout(timeout)
        hdr = recvn(s, 4)
        if not hdr:
            return None
        n = struct.unpack(">I", hdr)[0]
        # 长度合法性校验: 640x480 的 JPEG 一般在 20KB~200KB。出现 0 或超大值说明
        # 已经读到错位的垃圾数据, 直接丢弃这一帧, 避免后面去申请巨大的内存。
        if n < 1000 or n > 800000:
            return None
        data = recvn(s, n)
        if not data:
            return None
        # 服务器推的是 BGR (RealSense format_bgr8), 这里按原样解码不做颜色转换。
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        # 预览属于辅助功能, 单帧失败不应该中断预览窗口, 统一返回 None 由上层降级显示。
        return None
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass

def test_mode():
    """无窗口连通性自测: 对每路相机连续拉 10 帧, 统计成功率、耗时和实际 fps。

    参数:
        无。
    返回:
        无, 结果直接打印到 stdout。用于快速判断是推流端的问题还是显示端的问题。
    """
    for name, port in CAMS:
        ok, fail = 0, 0
        sizes = []
        t0 = time.time()
        for _ in range(10):
            img = read_one_frame(port)
            if img is None:
                fail += 1
            else:
                ok += 1
                # 记录分辨率, 用于确认推流端配置是否与预期一致 (应为 640x480)。
                sizes.append(img.shape)
        dt = time.time() - t0
        print(f"{name} ({port}): 成功 {ok}/10, 失败 {fail}, 耗时 {dt:.2f}s, 约 {ok/dt:.1f} fps")
        if sizes:
            print(f"    分辨率 {sizes[0][1]}x{sizes[0][0]}")

def preview():
    """打开两个窗口循环显示两路相机画面, 直到按下 ESC 或 q。

    参数:
        无。
    返回:
        无。
    """
    print("打开预览窗口... ESC 或 q 退出")
    fps_t0 = time.time()
    frames = 0
    # 缓存上一次成功解码的帧。网络偶发抖动时用旧帧顶上, 窗口不会一闪一闪甚至黑掉,
    # 便于用肉眼判断是"偶尔掉帧"还是"彻底断流"。
    last = {}
    while True:
        # 两路串行拉取而不是并发: 单帧耗时只有毫秒级, 串行足够, 且避免多线程
        # 同时操作 OpenCV 窗口带来的复杂度。
        for name, port in CAMS:
            img = read_one_frame(port, timeout=2.0)
            if img is not None:
                last[name] = img
                cv2.imshow(name, img)
            else:
                if name in last:
                    # 短暂失败时显示上一帧，避免窗口闪烁
                    cv2.imshow(name, last[name])
                else:
                    # 从未成功过该路画面 (例如服务器没启动), 画一张红字提示图,
                    # 比留一个空白窗口更容易看出是哪一路没接上。
                    blank = np.zeros((240, 320, 3), np.uint8)
                    cv2.putText(blank, f"{name} no signal", (30, 120),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                    cv2.imshow(name, blank)
            frames += 1

        # waitKey 同时承担两个职责: 读取键盘事件, 驱动 HighGUI 的消息循环把图像
        # 真正刷到窗口上。不调用它窗口会卡住不更新, 所以参数给 1 毫秒而非 0。
        key = cv2.waitKey(1) & 0xFF
        if key in (27, ord('q')):
            break

        # 每秒打印一次实际帧率
        # 用 \r 原地刷新, 避免刷屏把终端日志冲掉。
        if time.time() - fps_t0 >= 1.0:
            print(f"预览速率 ≈ {frames/(time.time()-fps_t0):.1f} 帧/秒", end="\r")
            frames = 0
            fps_t0 = time.time()

    # 显式销毁窗口, 否则残留的 HighGUI 窗口会让进程在退出时卡住。
    cv2.destroyAllWindows()
    print("\n已关闭预览")

if __name__ == "__main__":
    # 用 --test 而不是 argparse: 这只是个临时调试脚本, 无需完整参数解析。
    if "--test" in sys.argv:
        test_mode()
    else:
        preview()
