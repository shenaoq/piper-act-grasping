#!/usr/bin/env python3
"""
持续读取 CAN 关节反馈，写入 /tmp/joints.txt 供 Windows 面板显示
帧定义：0x2A5 = J1+J2, 0x2A6 = J3+J4, 0x2A7 = J5+J6
每帧 2 关节，各 int32 大端，单位 0.001 度

用途
----
VM 里没有图形界面的场景下的「关节数据发布器」：把 CAN 上的关节反馈解析成 6 个角度，
以固定频率落到一个 JSON 文件里，Windows 侧面板脚本只读文件就能显示，
VM 与 Windows 之间不必开 socket。

依赖
----
    pip install python-can
    系统侧需要 socketcan 已起 can0（ip link set can0 up type can bitrate 1000000）

运行命令
--------
    python joints_writer.py

预期输出示例
------------
    终端无持续输出（异常才会追加到 /tmp/joints_err.txt）。
    /tmp/joints.txt 内容示例：
        {"joints": [12.345, -0.678, 45.6, 1.23, -89.0, 0.0], "ts": 1766700000.123}
"""
import can, struct, json, time, os

# 三帧 → 6 关节的下标映射：帧里前 4 字节是第一个关节、后 4 字节是第二个，
# 关节顺序如果和实机对不上，只改这张表即可，其余逻辑不用动
MAPPING = {0x2A5: (0, 1), 0x2A6: (2, 3), 0x2A7: (4, 5)}
OUT = "/tmp/joints.txt"
joints = [0.0] * 6
last_write = 0.0

def main():
    """主循环：读 CAN 帧 → 解析关节角度 → 节流写 /tmp/joints.txt。

    参数:
        无。

    返回:
        None。死循环，靠 Ctrl-C / kill 结束。
    """
    global last_write
    # receive_own_messages=False：只收别的节点发的帧，避免把自己下发的指令帧当反馈
    bus = can.Bus(interface="socketcan", channel="can0", receive_own_messages=False)
    while True:
        try:
            # 0.5s 超时：没有帧时也能定期回到循环顶部，不至于永久挂住无法响应信号
            msg = bus.recv(0.5)
            if msg is None:
                continue
            aid = msg.arbitration_id
            if aid not in MAPPING:
                continue
            i, j = MAPPING[aid]
            d = msg.data
            # 关节反馈帧固定 8 字节；短帧说明总线出错或被裁剪，跳过避免解包异常
            if len(d) < 8:
                continue
            # 大端 int32：反馈值是有符号整数，用 '>i' 才能表示负角度
            v1 = struct.unpack(">i", bytes(d[0:4]))[0]
            v2 = struct.unpack(">i", bytes(d[4:8]))[0]
            # 合理性过滤（±200 度）
            # ±200 度即 ±200000 毫度：Piper 单关节行程远小于此，
            # 超范围基本是解错了帧（比如把速度帧当角度帧），宁可丢弃也不要把脏值写出去
            if abs(v1) < 200000 and abs(v2) < 200000:
                joints[i] = v1 / 1000.0
                joints[j] = v2 / 1000.0
            now = time.time()
            # 0.1s 节流（10Hz）：面板刷新率够用，而 CAN 反馈是 100Hz+，
            # 不节流会变成纯 IO 空转
            if now - last_write > 0.1:
                # 先写临时文件再 os.replace：rename 在同一文件系统内是原子的，
                # 读端要么读到完整的旧内容、要么读到完整的新内容，不会读到半截 JSON
                tmp = OUT + ".tmp"
                with open(tmp, "w") as f:
                    json.dump({"joints": joints, "ts": now}, f)
                os.replace(tmp, OUT)
                last_write = now
        except Exception as e:
            # 异常落盘而不是打印：本脚本常以 nohup 后台跑，stdout 会被丢掉；
            # sleep(1) 防止总线断开时在死循环里疯狂写日志
            with open("/tmp/joints_err.txt", "a") as f:
                f.write(f"{time.time()} {e}\n")
            time.sleep(1)

if __name__ == "__main__":
    main()
