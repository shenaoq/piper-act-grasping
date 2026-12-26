# -*- coding: utf-8 -*-
"""Piper 机械臂的 CAN 电机总线驱动（`PiperMotorsBus`）。

【用途】
对 `piper_sdk` 做一层薄封装，把 Piper（6 关节 + 1 平行夹爪）的 CAN 读写包装成
lerobot 期望的「电机总线」接口（connect / read / write / read_ctrl / motor_names /
apply_calibration / safe_disconnect），供 `robots_piper.PiperRobot` 调用。

【部署位置】
复制到 `lerobot/common/robot_devices/motors/piper.py`，并在同目录 `motors/utils.py`
的 `make_motors_buses_from_configs()` 中为 `PiperMotorsBusConfig` 增加分支返回本类。

【依赖】
    pip install piper_sdk python-can
- `piper_sdk.C_PiperInterface_V2`：官方 Python 接口，负责 CAN 建链与打包/解包帧；
- `python-can`：仅在需要绕过 SDK 解析 bug 时直连 SocketCAN 使用（见「注意事项」3）。

【CAN 拓扑与速率】
总速率为 **1 Mbps**。candleLight 适配器插在**主臂**的 IN/CAN1 口，主臂与从臂之间用
随臂附带的级联线把主臂 OUT/CAN2 接到从臂 IN，因此一条 CAN 总线上能同时看到主臂的
指令帧和从臂的状态帧；Ubuntu 侧需要先执行：
    sudo ip link set can0 up type can bitrate 1000000

【关节反馈帧格式】
关节反馈使用 CAN ID 0x2A5 / 0x2A6 / 0x2A7（每个 ID 承载 2 个关节），数据为 16 位有符号
整数，单位为 **0.001°（毫度制）**。因此同一物理角度有三种量纲：
    弧度(rad) × 57324.84 = 毫度 ;  度(deg) × 1000 = 毫度
lerobot 内部习惯用「度」，SDK 帧里是「毫度」，跨层时必须 ×1000（度→毫度）或
÷1000（毫度→度）。本类的策略是**不透传导数量纲翻转**：read()/write() 与 SDK 保持
同一毫度量纲，保证 observation 与 action 天然同量纲、可互换训练；若上层按「度」处理，
就在上层做 ×1000 / ÷1000。

【注意事项】
1. `write()` 的输入必须是 7 维（joint_1..joint_6 + gripper），少一维直接抛错，
   避免把夹爪值错当关节值下发造成机械臂猛冲。
2. 夹爪不走关节指令通道，而是单独的 `GripperCtrl`（行程单位 0.001mm + 力矩 + 使能位）。
3. `piper_sdk` 0.7.x 的 `GetArmJointMsgs()` 存在解析 bug（读出的关节值不随摇臂变化），
   早期排查时用 python-can 直接监听 0x2A5/0x2A6/0x2A7 自行按 int16 解析来确认「数据在
   总线上、是 SDK 没解对」（见同目录 raw_can_watch.py）。本文件保留 SDK 调用以免破坏
   上层接口；若遇到读数恒定不变，先怀疑这个 bug，而不是机械臂硬件。
4. Piper 使用绝对编码器，无需 Dynamixel 式的偏移标定，所以 set_calibration /
   revert_calibration 是空实现，apply_calibration 只是「回零」。
"""

import time
from typing import Dict
from piper_sdk import *
from lerobot.common.robot_devices.motors.configs import PiperMotorsBusConfig

class PiperMotorsBus:
    """
        对Piper SDK的二次封装

        职责:
            - 建立 CAN 连接并使能/失能 7 个执行器；
            - `read()` 读从臂当前关节角 + 夹爪开度（观测 state）；
            - `read_ctrl()` 读主臂下发的关节指令 + 夹爪开度（示教 action）；
            - `write()` 把 7 维目标写给从臂（推理时的动作下发）；
            - `safe_disconnect()` 回安全位，避免失能瞬间机械臂自由下坠。
        单位:
            所有关节量均为 0.001°（毫度），夹爪行程为 0.001mm，与 SDK 保持一致。
    """
    def __init__(self, 
                 config: PiperMotorsBusConfig):
        # can_name 对应 Linux SocketCAN 接口（如 "can0"）；构造时就建链，
        # 若接口没 up 或波特率不是 1 Mbps，ConnectPort 之后读到的帧会一直是空/旧值
        self.piper = C_PiperInterface_V2(config.can_name)
        self.piper.ConnectPort()
        # motors 形如 {"joint_1": (1, "agilex_piper"), ..., "gripper": (7, "agilex_piper")}，
        # 字典的插入顺序决定观察/动作向量的字段顺序，不能随意调整
        self.motors = config.motors
        self.init_joint_position = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] # [6 joints + 1 gripper] * 0.0
        # 安全停机位：第 5 关节抬到约 0.52 rad（29809 毫度 ≈ 29.8°），夹爪行程归零。
        # 为什么单独抬 J5：J5 是末端俯仰关节，失能时如果它贴近桌面/工件，机械臂会因为失去
        # 力矩直接砸下去；先抬起来再失能，臂只会自然下垂到一个安全姿态
        self.safe_disable_position = [0.0, 0.0, 0.0, 0.0, 29809.0, 0.0, 0.0]  # 毫度制 (was 0.52 rad)
        # 直角坐标/夹爪行程的换算系数：SDK 中位置单位是 0.001mm
        self.pose_factor = 1000 # 单位 0.001mm
        # 弧度 -> 毫度 的换算系数：lerobot 侧常用度、SDK 帧里是 0.001°，
        # 需要从弧度换算时统一走这个系数，避免各处手写 180/pi 造成精度/量纲不一致
        self.joint_factor = 57324.840764 # 1000*180/3.14， rad -> 度（单位0.001度）

    @property
    def motor_names(self) -> list[str]:
        # 特征名列表，顺序 = 配置里 motors 的插入顺序 -> [joint_1..joint_6, gripper]
        return list(self.motors.keys())

    @property
    def motor_models(self) -> list[str]:
        # 电机型号列表（Piper 全部填 "agilex_piper"），lerobot 用它挑选换算参数
        return [model for _, model in self.motors.values()]

    @property
    def motor_indices(self) -> list[int]:
        # 总线上的电机序号 [1..7]，与 motor_names 一一对应
        return [idx for idx, _ in self.motors.values()]


    def connect(self, enable:bool) -> bool:
        '''
            使能机械臂并检测使能状态,尝试5s,如果使能超时则退出程序

            参数:
                enable: True = 使能（上力矩，可被控制）；False = 失能（撤力矩，可被自由拖动）。
            返回:
                bool，最终状态是否与 enable 一致。
            说明:
                每 0.5s 轮询一次各驱动器的使能位，最多等 5s。判定逻辑刻意不对称：
                使能要 6 个关节**全部**就绪（all），失能要**全部**退出才结束（any 取反用）。
                超时返回 False，交给调用方决定是否继续，避免卡死在 connect 里。
        '''
        enable_flag = False
        loop_flag = False
        # 设置超时时间（秒）
        timeout = 5
        # 记录进入循环前的时间
        start_time = time.time()
        while not (loop_flag):
            elapsed_time = time.time() - start_time
            print(f"--------------------")
            enable_list = []
            # 6 个关节的驱动器使能位；SDK 把它塞在「低速信息帧」的 foc_status 里，
            # 这里是唯一的使能状态来源（CAN 上没有独立的使能反馈帧）
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_1.foc_status.driver_enable_status)
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_2.foc_status.driver_enable_status)
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_3.foc_status.driver_enable_status)
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_4.foc_status.driver_enable_status)
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_5.foc_status.driver_enable_status)
            enable_list.append(self.piper.GetArmLowSpdInfoMsgs().motor_6.foc_status.driver_enable_status)
            if(enable):
                # 使能：要求 6 个关节全部进入使能态才算成功
                enable_flag = all(enable_list)
                # 7 = 6 个关节 + 1 个夹爪，一次性使能所有执行器
                self.piper.EnableArm(7)
                # GripperCtrl(行程0, 力矩1000=1N·m, 0x01=使能, 0)：顺手把夹爪也置为使能
                self.piper.GripperCtrl(0,1000,0x01, 0)
            else:
                # 失能：只要还有一个关节在使能态就继续等，全部退出才算完成
                # move to safe disconnect position
                enable_flag = any(enable_list)
                self.piper.DisableArm(7)
                # 0x02 = 夹爪失能，松开不再夹住工件
                self.piper.GripperCtrl(0,1000,0x02, 0)
            print(f"使能状态: {enable_flag}")
            print(f"--------------------")
            if(enable_flag == enable):
                loop_flag = True
                enable_flag = True
            else: 
                loop_flag = False
                enable_flag = False
            # 检查是否超过超时时间
            if elapsed_time > timeout:
                print(f"超时....")
                # 超时一律返回 False：宁可让上层显式处理失败，也不要假装使能成功带着无力矩的臂跑
                enable_flag = False
                loop_flag = True
                break
            time.sleep(0.5)
        resp = enable_flag
        print(f"Returning response: {resp}")
        return resp
    
    def motor_names(self):
        # 说明：本方法被上面的同名 @property 覆盖，实际不会被调用（同名后者覆盖前者），
        # 保留只为不改动原文件结构；lerobot 侧取到的是 property 版本
        return

    def set_calibration(self):
        # Piper 用绝对编码器，上电即有真实角度，无需 Dynamixel 那种零点偏移标定
        return
    
    def revert_calibration(self):
        # 同上：没有可回滚的标定数据
        return

    def apply_calibration(self):
        """
            移动到初始位置

            本类的「标定」等价于回零：把 7 维目标全写 0，让机械臂回到零位，
            保证每个 episode 的轨迹起点一致，减少训练时的起点分布漂移。
        """
        self.write(target_joint=self.init_joint_position)

    def read_ctrl(self) -> Dict:
        """主臂指令：GetArmJointCtrl / GetArmGripperCtrl，单位毫度

        读的是**主臂**下发的目标关节角（人拖动主臂时控制器持续广播的指令帧），
        代表「人想把机械臂带到哪里」，因此被当作模仿学习的 action 标签；
        与 read()（从臂实测角度）区分，避免把从臂的跟随误差和延迟学进策略。

        返回:
            {"joint_1".."joint_6", "gripper": 夹爪角度}，键序与 read() / motor_names 完全一致。
        """
        joint_ctrl = self.piper.GetArmJointCtrl().joint_ctrl
        gripper_ctrl = self.piper.GetArmGripperCtrl().gripper_ctrl
        return {
            "joint_1": joint_ctrl.joint_1,
            "joint_2": joint_ctrl.joint_2,
            "joint_3": joint_ctrl.joint_3,
            "joint_4": joint_ctrl.joint_4,
            "joint_5": joint_ctrl.joint_5,
            "joint_6": joint_ctrl.joint_6,
            "gripper": gripper_ctrl.grippers_angle,
        }

    def write(self, target_joint: list):
        """把 7 维目标位置写给从臂。

        参数:
            target_joint: 长度 >= 7 的序列，顺序为 joint_1..joint_6 + gripper。
                关节量纲为毫度（与 read() 一致）；夹爪为 0.001mm 行程。
                若上层用的是「度」，必须在调用前 ×1000 换算成毫度——SDK 只认毫度，
                直接传度会让机械臂只动 1/1000 的角度（看起来就是「没反应」）。
        说明:
            JointCtrl 只接受整数毫度，所以每个值 round 后转 int；夹爪不走关节通道，
            单独用 GripperCtrl 下发，两者在同一控制周期内发出以保证动作原子性。
        """
        if len(target_joint) < 7:
            # 少于 7 维说明上层漏了夹爪或顺序错位，直接报错而不是静默补 0，
            # 避免把错误的数值下发给实体会动的机械臂
            raise ValueError(f"Expected 7 DoF targets, got {len(target_joint)}")

        # 逐个四舍五入取整：SDK 接口是 int，直接截断会累积最多 1 毫度的单向偏差
        joint_0 = int(round(target_joint[0]))
        joint_1 = int(round(target_joint[1]))
        joint_2 = int(round(target_joint[2]))
        joint_3 = int(round(target_joint[3]))
        joint_4 = int(round(target_joint[4]))
        joint_5 = int(round(target_joint[5]))
        # 夹爪行程只允许非负：负值来自策略输出的噪声，clamp 到 0 等价于「完全张开」
        gripper_range = int(round(max(0.0, float(target_joint[6]))))

        # 0x01: CAN 控制, 0x01: MOVE J
        self.piper.JointCtrl(joint_0, joint_1, joint_2, joint_3, joint_4, joint_5)
        # GripperCtrl: 行程单位 0.001mm，力矩 1000=1N·m，0x01=使能
        # 取 abs 是双保险：上面已 clamp 到 >=0，这里同时挡住 -0.0 之类的边界值
        self.piper.GripperCtrl(abs(gripper_range), 1000, 0x01, 0)
    

    def read(self) -> Dict:
        """
            - 机械臂关节消息,单位0.001度
            - 机械臂夹爪消息

            注意:
                `GetArmJointMsgs()` 在 piper_sdk 0.7.x 上解析有 bug，可能出现关节角恒定
                不变/与真实姿态不符。排查时不要先怀疑硬件：用 python-can 直接监听
                0x2A5 / 0x2A6 / 0x2A7（每个 ID 承载 2 个关节，16 位有符号整数，单位 0.001°）
                就能确认数据是否真的在总线上，从而定位问题出在 SDK 解析而不是机械臂。

            返回:
                {"joint_1".."joint_6", "gripper": 夹爪角度}。
                键序必须与 read_ctrl() / write() 一致，否则 observation 与 action 会错位。
        """
        joint_msg = self.piper.GetArmJointMsgs()
        joint_state = joint_msg.joint_state

        gripper_msg = self.piper.GetArmGripperMsgs()
        gripper_state = gripper_msg.gripper_state
        
        return {
            "joint_1": joint_state.joint_1,
            "joint_2": joint_state.joint_2,
            "joint_3": joint_state.joint_3,
            "joint_4": joint_state.joint_4,
            "joint_5": joint_state.joint_5,
            "joint_6": joint_state.joint_6,
            "gripper": gripper_state.grippers_angle
        }
    
    def safe_disconnect(self):
        """ 
            Move to safe disconnect position

            先把第 5 关节抬到安全角度、夹爪行程归零，再交给调用方失能。
            顺序是安全关键：必须等机械臂真正走到位（由调用方 sleep 数秒）再 DisableArm，
            否则失能瞬间机械臂会因重力自由下坠，可能砸到桌面或工件。
        """
        self.write(target_joint=self.safe_disable_position)