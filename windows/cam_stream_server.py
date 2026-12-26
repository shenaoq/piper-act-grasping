# -*- coding: utf-8 -*-
"""
Windows 端双 RealSense 推流服务器 (RGB-only)
- 相机0 (263122076193) -> TCP :8899
- 相机1 (263022071024) -> TCP :8900
注: 两个 D435 同时插同一 USB 控制器, 深度流带宽不足, 先用 RGB-only
"""
import socket
import threading
import time
import cv2
import numpy as np
import pyrealsense2 as rs

WIDTH, HEIGHT, FPS = 640, 480, 30

CAMERAS = [
    {"serial": "263122076193", "port": 8899, "name": "cam0"},
    {"serial": "263022071024", "port": 8900, "name": "cam1"},
]


def encode_jpeg(img, quality=80):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


def start_camera(cam_cfg):
    serial = cam_cfg["serial"]
    port = cam_cfg["port"]
    name = cam_cfg["name"]

    pipeline = rs.pipeline()
    config = rs.config()
    config.enable_device(serial)
    config.enable_stream(rs.stream.color, WIDTH, HEIGHT, rs.format.bgr8, FPS)
    pipeline.start(config)
    print(f"[{name}] RealSense started, serial={serial}")

    latest = {"color": None, "lock": threading.Lock()}

    def capture_loop():
        while True:
            frames = pipeline.wait_for_frames()
            color = frames.get_color_frame()
            if not color:
                continue
            cimg = np.asanyarray(color.get_data())
            with latest["lock"]:
                latest["color"] = cimg

    def handle_client(conn, addr):
        print(f"[{name}][CONN] client: {addr}")
        try:
            while True:
                with latest["lock"]:
                    c = latest["color"]
                if c is None:
                    time.sleep(0.05)
                    continue
                c_bytes = encode_jpeg(c)
                header = len(c_bytes).to_bytes(4, "big") + c_bytes
                conn.sendall(header)
                time.sleep(1.0 / FPS)
        except (BrokenPipeError, ConnectionResetError):
            print(f"[{name}][CONN] disconnect: {addr}")
        finally:
            conn.close()

    def server_loop():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(5)
        print(f"[{name}][SERVER] listening on 0.0.0.0:{port}")
        while True:
            conn, addr = s.accept()
            threading.Thread(target=handle_client, args=(conn, addr), daemon=True).start()

    threading.Thread(target=capture_loop, daemon=True).start()
    threading.Thread(target=server_loop, daemon=True).start()


if __name__ == "__main__":
    for cam in CAMERAS:
        try:
            start_camera(cam)
        except Exception as e:
            print(f"[{cam['name']}] FAILED to start: {e}")

    print("[MAIN] All cameras started, serving...")
    while True:
        time.sleep(10)
