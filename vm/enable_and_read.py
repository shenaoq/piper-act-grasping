#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
enable_and_read.py — 使能机械臂并读关节数据

警告：使能后机械臂会进入力矩控制状态，请扶住机械臂！

用途
----
机械臂上电后默认是「失能（卸力）」状态，关节可以随便拖动但不会发力矩。
本脚本做三件事的一次性排查：
    1. 使能前读 enable_list，确认 7 个电机是否已经被别处使能
    2. 调 EnablePiper() 下发使能指令，再看 enable_list 是否全部变 1
    3. 连续读 GetArmJointMsgs() / GetArmJointCtrl()，摇主臂看数值是否变化

注意：这一步用的是 piper_sdk 0.7.x，它的 GetArmJointMsgs() 有已知解析 bug，
若第 [4] 步数值恒定不变，请改用 raw_can_watch.py 直接看原始 CAN 帧。

依赖
----
    pip install piper_sdk
    系统侧需要 socketcan 已起 can0（ip link set can0 up type can bitrate 1000000）

运行命令
--------
    python enable_and_read.py

预期输出示例
------------
    ============================================================
    Enable Piper arm and read joints
    ============================================================

    [1] 使能前状态:
        enable_list = [0, 0, 0, 0, 0, 0, 0]

    [2] 调用 EnablePiper() ...
        EnablePiper 已发送 (0x471, motor 7, 0x02)

    [3] 使能后 enable_list:
        enable_list = [1, 1, 1, 1, 1, 1, 1]

    [4] 读关节数据 10 秒（摇主臂看数值变化）:
        [0] joint_state=[1234, -56, 7890, 12, -3456, 0]  Hz=100.0
        ...
    [5] 读主臂指令 GetArmJointCtrl:
        [0] joint_ctrl=[...]  Hz=100.0
    [6] 机械臂状态:
        arm_status = ...
        ctrl_mode = ...
"""
import sys, time
from piper_sdk.interface import C_PiperInterface_V2 as PiperArm

print("=" * 60)
print("Enable Piper arm and read joints")
print("=" * 60)

# 构造接口对象即开始后台收发 CAN 帧；这里没传 judge_flag 等参数，用默认值
arm = PiperArm(can_name="can0")
# 等 1s 让后台线程把第一批反馈帧收上来，否则紧接着读状态会全是初值 0
time.sleep(1.0)

print("\n[1] 使能前状态:")
en = arm.GetArmEnableStatus()
print(f"    enable_list = {en}")

print("\n[2] 调用 EnablePiper() ...")
# 使能是力矩上电，必须 try 包住：总线未起/掉线时会抛异常，
# 这种时候机械臂仍是失能状态，属于安全情形，打印后继续观察即可
try:
    arm.EnablePiper()
    print("    EnablePiper 已发送 (0x471, motor 7, 0x02)")
except Exception as e:
    print(f"    error: {e}")

# 使能指令下发到驱动器并回报状态需要时间，1.5s 是实测能稳定读到全 1 的等待量
time.sleep(1.5)

print("\n[3] 使能后 enable_list:")
en = arm.GetArmEnableStatus()
print(f"    enable_list = {en}")

print("\n[4] 读关节数据 10 秒（摇主臂看数值变化）:")
for i in range(10):
    msgs = arm.GetArmJointMsgs()
    js = msgs.joint_state
    vals = [js.joint_1, js.joint_2, js.joint_3, js.joint_4, js.joint_5, js.joint_6]
    # 同时打 Hz：反馈频率掉到很低说明 CAN 丢帧或总线负载过高，
    # 比「值看起来对不对」更早暴露链路问题
    print(f"    [{i}] joint_state={vals}  Hz={msgs.Hz:.1f}")
    time.sleep(0.8)

print("\n[5] 读主臂指令 GetArmJointCtrl:")
# joint_state 是驱动器的实际反馈，joint_ctrl 是主臂下发的目标值；
# 两者都对不上时才好判断是反馈链路坏了还是指令链路坏了
for i in range(3):
    ctrl = arm.GetArmJointCtrl()
    jc = ctrl.joint_ctrl
    vals = [jc.joint_1, jc.joint_2, jc.joint_3, jc.joint_4, jc.joint_5, jc.joint_6]
    print(f"    [{i}] joint_ctrl={vals}  Hz={ctrl.Hz:.1f}")
    time.sleep(0.5)

print("\n[6] 机械臂状态:")
st = arm.GetArmStatus()
print(f"    arm_status = {st.arm_status}")
# ctrl_mode 字段在不同 piper_sdk 版本里可能不存在，用 hasattr 兜住，避免最后一步直接崩
print(f"    ctrl_mode = {st.arm_status.ctrl_mode if hasattr(st.arm_status,'ctrl_mode') else 'N/A'}")
