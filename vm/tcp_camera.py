# -*- coding: utf-8 -*-
"""TcpCamera: read MJPEG-over-TCP stream from a Windows-side server (cam_one.py).

Protocol (per cam_one.py): [4-byte BE length][JPEG bytes], repeating.
This mirrors the interface of OpenCVCamera so lerobot can use it transparently.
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
    buf = b""
    while len(buf) < n:
        try:
            chunk = conn.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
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
    """

    def __init__(self, config: TcpCameraConfig):
        self.config = config
        self.host = config.host
        self.port = config.port
        self.fps = config.fps or 30
        self.width = config.width or 640
        self.height = config.height or 480
        self.color_mode = config.color_mode
        self.channels = 3

        self.camera_index = f"tcp://{self.host}:{self.port}"
        self.is_connected = False
        self.sock: socket.socket | None = None
        self.color_image: np.ndarray | None = None
        self.logs: dict = {}

        # async read loop state
        self.thread: threading.Thread | None = None
        self.stop_event: threading.Event | None = None

    def connect(self):
        if self.is_connected:
            raise RobotDeviceAlreadyConnectedError(
                f"TcpCamera({self.camera_index}) already connected."
            )
        # Open socket; the server pushes frames continuously after accept.
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.settimeout(10)
        # Pull one frame to validate the stream
        img = self._read_one()
        if img is None:
            self.sock.close()
            self.sock = None
            raise OSError(f"TcpCamera({self.camera_index}): no frame received within timeout.")
        h, w, _ = img.shape
        self.height = h
        self.width = w
        # Initialize color_image in BGR; also pre-fill logs so consumers don't KeyError
        self.logs["delta_timestamp_s"] = 0.0
        self.logs["timestamp_utc"] = 0.0
        self.color_image = img
        self.is_connected = True
        print(f"[TcpCamera] connected {self.camera_index} ({w}x{h} @ {self.fps}fps)")

    def _read_one(self) -> np.ndarray | None:
        """Read exactly one JPEG frame off the socket, return BGR ndarray."""
        if self.sock is None:
            return None
        hdr = _recv_all(self.sock, 4)
        if hdr is None:
            return None
        (ln,) = struct.unpack(">I", hdr)
        if ln <= 0 or ln > 50 * 1024 * 1024:
            return None
        jpg = _recv_all(self.sock, ln)
        if jpg is None:
            return None
        return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)

    def read(self, temporary_color_mode: str | None = None) -> np.ndarray:
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                f"TcpCamera({self.camera_index}) not connected."
            )
        start = time.perf_counter()
        bgr = self._read_one()
        if bgr is None:
            raise OSError(f"TcpCamera({self.camera_index}): stream broken.")

        requested = self.color_mode if temporary_color_mode is None else temporary_color_mode
        if requested == "rgb":
            bgr = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

        h, w, _ = bgr.shape
        if h != self.height or w != self.width:
            raise OSError(
                f"TcpCamera({self.camera_index}): got {w}x{h}, expected {self.width}x{self.height}."
            )
        self.logs["delta_timestamp_s"] = time.perf_counter() - start
        self.logs["timestamp_utc"] = capture_timestamp_utc()
        self.color_image = bgr
        return bgr

    def read_loop(self):
        while not self.stop_event.is_set():
            try:
                self.color_image = self.read()
            except Exception as e:
                print(f"[TcpCamera] read loop err: {e}")
                time.sleep(0.1)

    def async_read(self):
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                f"TcpCamera({self.camera_index}) not connected."
            )
        if self.thread is None:
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self.read_loop, daemon=True)
            self.thread.start()

        num_tries = 0
        while True:
            if self.color_image is not None:
                return self.color_image
            time.sleep(1 / self.fps)
            num_tries += 1
            if num_tries > self.fps * 2:
                raise TimeoutError(f"TcpCamera({self.camera_index}) async_read timeout.")

    def disconnect(self):
        if not self.is_connected:
            return
        if self.thread is not None:
            self.stop_event.set()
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
        if getattr(self, "is_connected", False):
            self.disconnect()
