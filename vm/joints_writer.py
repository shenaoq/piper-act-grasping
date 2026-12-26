#!/usr/bin/env python3
"""
持续读取 CAN 关节反馈，写入 /tmp/joints.txt 供 Windows 面板显示
帧定义：0x2A5 = J1+J2, 0x2A6 = J3+J4, 0x2A7 = J5+J6
每帧 2 关节，各 int32 大端，单位 0.001 度
"""
import can, struct, json, time, os

MAPPING = {0x2A5: (0, 1), 0x2A6: (2, 3), 0x2A7: (4, 5)}
OUT = "/tmp/joints.txt"
joints = [0.0] * 6
last_write = 0.0

def main():
    global last_write
    bus = can.Bus(interface="socketcan", channel="can0", receive_own_messages=False)
    while True:
        try:
            msg = bus.recv(0.5)
            if msg is None:
                continue
            aid = msg.arbitration_id
            if aid not in MAPPING:
                continue
            i, j = MAPPING[aid]
            d = msg.data
            if len(d) < 8:
                continue
            v1 = struct.unpack(">i", bytes(d[0:4]))[0]
            v2 = struct.unpack(">i", bytes(d[4:8]))[0]
            # 合理性过滤（±200 度）
            if abs(v1) < 200000 and abs(v2) < 200000:
                joints[i] = v1 / 1000.0
                joints[j] = v2 / 1000.0
            now = time.time()
            if now - last_write > 0.1:
                tmp = OUT + ".tmp"
                with open(tmp, "w") as f:
                    json.dump({"joints": joints, "ts": now}, f)
                os.replace(tmp, OUT)
                last_write = now
        except Exception as e:
            with open("/tmp/joints_err.txt", "a") as f:
                f.write(f"{time.time()} {e}\n")
            time.sleep(1)

if __name__ == "__main__":
    main()
