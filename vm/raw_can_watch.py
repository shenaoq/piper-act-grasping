#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
raw_can_watch.py — 绕过 SDK，直接用 python-can 读总线
目的：确认 0x2A5~0x2A7 关节反馈帧的数值是否随摇臂变化

为什么要绕开 SDK
----------------
piper_sdk 0.7.x 的 GetArmJointMsgs() 有解析 bug：读出来的关节值要么恒定不变、
要么全是 0，但总线上的帧其实一直在更新。要区分「硬件没发数据」和「SDK 解析错」，
唯一的办法是直接抓原始 CAN 帧看十六进制，再用最朴素的解码方式对照。
这个脚本就是那一步：不依赖 piper_sdk，只用 python-can。

依赖
----
    pip install python-can
    系统侧需要 socketcan 已起 can0（ip link set can0 up type can bitrate 1000000）

运行命令
--------
    python raw_can_watch.py

预期输出示例
------------
    监听 0x2A5/0x2A6/0x2A7（关节角度）8 秒...
    ★ 请现在用手缓慢摇主臂的各个关节 ★

    共收到 823 帧关节反馈

    0x2a5: 共 274 帧, 前2帧 vs 最后2帧:
       前: 0c 1a 00 00 3d 15 00 00
       后: 71 1c 00 00 8a 16 00 00
    ...

    === 按 [J1_lo16, J2_lo16, J3_vel, J4_vel?] 格式解码（推测）===
    0x2a5 首int16: 6668 -> 7281  (变了!)

    [结论] 如果数值变了 = 关节数据在总线上，是 SDK 没解析对
"""
import can, time, struct

# receive_own_messages=False：只收机械臂发的帧，不把自己发的指令帧也算进采样
bus = can.Bus(interface='socketcan', channel='can0', receive_own_messages=False)

print("监听 0x2A5/0x2A6/0x2A7（关节角度）8 秒...")
print("★ 请现在用手缓慢摇主臂的各个关节 ★\n")

target = {0x2A5, 0x2A6, 0x2A7}
frames = []
t0 = time.time()
# 收集 8 秒而不是固定帧数：手动摇臂的幅度不可控，用固定时长保证每次采样窗口一致
while time.time() - t0 < 8.0:
    # 0.2s 超时让循环能及时检查结束时间，否则 recv 会一直阻塞到第一帧到来
    msg = bus.recv(timeout=0.2)
    if msg and msg.arbitration_id in target:
        # 只存 (ID, 数据字节)，解码留到后面按几种假设分别尝试
        frames.append((msg.arbitration_id, msg.data[:]))

print(f"共收到 {len(frames)} 帧关节反馈")

# 打印每个 ID 的前 2 帧和最后 2 帧，看数值变化
# 取首尾而非全部打印：800+ 帧全打印没法看，首尾对比就足以判断「值到底有没有动」
for cid in [0x2A5, 0x2A6, 0x2A7]:
    sub = [f for f in frames if f[0] == cid]
    if not sub:
        print(f"\n{hex(cid)}: 无数据")
        continue
    print(f"\n{hex(cid)}: 共 {len(sub)} 帧, 前2帧 vs 最后2帧:")
    for _, d in sub[:2]:
        # hex(' ') 把字节按空格分隔，方便人工按 4 字节一组切分看是哪 2 个关节
        print(f"   前: {d.hex(' ')}")
    for _, d in sub[-2:]:
        print(f"   后: {d.hex(' ')}")

# 按 Piper 常见格式解析 0x2A5/0x2A6/0x2A7: 每帧2个关节，各 int16 大端，单位 0.001 rad
# 这里只用最保守的 '>h'（大端 int16）解第一个 16 位：如果连这么粗的解码都能看出数值变化，
# 就足以证明「数据在总线上、是 SDK 的解析层有问题」，不必先把格式完全搞对
print("\n=== 按 [J1_lo16, J2_lo16, J3_vel, J4_vel?] 格式解码（推测）===")
for cid in [0x2A5, 0x2A6, 0x2A7]:
    sub = [f for f in frames if f[0] == cid]
    # 至少 2 帧才能做首尾对比，单帧没有「变化」这个概念
    if len(sub) >= 2:
        d0 = sub[0][1]; d1 = sub[-1][1]
        v0 = struct.unpack('>h', d0[0:2])[0]
        v1 = struct.unpack('>h', d1[0:2])[0]
        print(f"{hex(cid)} 首int16: {v0} -> {v1}  {'(变了!)' if v0 != v1 else '(不变)'}")

bus.shutdown()
print("\n[结论] 如果数值变了 = 关节数据在总线上，是 SDK 没解析对")
