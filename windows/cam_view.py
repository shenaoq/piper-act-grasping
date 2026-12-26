#!/usr/bin/env python3
r"""
两路相机实时预览窗口（Windows 端运行）
用法：
    F:\comda\python.exe F:\TreaProject\Lo-robot\cam_view.py            # 正常预览
    F:\comda\python.exe F:\TreaProject\Lo-robot\cam_view.py --test     # 只测拉帧不弹窗
退出：在窗口上按 ESC 或 q
"""
import socket, struct, sys, time
import cv2
import numpy as np

VM_IP = "192.168.169.1"
CAMS = [("cam0", 8899), ("cam1", 8900)]

def recvn(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            return None
        buf += c
    return buf

def read_one_frame(port, timeout=3.0):
    """新建连接拉一帧 JPEG"""
    s = None
    try:
        s = socket.create_connection((VM_IP, port), timeout=timeout)
        s.settimeout(timeout)
        hdr = recvn(s, 4)
        if not hdr:
            return None
        n = struct.unpack(">I", hdr)[0]
        if n < 1000 or n > 800000:
            return None
        data = recvn(s, n)
        if not data:
            return None
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass

def test_mode():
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
                sizes.append(img.shape)
        dt = time.time() - t0
        print(f"{name} ({port}): 成功 {ok}/10, 失败 {fail}, 耗时 {dt:.2f}s, 约 {ok/dt:.1f} fps")
        if sizes:
            print(f"    分辨率 {sizes[0][1]}x{sizes[0][0]}")

def preview():
    print("打开预览窗口... ESC 或 q 退出")
    fps_t0 = time.time()
    frames = 0
    last = {}
    while True:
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
                    blank = np.zeros((240, 320, 3), np.uint8)
                    cv2.putText(blank, f"{name} no signal", (30, 120),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                    cv2.imshow(name, blank)
            frames += 1

        key = cv2.waitKey(1) & 0xFF
        if key in (27, ord('q')):
            break

        # 每秒打印一次实际帧率
        if time.time() - fps_t0 >= 1.0:
            print(f"预览速率 ≈ {frames/(time.time()-fps_t0):.1f} 帧/秒", end="\r")
            frames = 0
            fps_t0 = time.time()

    cv2.destroyAllWindows()
    print("\n已关闭预览")

if __name__ == "__main__":
    if "--test" in sys.argv:
        test_mode()
    else:
        preview()
