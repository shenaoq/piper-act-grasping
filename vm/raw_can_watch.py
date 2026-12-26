#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
raw_can_watch.py — 绕过 SDK，直接用 python-can 读总线
目的：确认 0x2A5~0x2A7 关节反馈帧的数值是否随摇臂变化
"""
import can, time, struct

bus = can.Bus(interface='socketcan', channel='can0', receive_own_messages=False)

print("监听 0x2A5/0x2A6/0x2A7（关节角度）8 秒...")
print("★ 请现在用手缓慢摇主臂的各个关节 ★\n")

target = {0x2A5, 0x2A6, 0x2A7}
frames = []
t0 = time.time()
while time.time() - t0 < 8.0:
    msg = bus.recv(timeout=0.2)
    if msg and msg.arbitration_id in target:
        frames.append((msg.arbitration_id, msg.data[:]))

print(f"共收到 {len(frames)} 帧关节反馈")

# 打印每个 ID 的前 2 帧和最后 2 帧，看数值变化
for cid in [0x2A5, 0x2A6, 0x2A7]:
    sub = [f for f in frames if f[0] == cid]
    if not sub:
        print(f"\n{hex(cid)}: 无数据")
        continue
    print(f"\n{hex(cid)}: 共 {len(sub)} 帧, 前2帧 vs 最后2帧:")
    for _, d in sub[:2]:
        print(f"   前: {d.hex(' ')}")
    for _, d in sub[-2:]:
        print(f"   后: {d.hex(' ')}")

# 按 Piper 常见格式解析 0x2A5/0x2A6/0x2A7: 每帧2个关节，各 int16 大端，单位 0.001 rad
print("\n=== 按 [J1_lo16, J2_lo16, J3_vel, J4_vel?] 格式解码（推测）===")
for cid in [0x2A5, 0x2A6, 0x2A7]:
    sub = [f for f in frames if f[0] == cid]
    if len(sub) >= 2:
        d0 = sub[0][1]; d1 = sub[-1][1]
        v0 = struct.unpack('>h', d0[0:2])[0]
        v1 = struct.unpack('>h', d1[0:2])[0]
        print(f"{hex(cid)} 首int16: {v0} -> {v1}  {'(变了!)' if v0 != v1 else '(不变)'}")

bus.shutdown()
print("\n[结论] 如果数值变了 = 关节数据在总线上，是 SDK 没解析对")
