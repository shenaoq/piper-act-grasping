# -*- coding: utf-8 -*-
"""TcpCamera: read MJPEG-over-TCP stream from a Windows-side server (cam_one.py).

Protocol (per cam_one.py): [4-byte BE length][JPEG bytes], repeating.
This mirrors the interface of OpenCVCamera so lerobot can use it transparently.

【用途】
在 Ubuntu 虚拟机内把 Windows 宿主机推过来的 MJPEG 流包装成一个"相机对象", 供
lerobot 的数据采集脚本 (record / teleoperate) 像使用普通 USB 相机一样调用。

【为什么需要它】
RealSense D435 通过 VMware USB 直通给虚拟机时, USB 3.0 链路不稳定 (-EPROTO / -71),
pipeline 会随机断流, 采集直接失败。改由 Windows 宿主机采集并走 TCP 内网推流后,
虚拟机侧只剩一个普通的 TCP 客户端, 对硬件没有任何依赖, 也不会再受 USB 直通影响。

【依赖包】
    pip install opencv-python numpy
另外需要能 import lerobot (本文件依赖它的 configs / utils / 异常类型), 因此要在
lerobot 的 Python 环境里运行, 或者把 lerobot 源码目录加入 PYTHONPATH。

【运行命令】
本文件不是可执行脚本, 由 lerobot 侧构造使用, 例如:
    cfg = TcpCameraConfig(host="192.168.169.1", port=8899, fps=30, width=640, height=480)
    cam = TcpCamera(cfg)
    cam.connect()
    frame = cam.read()          # 或 cam.async_read()
    cam.disconnect()

【输入输出】
输入: 来自 host:port 的 TCP 字节流, 每帧格式 [4 字节大端长度][JPEG 数据]。
输出: read() / async_read() 返回 (H, W, 3) 的 numpy 数组; color_mode == "rgb" 时为
      RGB 通道序, 否则为 OpenCV 默认的 BGR 通道序。

【注意事项】
1. 本类的接口是与 OpenCVCamera 对齐的"鸭子类型"实现, 不继承任何基类。修改方法名
   或 logs 键名会导致 lerobot 侧静默出错, 不要随意重命名。
2. read() 会做分辨率一致性校验, 若推流端口改了分辨率会直接抛 OSError。
3. connect() 之后必须先成功收到一帧才算连接成功, 纯粹的 TCP 建连不代表链路可用。
"""

import socket
import struct
import threading
import time

import cv2
import numpy as np

from lerobot.common.robot_devices.cameras.configs import TcpCameraConfig
from lerobot.common.robot_devices.utils import (
    RobotDeviceAlreadyConnectedError,
    RobotDeviceNotConnectedError,
)
from lerobot.common.utils.utils import capture_timestamp_utc


def _recv_all(conn: socket.socket, n: int) -> bytes | None:
    """从 socket 精确读取 n 个字节 (处理 TCP 粘包/半包)。

    参数:
        conn: 已连接的 socket。
        n: 期望读取的字节数。
    返回:
        bytes, 长度恰好为 n; 连接断开或读取出错时返回 None。
    """
    buf = b""
    # TCP 不保证一次 recv 就能拿到完整数据: 内核缓冲区大小、网络分片都会导致
    # 只收到一部分, 所以必须循环累积。少读一个字节, 后面所有帧都会错位。
    while len(buf) < n:
        try:
            chunk = conn.recv(n - len(buf))
        except OSError:
            # 包括 socket.timeout 和连接被重置, 统一视为链路失效。
            return None
        if not chunk:
            # 返回空 bytes 表示对端已正常关闭连接。
            return None
        buf += chunk
    return buf


class TcpCamera:
    """
    Network camera client that pulls MJPEG frames from a TCP server.

    Example:
        from lerobot.common.robot_devices.cameras.configs import TcpCameraConfig
        from lerobot.common.robot_devices.cameras.tcp import TcpCamera

        cfg = TcpCameraConfig(host="192.168.169.1", port=8899, fps=30, width=640, height=480)
        cam = TcpCamera(cfg)
        cam.connect()
        img = cam.read()  # returns (H, W, 3) RGB ndarray
        cam.disconnect()

    中文说明:
    与 lerobot 的 OpenCVCamera 保持完全一致的对外接口 (connect / read /
    async_read / disconnect / logs), 这样在 robot 配置里把它当成普通相机替换即可,
    上层采集、时间戳对齐、视频写入逻辑都不用改动。

    注意示例注释里写的 RGB 只是简写: 实际通道序由 config.color_mode 决定,
    color_mode="rgb" 时返回 RGB, 其它情况返回 BGR。
    """

    def __init__(self, config: TcpCameraConfig):
        """保存配置并初始化内部状态, 此处不建立任何网络连接。

        参数:
            config: TcpCameraConfig, 至少包含 host / port; fps / width / height
                    / color_mode 缺省时按推流端约定 (30fps, 640x480) 兜底。
        返回:
            无。
        """
        self.config = config
        self.host = config.host
        self.port = config.port
        # 推流端固定 30fps, 这里给默认值是为了兼容配置里没写 fps 的情况,
        # 它同时用于 async_read 的等待步长和超时阈值计算。
        self.fps = config.fps or 30
        # 宽高先按推流端约定填默认值, connect() 收到第一帧后会被真实尺寸覆盖。
        self.width = config.width or 640
        self.height = config.height or 480
        self.color_mode = config.color_mode
        self.channels = 3

        # 用 "tcp://host:port" 作为标识, 便于日志和报错定位到具体是哪一路相机。
        self.camera_index = f"tcp://{self.host}:{self.port}"
        self.is_connected = False
        self.sock: socket.socket | None = None
        self.color_image: np.ndarray | None = None
        # 必须预先创建并填好键, 不能等第一次 read() 才赋值: lerobot 的采集循环
        # 在读帧之外也会直接访问 cam.logs["timestamp_utc"] 做时间对齐,
        # 只要有一次读到空字典就会抛 KeyError 让整个采集崩溃。
        self.logs: dict = {}

        # async read loop state
        # 异步读的后台线程与其停止信号; 只有用到 async_read 时才会被创建。
        self.thread: threading.Thread | None = None
        self.stop_event: threading.Event | None = None

    def connect(self):
        """建立 TCP 连接, 并通过成功读到第一帧来确认链路真的可用。

        参数:
            无。
        返回:
            无。
        异常:
            RobotDeviceAlreadyConnectedError: 重复 connect。
            OSError: 建连失败或超时内没有收到任何一帧。
        """
        if self.is_connected:
            raise RobotDeviceAlreadyConnectedError(
                f"TcpCamera({self.camera_index}) already connected."
            )
        # Open socket; the server pushes frames continuously after accept.
        # 服务端 accept 后就会主动推流, 客户端不需要发送任何请求报文。
        # 5 秒是建连超时 (宿主机防火墙拦截时会在此抛错, 便于快速定位问题)。
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        # 建连后放宽到 10 秒: 30fps 下正常 33ms 就该有数据, 留这么大余量是为了容忍
        # 宿主机侧相机短暂重连造成的空窗, 又不至于真的断流时永久卡死。
        self.sock.settimeout(10)
        # Pull one frame to validate the stream
        # 先读一帧的意义不只是"验活": 还要从真实帧反推分辨率, 因为推流端的分辨率
        # 由 cam_stream_server.py 决定, 配置里写的值可能与实际不一致。
        img = self._read_one()
        if img is None:
            # 拉不到帧就立刻回滚连接状态, 避免留下一个"已连接但不可用"的半死对象,
            # 否则上层会误以为相机正常, 直到采集中途才报错。
            self.sock.close()
            self.sock = None
            raise OSError(f"TcpCamera({self.camera_index}): no frame received within timeout.")
        h, w, _ = img.shape
        self.height = h
        self.width = w
        # Initialize color_image in BGR; also pre-fill logs so consumers don't KeyError
        # logs 在此处就填上 0.0, 保证"connect 成功但还没 read 过"的窗口期内,
        # 任何读取 logs 的上层代码都能拿到合法数值而不是抛 KeyError。
        self.logs["delta_timestamp_s"] = 0.0
        self.logs["timestamp_utc"] = 0.0
        self.color_image = img
        self.is_connected = True
        print(f"[TcpCamera] connected {self.camera_index} ({w}x{h} @ {self.fps}fps)")

    def _read_one(self) -> np.ndarray | None:
        """Read exactly one JPEG frame off the socket, return BGR ndarray.

        中文说明: 按协议读 "4 字节大端长度 + JPEG 数据", 解码成 BGR 图像。
        参数: 无 (使用 self.sock)。
        返回: (H, W, 3) 的 BGR numpy 数组; 任何一步失败返回 None。
        """
        if self.sock is None:
            return None
        hdr = _recv_all(self.sock, 4)
        if hdr is None:
            return None
        (ln,) = struct.unpack(">I", hdr)
        # 长度合法性保护: 正常情况下 640x480 JPEG 只有几十 KB, 50MB 的上限用来
        # 拦住"二进制已错位"时读到的天文数字, 否则会一次性申请巨大内存拖垮虚拟机。
        if ln <= 0 or ln > 50 * 1024 * 1024:
            return None
        jpg = _recv_all(self.sock, ln)
        if jpg is None:
            return None
        # 这里不做颜色转换: 服务端推的就是 BGR (RealSense format_bgr8),
        # 转换逻辑统一放在 read() 里按 color_mode 处理, 便于异步读复用本函数。
        return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)

    def read(self, temporary_color_mode: str | None = None) -> np.ndarray:
        """同步读取一帧: 阻塞直到从 socket 收到完整的一帧。

        参数:
            temporary_color_mode: 临时指定本次的通道序 ("rgb" / "bgr"), 传 None 时
                                  使用 config.color_mode。
        返回:
            (H, W, 3) 的 numpy 数组。
        异常:
            RobotDeviceNotConnectedError: 未 connect。
            OSError: 流中断或收到的分辨率与预期不符。
        """
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                f"TcpCamera({self.camera_index}) not connected."
            )
        # 计时起点放在读帧之前, 因此 delta_timestamp_s 反映的是"获取这一帧的耗时",
        # lerobot 用它来估计帧龄, 参与时间戳对齐。
        start = time.perf_counter()
        bgr = self._read_one()
        if bgr is None:
            # 同步接口不做自动重连: 静默重连会让上层拿到"看起来正常但其实跨了空窗"
            # 的时间戳, 直接抛错交给采集脚本决定是否重启更安全。
            raise OSError(f"TcpCamera({self.camera_index}): stream broken.")

        requested = self.color_mode if temporary_color_mode is None else temporary_color_mode
        # 只在需要 RGB 时才做一次 cvtColor, 避免每帧白付一次全图遍历的开销。
        if requested == "rgb":
            bgr = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

        h, w, _ = bgr.shape
        # 尺寸必须恒定: policy 的输入张量形状是固定的, 若中途尺寸变化而这里放行,
        # 错误会在训练/推理更深的环节才爆出来, 很难定位到是相机这一侧的问题。
        if h != self.height or w != self.width:
            raise OSError(
                f"TcpCamera({self.camera_index}): got {w}x{h}, expected {self.width}x{self.height}."
            )
        self.logs["delta_timestamp_s"] = time.perf_counter() - start
        self.logs["timestamp_utc"] = capture_timestamp_utc()
        self.color_image = bgr
        return bgr

    def read_loop(self):
        """后台线程主体: 不断调用 read() 刷新 self.color_image, 供 async_read 取用。

        参数:
            无 (读取 self.stop_event / self.color_image)。
        返回:
            无。stop_event 被 set 后线程退出。
        """
        while not self.stop_event.is_set():
            try:
                self.color_image = self.read()
            except Exception as e:
                # 后台线程里必须自己兜住异常: 否则一次偶发断流就会让线程悄无声息地
                # 退出, async_read 之后会一直返回旧帧或超时, 极难排查。
                print(f"[TcpCamera] read loop err: {e}")
                # 短暂退避, 避免链路已死时在异常路径上空转吃满 CPU。
                time.sleep(0.1)

    def async_read(self):
        """异步读取: 返回后台线程维护的最新一帧, 拿不到就一直等到超时。

        参数:
            无。
        返回:
            (H, W, 3) 的 numpy 数组 (最近一次成功读到的帧)。
        异常:
            RobotDeviceNotConnectedError: 未 connect。
            TimeoutError: 等待约 2 秒仍没有可用帧。
        """
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                f"TcpCamera({self.camera_index}) not connected."
            )
        # 惰性启动读线程: 只有真正用到异步接口时才创建, 只用同步 read() 的场景
        # 不会多出一条常驻线程去抢同一个 socket。
        if self.thread is None:
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self.read_loop, daemon=True)
            self.thread.start()

        # 首次调用时 color_image 已由 connect() 填过, 因此这里能立刻返回, 不会白等。
        num_tries = 0
        while True:
            if self.color_image is not None:
                return self.color_image
            # 按帧间隔轮询而不是用 Condition 等待: 轮询实现简单, 且 1/fps 的粒度
            # 与相机出帧节奏一致, 足够及时。
            time.sleep(1 / self.fps)
            num_tries += 1
            # 约 2 秒 (fps*2 次) 还拿不到帧, 说明后台线程已无法出流, 抛错让上层
            # 及时感知; 无上限地等下去会让采集脚本彻底僵死且没有任何提示。
            if num_tries > self.fps * 2:
                raise TimeoutError(f"TcpCamera({self.camera_index}) async_read timeout.")

    def disconnect(self):
        """停止后台读线程并关闭 socket; 未连接时直接返回 (幂等)。

        参数:
            无。
        返回:
            无。
        """
        if not self.is_connected:
            return
        if self.thread is not None:
            self.stop_event.set()
            # join 给 2 秒上限: 读线程可能正阻塞在 recv 上, 不能无限等; 超时后
            # 继续往下走, 关闭 socket 会让阻塞的 recv 抛错从而自然结束。
            self.thread.join(timeout=2)
            self.thread = None
            self.stop_event = None
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        self.is_connected = False

    def __del__(self):
        """对象被回收时兜底断开连接, 防止异常路径下 fd 泄漏。

        用 getattr 取属性: 如果 __init__ 中途就抛异常, 部分属性可能尚未创建,
        直接访问 self.is_connected 会在解释器退出阶段再抛一次异常。
        """
        if getattr(self, "is_connected", False):
            self.disconnect()
