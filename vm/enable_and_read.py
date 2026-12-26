#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
enable_and_read.py — 使能机械臂并读关节数据

警告：使能后机械臂会进入力矩控制状态，请扶住机械臂！
"""
import sys, time
from piper_sdk.interface import C_PiperInterface_V2 as PiperArm

print("=" * 60)
print("Enable Piper arm and read joints")
print("=" * 60)

arm = PiperArm(can_name="can0")
time.sleep(1.0)

print("\n[1] 使能前状态:")
en = arm.GetArmEnableStatus()
print(f"    enable_list = {en}")

print("\n[2] 调用 EnablePiper() ...")
try:
    arm.EnablePiper()
    print("    EnablePiper 已发送 (0x471, motor 7, 0x02)")
except Exception as e:
    print(f"    error: {e}")

time.sleep(1.5)

print("\n[3] 使能后 enable_list:")
en = arm.GetArmEnableStatus()
print(f"    enable_list = {en}")

print("\n[4] 读关节数据 10 秒（摇主臂看数值变化）:")
for i in range(10):
    msgs = arm.GetArmJointMsgs()
    js = msgs.joint_state
    vals = [js.joint_1, js.joint_2, js.joint_3, js.joint_4, js.joint_5, js.joint_6]
    print(f"    [{i}] joint_state={vals}  Hz={msgs.Hz:.1f}")
    time.sleep(0.8)

print("\n[5] 读主臂指令 GetArmJointCtrl:")
for i in range(3):
    ctrl = arm.GetArmJointCtrl()
    jc = ctrl.joint_ctrl
    vals = [jc.joint_1, jc.joint_2, jc.joint_3, jc.joint_4, jc.joint_5, jc.joint_6]
    print(f"    [{i}] joint_ctrl={vals}  Hz={ctrl.Hz:.1f}")
    time.sleep(0.5)

print("\n[6] 机械臂状态:")
st = arm.GetArmStatus()
print(f"    arm_status = {st.arm_status}")
print(f"    ctrl_mode = {st.arm_status.ctrl_mode if hasattr(st.arm_status,'ctrl_mode') else 'N/A'}")
