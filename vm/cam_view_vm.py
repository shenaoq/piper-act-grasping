#!/usr/bin/env python3
"""
两路相机实时预览（在 Ubuntu 虚拟机内运行，窗口显示在 VM 桌面）
拉流地址：Windows 宿主机 192.168.169.1 的 8899 / 8900
启动：
    DISPLAY=:1 python3 /home/shenao/cam_view_vm.py
退出：窗口上按 ESC 或 q；也可以 pkill -f cam_view_vm.py
"""
import socket, struct, time
import cv2
import numpy as np

HOST = "192.168.169.1"
CAMS = [("cam0", 8899), ("cam1", 8900)]

def recvn(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            return None
        buf += c
    return buf

def read_one_frame(port, timeout=2.0):
    s = None
    try:
        s = socket.create_connection((HOST, port), timeout=timeout)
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

def blank(name):
    img = np.zeros((240, 320, 3), np.uint8)
    cv2.putText(img, f"{name} no signal", (25, 120),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
    return img

def main():
    print("启动预览窗口（VM 桌面）... ESC 或 q 退出", flush=True)
    last = {}
    fps_t0, frames = time.time(), 0

    while True:
        for name, port in CAMS:
            img = read_one_frame(port)
            if img is not None:
                last[name] = img
                cv2.imshow(name, img)
            else:
                cv2.imshow(name, last.get(name, blank(name)))
            frames += 1

        key = cv2.waitKey(1) & 0xFF
        if key in (27, ord('q')):
            break

        if time.time() - fps_t0 >= 1.0:
            print(f"预览速率 ≈ {frames/(time.time()-fps_t0):.1f} 帧/秒", flush=True)
            frames, fps_t0 = 0, time.time()

    cv2.destroyAllWindows()
    print("已关闭预览", flush=True)

if __name__ == "__main__":
    main()
