#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live preview window: keep pulling frames from Windows stream and show them."""
import socket, struct, sys, time
import numpy as np
import cv2

HOST, PORT = "192.168.169.1", 8899

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(5)
s.connect((HOST, PORT))
print(f"connected {HOST}:{PORT}", flush=True)

def recv_all(n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise EOFError("stream closed")
        buf += chunk
    return buf

cv2.namedWindow("D435 live (q=quit)", cv2.WINDOW_NORMAL)
count = 0
t0 = time.time()
try:
    while True:
        header = recv_all(4)
        length = struct.unpack(">I", header)[0]
        jpg = recv_all(length)
        img = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            count += 1
            if count % 30 == 0:
                fps = count / (time.time() - t0)
                print(f"frames={count} fps={fps:.1f}", flush=True)
            cv2.imshow("D435 live (q=quit)", img)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break
finally:
    s.close()
    cv2.destroyAllWindows()
    print(f"exit, total frames={count}", flush=True)
