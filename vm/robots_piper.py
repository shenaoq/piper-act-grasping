# -*- coding: utf-8 -*-
"""Piper 机械臂的 lerobot Robot 实现（遥操作示教 + ACT 策略推理）。

【用途】
把 Agilex Piper（6 自由度臂 + 平行夹爪）包装成 lerobot 的 `Robot` 协议对象，供
`lerobot/scripts/control_robot.py` 的 record / teleoperate / replay 以及 ACT 推理脚本使用。
对外提供三类能力：
  1. `teleop_step()`     —— 采集一个时间步：读状态 + 读主臂指令 + 读相机，产出 obs/action；
  2. `send_action()`     —— 推理时把策略预测的 7 维动作写给从臂；
  3. `capture_observation()` —— 推理时取一帧观测喂给模型。

【部署位置】
复制到 `lerobot/common/robot_devices/robots/piper.py`，并在同目录 `robots/utils.py`
的 `make_robot_from_config()` 中为 `PiperRobotConfig` 增加一个分支返回 `PiperRobot`。
配置来自 `configs.py` 的 `PiperRobotConfig`（注册名 "piper"）。

【依赖】
- `piper_sdk`（只用其中的 `C_PiperInterface_V2`，见 motors_piper.py）
- `motors_piper.PiperMotorsBus`：CAN 层，单位换算（度 ↔ 0.001°）与夹爪控制都在那里
- `lerobot.common.robot_devices.cameras`：默认用 TcpCamera 拉网络推流

【与上游 robots 实现的关键差异】
1. **禁用手柄**：上游用 PS5 / SixAxisArmController 读摇杆作为 action；本项目改为
   直接从主臂读关节指令（`arm.read_ctrl()`），因为 Piper 的主从跟随是硬件级联的，
   主臂的指令帧本身就等于人类示教的动作，再叠一层手柄只会引入抖动和时延。
2. **采集时不写从臂**：`teleop_step()` 里向从臂写入的那行被注释掉了，主从跟随由
   控制器完成，Python 再写一遍会和硬件跟随「抢方向盘」，导致抖动或报错。
3. 电机容器叫 `self.piper_motors` 且只有 "main" 一路（没有 leader/follower 两路）。

【注意事项】
- observation 与 action 的字段顺序**必须完全一致**（都由 `get_motor_names()` 按
  配置里 motors 字典的插入顺序生成：joint_1..joint_6, gripper），因为 ACT 输出的
  7 维向量是按位置解释的，顺序错一位就会把关节角写给夹爪。
- 所有读状态的接口返回的是「度」；写入时要乘 1000 变成 SDK 的 0.001° 单位。
- `connect()` 最后会自动回零（`run_calibration()`），上电前确认机械臂周围无遮挡。
"""

import time
import torch
import numpy as np
from dataclasses import dataclass, field, replace

from lerobot.common.robot_devices.teleop.gamepad import SixAxisArmController
from lerobot.common.robot_devices.motors.utils import get_motor_names, make_motors_buses_from_configs
from lerobot.common.robot_devices.cameras.utils import make_cameras_from_configs
from lerobot.common.robot_devices.utils import RobotDeviceAlreadyConnectedError, RobotDeviceNotConnectedError
from lerobot.common.robot_devices.robots.configs import PiperRobotConfig


class PiperRobot:
    """Piper 单臂机器人的 lerobot 适配类。

    属性:
        config: `PiperRobotConfig` 实例，含 inference_time / follower_arm / cameras。
        inference_time: 是否处于推理模式。该开关决定外部脚本走 send_action 还是
            teleop_step，也提示「此时不应再读主臂指令」。
        cameras: {相机名: 相机对象}，相机名会拼进特征名 `observation.images.<name>`。
        piper_motors: {臂名: 电机总线} 字典，本机型只有 "main" 一路。
        arm: `PiperMotorsBus` 实例，是真正的 CAN 读写入口。
        teleop: 手柄遥控器。**本项目恒为 None**（禁用手柄），保留字段只为兼容上游
            disconnect/run_calibration 中的判空逻辑。
        is_connected: 连接状态标志，所有公开方法都会先检查它。
        logs: lerobot 用来记录各段耗时的字典（read/write/相机 dt），会写进数据集元信息。
    """

    def __init__(self, config: PiperRobotConfig | None = None, **kwargs):
        # 不传配置时用默认 PiperRobotConfig；kwargs 用于命令行/脚本临时覆盖字段
        if config is None:
            config = PiperRobotConfig()
        # Overwrite config arguments using kwargs
        # replace() 要求 kwargs 里的 key 必须是 dataclass 已有字段（如 inference_time=True、
        # cameras=...），拼错的 key 会抛 TypeError，属于有意的 fail-fast
        self.config = replace(config, **kwargs)
        self.robot_type = self.config.type
        self.inference_time = self.config.inference_time # if it is inference time
        
        # build cameras
        # 相机在这里就构造（但不连接），这样 camera_features 能在 connect 之前被调用，
        # 采集脚本依赖它来提前拿到 obs 的 shape/dtype 写数据集元信息
        self.cameras = make_cameras_from_configs(self.config.cameras)
        
        # build piper motors
        # 注意读的是 follower_arm（Piper 配置里唯一的一路），key 固定为 "main"
        self.piper_motors = make_motors_buses_from_configs(self.config.follower_arm)
        self.arm = self.piper_motors['main']
        
        # build gamepad teleop — 禁用手柄，直接从主臂读指令
        # 为什么禁用：Piper 主从跟随由控制器硬件级联完成，主臂的关节指令帧本身就是示教动作；
        # 再经手柄转发一次会额外引入几十毫秒时延和摇杆量化误差，示教数据质量反而更差
        self.teleop = None
        
        self.logs = {}
        self.is_connected = False

    @property
    def camera_features(self) -> dict:
        """返回相机观测特征的 schema（lerobot 用它写数据集元信息）。

        返回值:
            {"observation.images.<相机名>": {"shape": (H, W, C), "names": [...], "info": None}}
            本项目相机名是 "one"/"two"，所以键名是 observation.images.one / .two，
            这两个键名和 ACT 训练时保存的键名必须逐字一致，改键名等于换了一套数据集。
        """
        cam_ft = {}
        for cam_key, cam in self.cameras.items():
            # 前缀 "observation.images." 是 lerobot 的约定，策略侧靠它识别图像类输入
            key = f"observation.images.{cam_key}"
            cam_ft[key] = {
                "shape": (cam.height, cam.width, cam.channels),
                "names": ["height", "width", "channels"],
                "info": None,   
            }
        return cam_ft

    
    @property
    def motor_features(self) -> dict:
        """返回动作与状态的 schema（都是 7 维 float32）。

        返回值:
            {"action": {...}, "observation.state": {...}}，各自含 dtype/shape/names。
        注意:
            action_names 与 state_names 都来自同一处 `get_motor_names(piper_motors)`，
            所以顺序天然一致（joint_1..joint_6, gripper）。这是刻意为之：ACT 输出的
            7 维向量是按位置解释的，若两个列表顺序不同，推理时就会把角度写给夹爪。
        """
        action_names = get_motor_names(self.piper_motors)
        state_names = get_motor_names(self.piper_motors)
        return {
            "action": {
                "dtype": "float32",
                "shape": (len(action_names),),
                "names": action_names,
            },
            "observation.state": {
                "dtype": "float32",
                "shape": (len(state_names),),
                "names": state_names,
            },
        }
    
    @property
    def has_camera(self):
        """是否配置了至少一个相机（没有相机时策略只能看本体状态）。"""
        return len(self.cameras) > 0

    @property
    def num_cameras(self):
        """相机数量，lerobot 的 batch 组装与日志会用到。"""
        return len(self.cameras)


    def connect(self) -> None:
        """连接机械臂（使能）与全部相机，然后回零。

        流程:
            1. `arm.connect(enable=True)`：使能 7 个执行器并轮询使能状态（最长 5s）；
            2. 逐个连接相机，任一失败都不影响其它相机继续连接；
            3. 全部就绪后置 is_connected=True；
            4. `run_calibration()` 把机械臂移动到初始位（7 维全 0 位置）。
        异常:
            已连接时抛 `RobotDeviceAlreadyConnectedError`，避免重复 ConnectPort 打爆 CAN。
        """
        if self.is_connected:
            raise RobotDeviceAlreadyConnectedError(
                "Piper is already connected. Do not run `robot.connect()` twice."
            )
        
        # connect piper
        self.arm.connect(enable=True)
        print("piper conneted")

        # connect cameras
        # 相机逐个连接：TcpCamera 需要先收到一帧才算连接成功，因此这里可能耗时较长
        for name in self.cameras:
            self.cameras[name].connect()
            self.is_connected = self.is_connected and self.cameras[name].is_connected
            print(f"camera {name} conneted")
        
        print("All connected")
        self.is_connected = True
        
        # 连上后立刻回零：保证每次采集/推理都从同一个物理位姿开始，减少轨迹起点漂移
        self.run_calibration()


    def disconnect(self) -> None:
        """安全退出：先回安全位，再失能机械臂，最后断开相机。

        注意顺序：必须先 `safe_disconnect()`（把第 5 关节抬到安全角度、夹爪行程归零）
        并等待 5s 让运动完成，再调用 `connect(enable=False)` 失能。
        直接失能会让机械臂因为失去力矩而自由下坠，可能砸到桌面或工件。
        """
        # move piper to home position, disable
        if self.teleop is not None:
            # 兼容上游：手柄存在时要先 stop 掉读线程，否则失能后仍会读到脏数据
            self.teleop.stop()

        # disconnect piper
        self.arm.safe_disconnect()
        # 固定等 5 秒：SDK 不提供运动完成回调，只能用保守延时等机械臂走到安全位
        print("piper disable after 5 seconds")
        time.sleep(5)
        self.arm.connect(enable=False)

        # disconnect cameras
        if len(self.cameras) > 0:
            for cam in self.cameras.values():
                cam.disconnect()

        self.is_connected = False


    def run_calibration(self):
        """把机械臂移动到初始位（7 维全 0），相当于「回零」。

        Piper 的量程是绝对编码器，不需要像 Dynamixel 那样做偏移标定，所以这里的
        「标定」实际只是回零；采集每个 episode 前调用一次可以保证数据起点一致。
        """
        if not self.is_connected:
            raise ConnectionError()

        self.arm.apply_calibration()
        if self.teleop is not None:
            # 手柄存在时同步复位其内部状态，避免残留上一段的摇杆积分
            self.teleop.reset()



    def teleop_step(
        self, record_data=False
    ) -> None | tuple[dict[str, torch.Tensor], dict[str, torch.Tensor]]:
        """采集一个时间步：读从臂状态、读主臂指令、读相机图像。

        参数:
            record_data: False 时只做「读状态/读指令」并记录耗时（用于纯遥操作观察，
                省掉相机读取以降低负载）；True 时额外读相机并返回 obs/action。
        返回:
            record_data=False -> None
            record_data=True  -> (obs_dict, action_dict)
                obs_dict: {"observation.state": Tensor(7), "observation.images.<name>": Tensor(H,W,C)}
                action_dict: {"action": Tensor(7)}
        说明:
            action 取自主臂的关节指令帧（人拖动主臂时主臂自身就在下发的目标角度），
            与 state（从臂实际角度）构成标准的模仿学习 (s, a) 训练对。
        """
        if not self.is_connected:
            raise ConnectionError()

        # read target pose state as
        before_read_t = time.perf_counter()
        state = self.arm.read()  # read current joint position from robot
        # action = self.teleop.get_action() # 已禁用手柄，改为从主臂读取
        # 主臂的 JointCtrl 就是人手的示教意图；用它当 label 比读从臂实际角度更干净
        # （从臂实际角度含跟随误差与延迟，会让策略学到滞后行为）
        action = self.arm.read_ctrl()  # 从主臂读取关节指令
        self.logs["read_pos_dt_s"] = time.perf_counter() - before_read_t

        # do action — 注释掉向从臂写入，避免干扰主从遥操
        # 为什么这里不写从臂：主从跟随由 Piper 控制器硬件完成，Python 再下发一次会与硬件
        # 跟随互相覆盖，表现为抖动/丢步；只有在推理时才需要由 send_action() 主动下发
        before_write_t = time.perf_counter()
        target_joints = list(action.values())
        # self.arm.write(target_joints)  # 主从遥操由底层自动完成，不再向从臂写入
        self.logs["write_pos_dt_s"] = time.perf_counter() - before_write_t

        if not record_data:
            return
        
        # dict -> Tensor 时必须按 values() 的插入顺序展开，而 read()/read_ctrl() 的插入
        # 顺序都是 joint_1..joint_6, gripper，两边一致才是合法的 (state, action) 对
        state = torch.as_tensor(list(state.values()), dtype=torch.float32)
        action = torch.as_tensor(list(action.values()), dtype=torch.float32)

        # Capture images from cameras
        images = {}
        for name in self.cameras:
            before_camread_t = time.perf_counter()
            # async_read 拿的是后台线程的最新帧，不等下一帧，避免相机把主循环拖慢
            images[name] = self.cameras[name].async_read()
            images[name] = torch.from_numpy(images[name])
            # 相机自己的时间戳间隔与本次 async_read 的真实耗时都记进 logs，便于排查掉帧
            self.logs[f"read_camera_{name}_dt_s"] = self.cameras[name].logs["delta_timestamp_s"]
            self.logs[f"async_read_camera_{name}_dt_s"] = time.perf_counter() - before_camread_t

        # Populate output dictionnaries
        obs_dict, action_dict = {}, {}
        obs_dict["observation.state"] = state
        action_dict["action"] = action
        for name in self.cameras:
            obs_dict[f"observation.images.{name}"] = images[name]

        return obs_dict, action_dict



    def send_action(self, action: torch.Tensor) -> torch.Tensor:
        """把策略（ACT）预测的 7 维动作下发给从臂。

        参数:
            action: Tensor，形状 (7,)，顺序必须是 joint_1..joint_6, gripper。
                量纲与 `arm.read()` 的返回值保持一致（毫度，即 0.001°；夹爪为 0.001mm 行程），
                这样策略输出的动作可以直接和 observation.state 比较、也能原样回放。
        返回:
            原样返回传入的 action，方便上位机做回放/记录。
        说明:
            只有这条路径会真正向从臂写入；采集阶段（teleop_step）刻意不写，理由见那里。
            本层不做 度 ↔ 毫度 的换算（×1000 / ÷1000），换算统一放在上层做一次，
            避免多处重复换算导致量纲混乱。"""
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                "Piper is not connected. You need to run `robot.connect()`."
            )

        # send to motors, torch to list
        target_joints = action.tolist()
        self.arm.write(target_joints)

        return action



    def capture_observation(self) -> dict:
        """推理时取一帧观测（状态 + 图像），作为策略的输入。

        返回:
            {"observation.state": Tensor(7), "observation.images.<name>": Tensor(H,W,C)}
            键名与数据集里的 obs 键名完全一致，可直接喂给预处理器与 ACT。
        说明:
            与 teleop_step(record_data=True) 的读法相同，但不读主臂指令——推理阶段主臂
            没有意义，读了反而可能被误当成动作。
        """
        if not self.is_connected:
            raise RobotDeviceNotConnectedError(
                "Piper is not connected. You need to run `robot.connect()`."
            )
        
        # read current joint positions
        before_read_t = time.perf_counter()
        state = self.arm.read()  # 6 joints + 1 gripper
        self.logs["read_pos_dt_s"] = time.perf_counter() - before_read_t

        state = torch.as_tensor(list(state.values()), dtype=torch.float32)

        # read images from cameras
        images = {}
        for name in self.cameras:
            before_camread_t = time.perf_counter()
            images[name] = self.cameras[name].async_read()
            images[name] = torch.from_numpy(images[name])
            self.logs[f"read_camera_{name}_dt_s"] = self.cameras[name].logs["delta_timestamp_s"]
            self.logs[f"async_read_camera_{name}_dt_s"] = time.perf_counter() - before_camread_t

        # Populate output dictionnaries and format to pytorch
        obs_dict = {}
        obs_dict["observation.state"] = state
        for name in self.cameras:
            obs_dict[f"observation.images.{name}"] = images[name]
        return obs_dict
    
    def teleop_safety_stop(self):
        """ move to home position after record one episode """
        # 录完一个 episode 后回到初始位，避免下一个 episode 从一个随机的位姿开始
        self.run_calibration()

    
    def __del__(self):
        # 析构兜底：进程退出/对象回收时如果还连着，就先安全退出，防止机械臂保持使能带电待机
        if self.is_connected:
            self.disconnect()
            if self.teleop is not None:
                self.teleop.stop()
