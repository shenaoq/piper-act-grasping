#!/usr/bin/env python3
"""机械臂失能（卸力）脚本 —— 拔线/断电前必须执行

用途
----
让 7 个电机（6 关节 + 夹爪）退出力矩控制，回到可自由拖动的失能状态。
机械臂在使能状态下直接断 CAN / 拔电源，电机会带着力矩掉电，
容易出现关节突然下落、撞台面甚至反向拖动示教主臂的情况，所以下电前跑这个脚本。

依赖
----
    LeRobot（lerobot.common.robot_devices.motors.piper）+ python-can
    系统侧需要 socketcan 已起 can0（ip link set can0 up type can bitrate 1000000）

运行命令
--------
    python disable_arm.py

预期输出示例
------------
    >>> 连接 CAN 总线 can0 ...
    >>> CAN 已连接，正在失能机械臂 ...
    >>> connect(enable=False) 返回: None
    >>> safe_disconnect 完成
    >>> 完成：机械臂应已卸力
"""
import sys, time

# 导入失败通常意味着不在 LeRobot 的 venv 里跑（piper 电机驱动是 LeRobot 侧的实现），
# 这时后面的失能流程完全无法进行，直接退出比继续执行更安全
try:
    from lerobot.common.robot_devices.motors.configs import PiperMotorsBusConfig
    from lerobot.common.robot_devices.motors.piper import PiperMotorsBus
except Exception as e:
    print("导入失败:", e)
    sys.exit(1)

# 电机名 → [CAN 节点号, 驱动类型] 的映射，必须含全部 7 个电机：
# 少写一个，那个电机就仍处于使能状态，等于没卸干净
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
        # 关键点：connect(enable=False)，连接时不要使能，避免为了「连上」反而先给电机上力矩
        ret = bus.connect(enable=False)
        print(">>> connect(enable=False) 返回:", ret)
    except Exception as e:
        # 这一步失败也可能是「本来就已经失能」，所以不退出，继续往下走断开流程
        print(">>> connect(enable=False) 异常:", e)
    time.sleep(1)
    try:
        # safe_disconnect 内部会发关闭帧并释放 socketcan，
        # 避免进程退出后 can0 上残留未清理的会话
        bus.safe_disconnect()
        print(">>> safe_disconnect 完成")
    except Exception as e:
        print(">>> safe_disconnect 异常:", e)
    print(">>> 完成：机械臂应已卸力")
except Exception as e:
    # 打印完整 traceback 而不是只有异常消息：连不上总线时堆栈能直接指出是 socketcan 还是授权问题
    import traceback
    print(">>> 失败:")
    traceback.print_exc()
    sys.exit(1)
