#!/usr/bin/env python3
"""机械臂失能（卸力）脚本 —— 拔线/断电前必须执行"""
import sys, time

try:
    from lerobot.common.robot_devices.motors.configs import PiperMotorsBusConfig
    from lerobot.common.robot_devices.motors.piper import PiperMotorsBus
except Exception as e:
    print("导入失败:", e)
    sys.exit(1)

motors = {
    "joint_1": [1, "agilex_piper"],
    "joint_2": [2, "agilex_piper"],
    "joint_3": [3, "agilex_piper"],
    "joint_4": [4, "agilex_piper"],
    "joint_5": [5, "agilex_piper"],
    "joint_6": [6, "agilex_piper"],
    "gripper": (7, "agilex_piper"),
}

print(">>> 连接 CAN 总线 can0 ...")
try:
    cfg = PiperMotorsBusConfig(can_name="can0", motors=motors)
    bus = PiperMotorsBus(cfg)
    print(">>> CAN 已连接，正在失能机械臂 ...")
    try:
        ret = bus.connect(enable=False)
        print(">>> connect(enable=False) 返回:", ret)
    except Exception as e:
        print(">>> connect(enable=False) 异常:", e)
    time.sleep(1)
    try:
        bus.safe_disconnect()
        print(">>> safe_disconnect 完成")
    except Exception as e:
        print(">>> safe_disconnect 异常:", e)
    print(">>> 完成：机械臂应已卸力")
except Exception as e:
    import traceback
    print(">>> 失败:")
    traceback.print_exc()
    sys.exit(1)
