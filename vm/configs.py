# -*- coding: utf-8 -*-
"""lerobot 机器人配置扩展（Piper 机械臂适配版）。

【用途】
本文件是 lerobot 上游 `lerobot/common/robot_devices/robots/configs.py` 的**扩展副本**：
保留上游全部内置机器人配置，并新增 Piper 机械臂的 `PiperRobotConfig`。
所有配置都是 `draccus` 可解析的 dataclass，因此既能被 Python 直接构造，也能通过
命令行 `--robot.type=piper` 这类方式覆盖字段。

【部署位置】
复制到 lerobot 源码树的 `lerobot/common/robot_devices/robots/configs.py`（整体覆盖）。
之后 lerobot 的 `make_robot_from_config()` 就能通过
`@RobotConfig.register_subclass("piper")` 注册名找到 Piper 配置。

【依赖】
    pip install draccus
    以及同目录下的 motors_piper.py / robots_piper.py（分别对应上游的
    motors 驱动和 robots 实现）。

【与上游的差异】
1. 新增 `PiperRobotConfig`：单臂（follower_arm 只有 "main" 一路）、CAN 总线、
   7 维状态（6 关节 + 1 夹爪）。
2. 新增 `inference_time` 字段，用于区分「数据采集/遥操作」与「策略推理」两种运行模式。
3. Piper 的 cameras 默认留空（历史调试期临时关闭），正式采集时通过 TcpCamera 接入
   Windows 宿主机推流，键名固定为 `one` / `two`，最终特征名为
   `observation.images.one` / `observation.images.two`。

【注意事项】
- dataclass 字段**顺序**会进入 `__init__` 签名；无默认值的字段（如
  `inference_time: bool`）必须写在有默认值字段之前，否则 dataclass 会报
  "non-default argument follows default argument"。
- 配置里的 `mock=True` 会级联打开所有子设备（臂 + 相机）的 mock，用于无硬件冒烟测试。
- 修改本文件后必须重启采集/推理进程，配置只在启动时读取一次。
"""

import abc
from dataclasses import dataclass, field
from typing import Sequence

import draccus

from lerobot.common.robot_devices.cameras.configs import (
    CameraConfig,
    IntelRealSenseCameraConfig,
    OpenCVCameraConfig,
)
from lerobot.common.robot_devices.motors.configs import (
    DynamixelMotorsBusConfig,
    FeetechMotorsBusConfig,
    MotorsBusConfig,
    PiperMotorsBusConfig
)


@dataclass
class RobotConfig(draccus.ChoiceRegistry, abc.ABC):
    """所有机器人配置的抽象基类。

    继承 `draccus.ChoiceRegistry` 后，每个子类用
    `@RobotConfig.register_subclass("<名字>")` 注册一个短名，命令行用
    `--robot.type=<名字>` 即可选中对应配置；`type` 属性就是注册时用的那个短名。

    本类不定义任何字段，只提供 `type` 这个只读属性，具体设备字段由子类补充。
    """

    @property
    def type(self) -> str:
        # 从 ChoiceRegistry 反查当前类注册的短名（如 "piper"），供日志/特征命名使用
        return self.get_choice_name(self.__class__)


# TODO(rcadene, aliberts): remove ManipulatorRobotConfig abstraction
@dataclass
class ManipulatorRobotConfig(RobotConfig):
    """「主臂 + 从臂 + 相机」这类机械臂机器人的通用配置基类。

    上游 lerobot 用它描述 ALOHA / Koch / SO100 / Moss 等双总线机器人：
    leader_arms 是主臂（人拖动示教），follower_arms 是从臂（执行动作），
    cameras 是采集用的相机。Piper 不走这条继承链（见文件末尾的
    `PiperRobotConfig(RobotConfig)`），因为 Piper 的主从跟随由硬件级联完成，
    Python 侧只需控制一路 CAN。
    """

    # 主臂：key 是臂名（如 "left"/"main"），value 是对应的电机总线配置
    leader_arms: dict[str, MotorsBusConfig] = field(default_factory=lambda: {})
    # 从臂：结构与 leader_arms 一致，实际执行动作的那一路
    follower_arms: dict[str, MotorsBusConfig] = field(default_factory=lambda: {})
    # 相机：key 会拼成 `observation.images.<key>`，因此 key 名一旦用于训练就不能随便改
    cameras: dict[str, CameraConfig] = field(default_factory=lambda: {})

    # Optionally limit the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length
    # as the number of motors in your follower arms (assumes all follower arms have the same number of
    # motors).
    # 安全限幅：单步动作相对当前位姿的最大变化量，None 表示不限幅。
    # 默认 None 是因为本文件同时服务上游机器人，各机型的合理阈值差别很大，交给子类/命令行决定。
    max_relative_target: list[float] | float | None = None

    # Optionally set the leader arm in torque mode with the gripper motor set to this angle. This makes it
    # possible to squeeze the gripper and have it spring back to an open position on its own. If None, the
    # gripper is not put in torque mode.
    # 主臂夹爪在力矩模式下的「张开角度」，用来实现松手自动回弹；None 表示不启用该模式。
    gripper_open_degree: float | None = None

    # 无硬件冒烟测试开关：True 时所有电机总线与相机都走 mock 实现，仅验证数据流能否跑通
    mock: bool = False

    def __post_init__(self):
        # dataclass 构造完成后统一做两件事：级联 mock、校验 max_relative_target 长度是否匹配
        if self.mock:
            # 子设备只要没显式设置 mock，就跟随父级一起 mock，避免半真半假导致连接报错
            for arm in self.leader_arms.values():
                if not arm.mock:
                    arm.mock = True
            for arm in self.follower_arms.values():
                if not arm.mock:
                    arm.mock = True
            for cam in self.cameras.values():
                if not cam.mock:
                    cam.mock = True

        if self.max_relative_target is not None and isinstance(self.max_relative_target, Sequence):
            # 传列表时可以按电机逐轴限幅，但长度必须等于从臂电机数，否则 fail-fast
            for name in self.follower_arms:
                if len(self.follower_arms[name].motors) != len(self.max_relative_target):
                    raise ValueError(
                        f"len(max_relative_target)={len(self.max_relative_target)} but the follower arm with name {name} has "
                        f"{len(self.follower_arms[name].motors)} motors. Please make sure that the "
                        f"`max_relative_target` list has as many parameters as there are motors per arm. "
                        "Note: This feature does not yet work with robots where different follower arms have "
                        "different numbers of motors."
                    )


@RobotConfig.register_subclass("aloha")
@dataclass
class AlohaRobotConfig(ManipulatorRobotConfig):
    """ALOHA 双臂机器人配置（上游原样保留，本项目未使用）。

    注册名 "aloha"；双臂各 9 个 Dynamixel 电机（含 1 个夹爪），相机为 4 个 RealSense。
    保留它是为了不破坏 lerobot 原有的 `--robot.type=aloha` 实验入口。
    """

    # Specific to Aloha, LeRobot comes with default calibration files. Assuming the motors have been
    # properly assembled, no manual calibration step is expected. If you need to run manual calibration,
    # simply update this path to ".cache/calibration/aloha"
    # 标定文件目录：ALOHA 出厂自带标定，因此默认指向 *_default，正常无需手动标定
    calibration_dir: str = ".cache/calibration/aloha_default"

    # /!\ FOR SAFETY, READ THIS /!\
    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    # For Aloha, for every goal position request, motor rotations are capped at 5 degrees by default.
    # When you feel more confident with teleoperation or running the policy, you can extend
    # this safety limit and even removing it by setting it to `null`.
    # Also, everything is expected to work safely out-of-the-box, but we highly advise to
    # first try to teleoperate the grippers only (by commenting out the rest of the motors in this yaml),
    # then to gradually add more motors (by uncommenting), until you can teleoperate both arms fully
    max_relative_target: int | None = 5

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "left": DynamixelMotorsBusConfig(
                # window_x
                port="/dev/ttyDXL_leader_left",
                motors={
                    # name: (index, model)
                    "waist": [1, "xm430-w350"],
                    "shoulder": [2, "xm430-w350"],
                    "shoulder_shadow": [3, "xm430-w350"],
                    "elbow": [4, "xm430-w350"],
                    "elbow_shadow": [5, "xm430-w350"],
                    "forearm_roll": [6, "xm430-w350"],
                    "wrist_angle": [7, "xm430-w350"],
                    "wrist_rotate": [8, "xl430-w250"],
                    "gripper": [9, "xc430-w150"],
                },
            ),
            "right": DynamixelMotorsBusConfig(
                # window_x
                port="/dev/ttyDXL_leader_right",
                motors={
                    # name: (index, model)
                    "waist": [1, "xm430-w350"],
                    "shoulder": [2, "xm430-w350"],
                    "shoulder_shadow": [3, "xm430-w350"],
                    "elbow": [4, "xm430-w350"],
                    "elbow_shadow": [5, "xm430-w350"],
                    "forearm_roll": [6, "xm430-w350"],
                    "wrist_angle": [7, "xm430-w350"],
                    "wrist_rotate": [8, "xl430-w250"],
                    "gripper": [9, "xc430-w150"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "left": DynamixelMotorsBusConfig(
                port="/dev/ttyDXL_follower_left",
                motors={
                    # name: (index, model)
                    "waist": [1, "xm540-w270"],
                    "shoulder": [2, "xm540-w270"],
                    "shoulder_shadow": [3, "xm540-w270"],
                    "elbow": [4, "xm540-w270"],
                    "elbow_shadow": [5, "xm540-w270"],
                    "forearm_roll": [6, "xm540-w270"],
                    "wrist_angle": [7, "xm540-w270"],
                    "wrist_rotate": [8, "xm430-w350"],
                    "gripper": [9, "xm430-w350"],
                },
            ),
            "right": DynamixelMotorsBusConfig(
                port="/dev/ttyDXL_follower_right",
                motors={
                    # name: (index, model)
                    "waist": [1, "xm540-w270"],
                    "shoulder": [2, "xm540-w270"],
                    "shoulder_shadow": [3, "xm540-w270"],
                    "elbow": [4, "xm540-w270"],
                    "elbow_shadow": [5, "xm540-w270"],
                    "forearm_roll": [6, "xm540-w270"],
                    "wrist_angle": [7, "xm540-w270"],
                    "wrist_rotate": [8, "xm430-w350"],
                    "gripper": [9, "xm430-w350"],
                },
            ),
        }
    )

    # Troubleshooting: If one of your IntelRealSense cameras freeze during
    # data recording due to bandwidth limit, you might need to plug the camera
    # on another USB hub or PCIe card.
    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "cam_high": IntelRealSenseCameraConfig(
                serial_number=128422271347,
                fps=30,
                width=640,
                height=480,
            ),
            "cam_low": IntelRealSenseCameraConfig(
                serial_number=130322270656,
                fps=30,
                width=640,
                height=480,
            ),
            "cam_left_wrist": IntelRealSenseCameraConfig(
                serial_number=218622272670,
                fps=30,
                width=640,
                height=480,
            ),
            "cam_right_wrist": IntelRealSenseCameraConfig(
                serial_number=130322272300,
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    mock: bool = False


@RobotConfig.register_subclass("koch")
@dataclass
class KochRobotConfig(ManipulatorRobotConfig):
    """Koch 单臂低成本机器人配置（上游原样保留，本项目未使用）。

    注册名 "koch"；主从各 6 个 Dynamixel 电机，主臂用 xl330-m077，从臂混用
    xl430-w250 / xl330-m288，相机是两路 OpenCV USB 摄像头。
    """

    # 标定文件目录：Koch 需要手动标定，标定结果按电机名存成 json，换机后必须重新标定
    calibration_dir: str = ".cache/calibration/koch"
    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem585A0085511",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl330-m077"],
                    "shoulder_lift": [2, "xl330-m077"],
                    "elbow_flex": [3, "xl330-m077"],
                    "wrist_flex": [4, "xl330-m077"],
                    "wrist_roll": [5, "xl330-m077"],
                    "gripper": [6, "xl330-m077"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem585A0076891",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl430-w250"],
                    "shoulder_lift": [2, "xl430-w250"],
                    "elbow_flex": [3, "xl330-m288"],
                    "wrist_flex": [4, "xl330-m288"],
                    "wrist_roll": [5, "xl330-m288"],
                    "gripper": [6, "xl330-m288"],
                },
            ),
        }
    )

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "laptop": OpenCVCameraConfig(
                camera_index=0,
                fps=30,
                width=640,
                height=480,
            ),
            "phone": OpenCVCameraConfig(
                camera_index=1,
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    # ~ Koch specific settings ~
    # Sets the leader arm in torque mode with the gripper motor set to this angle. This makes it possible
    # to squeeze the gripper and have it spring back to an open position on its own.
    gripper_open_degree: float = 35.156

    mock: bool = False


@RobotConfig.register_subclass("koch_bimanual")
@dataclass
class KochBimanualRobotConfig(ManipulatorRobotConfig):
    """Koch 双臂版本配置（上游原样保留，本项目未使用）。

    注册名 "koch_bimanual"；左右各一套主从 Koch 臂，端口号不能重复，否则会串总线。
    """

    # 双臂共用一份标定目录，靠 "left"/"right" 前缀区分各自的标定文件
    calibration_dir: str = ".cache/calibration/koch_bimanual"
    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "left": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem585A0085511",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl330-m077"],
                    "shoulder_lift": [2, "xl330-m077"],
                    "elbow_flex": [3, "xl330-m077"],
                    "wrist_flex": [4, "xl330-m077"],
                    "wrist_roll": [5, "xl330-m077"],
                    "gripper": [6, "xl330-m077"],
                },
            ),
            "right": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem575E0031751",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl330-m077"],
                    "shoulder_lift": [2, "xl330-m077"],
                    "elbow_flex": [3, "xl330-m077"],
                    "wrist_flex": [4, "xl330-m077"],
                    "wrist_roll": [5, "xl330-m077"],
                    "gripper": [6, "xl330-m077"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "left": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem585A0076891",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl430-w250"],
                    "shoulder_lift": [2, "xl430-w250"],
                    "elbow_flex": [3, "xl330-m288"],
                    "wrist_flex": [4, "xl330-m288"],
                    "wrist_roll": [5, "xl330-m288"],
                    "gripper": [6, "xl330-m288"],
                },
            ),
            "right": DynamixelMotorsBusConfig(
                port="/dev/tty.usbmodem575E0032081",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "xl430-w250"],
                    "shoulder_lift": [2, "xl430-w250"],
                    "elbow_flex": [3, "xl330-m288"],
                    "wrist_flex": [4, "xl330-m288"],
                    "wrist_roll": [5, "xl330-m288"],
                    "gripper": [6, "xl330-m288"],
                },
            ),
        }
    )

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "laptop": OpenCVCameraConfig(
                camera_index=0,
                fps=30,
                width=640,
                height=480,
            ),
            "phone": OpenCVCameraConfig(
                camera_index=1,
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    # ~ Koch specific settings ~
    # Sets the leader arm in torque mode with the gripper motor set to this angle. This makes it possible
    # to squeeze the gripper and have it spring back to an open position on its own.
    gripper_open_degree: float = 35.156

    mock: bool = False


@RobotConfig.register_subclass("moss")
@dataclass
class MossRobotConfig(ManipulatorRobotConfig):
    """Moss 单臂机器人配置（上游原样保留，本项目未使用）。

    注册名 "moss"；与 SO100 同款 Feetech sts3215 舵机，只是端口与标定目录不同。
    """

    # Moss 使用 Feetech 舵机，标定结果与 SO100 不通用，必须独立目录
    calibration_dir: str = ".cache/calibration/moss"
    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/tty.usbmodem58760431091",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/tty.usbmodem585A0076891",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                },
            ),
        }
    )

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "laptop": OpenCVCameraConfig(
                camera_index=0,
                fps=30,
                width=640,
                height=480,
            ),
            "phone": OpenCVCameraConfig(
                camera_index=1,
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    mock: bool = False


@RobotConfig.register_subclass("so100")
@dataclass
class So100RobotConfig(ManipulatorRobotConfig):
    """SO100 单臂机器人配置（上游原样保留，本项目未使用）。

    注册名 "so100"；主从各 6 个 Feetech sts3215，常作为 ACT 的最小复现平台。
    """

    # SO100 的标定目录独立于 Moss，避免同名电机串用标定值
    calibration_dir: str = ".cache/calibration/so100"
    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/tty.usbmodem58760431091",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/tty.usbmodem585A0076891",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                },
            ),
        }
    )

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "laptop": OpenCVCameraConfig(
                camera_index=0,
                fps=30,
                width=640,
                height=480,
            ),
            "phone": OpenCVCameraConfig(
                camera_index=1,
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    mock: bool = False


@RobotConfig.register_subclass("stretch")
@dataclass
class StretchRobotConfig(RobotConfig):
    """Hello Robot Stretch 移动操作机器人配置（上游原样保留，本项目未使用）。

    注册名 "stretch"；它不是主从臂结构，所以直接继承 RobotConfig 而不是
    ManipulatorRobotConfig，只有相机和限幅字段。
    """

    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "navigation": OpenCVCameraConfig(
                camera_index="/dev/hello-nav-head-camera",
                fps=10,
                width=1280,
                height=720,
                rotation=-90,
            ),
            "head": IntelRealSenseCameraConfig(
                name="Intel RealSense D435I",
                fps=30,
                width=640,
                height=480,
                rotation=90,
            ),
            "wrist": IntelRealSenseCameraConfig(
                name="Intel RealSense D405",
                fps=30,
                width=640,
                height=480,
            ),
        }
    )

    mock: bool = False


@RobotConfig.register_subclass("lekiwi")
@dataclass
class LeKiwiRobotConfig(RobotConfig):
    """LeKiwi 移动底盘 + 机械臂配置（上游原样保留，本项目未使用）。

    注册名 "lekiwi"；从臂在 6 个关节之外额外挂了 3 个全向轮电机（共 9 轴），
    因此动作维度是 9 而不是 6。
    """

    # `max_relative_target` limits the magnitude of the relative positional target vector for safety purposes.
    # Set this to a positive scalar to have the same value for all motors, or a list that is the same length as
    # the number of motors in your follower arms.
    max_relative_target: int | None = None

    # Network Configuration
    # 底盘以「远程主机」方式运行：ip/port 走控制指令（gRPC/JSON），video_port 单独走视频流，
    # 分两个端口是为了避免视频流把控制通道堵死
    ip: str = "192.168.0.193"
    port: int = 5555
    video_port: int = 5556

    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            "front": OpenCVCameraConfig(
                camera_index="/dev/video0", fps=30, width=640, height=480, rotation=90
            ),
            "wrist": OpenCVCameraConfig(
                camera_index="/dev/video2", fps=30, width=640, height=480, rotation=180
            ),
        }
    )

    calibration_dir: str = ".cache/calibration/lekiwi"

    leader_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/tty.usbmodem585A0077581",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                },
            ),
        }
    )

    follower_arms: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": FeetechMotorsBusConfig(
                port="/dev/ttyACM0",
                motors={
                    # name: (index, model)
                    "shoulder_pan": [1, "sts3215"],
                    "shoulder_lift": [2, "sts3215"],
                    "elbow_flex": [3, "sts3215"],
                    "wrist_flex": [4, "sts3215"],
                    "wrist_roll": [5, "sts3215"],
                    "gripper": [6, "sts3215"],
                    "left_wheel": (7, "sts3215"),
                    "back_wheel": (8, "sts3215"),
                    "right_wheel": (9, "sts3215"),
                },
            ),
        }
    )

    teleop_keys: dict[str, str] = field(
        default_factory=lambda: {
            # 底盘键盘遥控的按键映射：w/s 前后、a/d 平移、z/x 原地转向、r/f 调速、q 退出
            # Movement
            "forward": "w",
            "backward": "s",
            "left": "a",
            "right": "d",
            "rotate_left": "z",
            "rotate_right": "x",
            # Speed control
            "speed_up": "r",
            "speed_down": "f",
            # quit teleop
            "quit": "q",
        }
    )

    mock: bool = False


@RobotConfig.register_subclass("piper")
@dataclass
class PiperRobotConfig(RobotConfig):
    """Agilex Piper 6 自由度机械臂 + 平行夹爪的配置（本项目核心配置）。

    【硬件形态】
    Piper 是 6 关节臂 + 1 个平行夹爪。lerobot 侧把它当成「7 维状态 / 7 维动作」的
    单臂机器人：joint_1..joint_6 + gripper，因此 observation.state 和 action 都是
    shape=(7,) 的 float32 向量。

    【为什么只有 follower_arm，没有 leader_arms】
    上游 ManipulatorRobotConfig 是「Python 分别驱动主臂和从臂」的模型；Piper 的主从
    跟随由控制器硬件级联完成（主臂 OUT/CAN2 → 从臂），Python 侧只需连一路 CAN 读主臂
    的指令帧、再决定是否向从臂写动作。所以这里继承 `RobotConfig` 并只定义
    `follower_arm`，避免上游机械臂逻辑（read_leader / 主从同步）干扰硬件跟随。

    【为什么不是 dataclass 继承 ManipulatorRobotConfig】
    ManipulatorRobotConfig 带 max_relative_target / gripper_open_degree 等 Piper 用不到
    的语义，且要求 leader_arms/follower_arms 成对出现；直接继承 RobotConfig 更干净，
    下游 robots_piper.py 走的是自定义的 `piper_motors` 字典。

    【部署位置】
    lerobot/common/robot_devices/robots/configs.py
    """

    # 运行模式开关（必填，因此写在所有带默认值字段之前）：
    #   False = 采集/遥操作阶段，teleop_step 会真的读主臂 + 读相机并返回 obs/action 用于落盘；
    #   True  = 策略推理阶段，只做 capture_observation + send_action，
    #           不再读取主臂指令（否则会与 ACT 预测的动作冲突、甚至把主臂动作写进从臂）。
    inference_time: bool

    # 受控臂：Piper 只有一路（"main"），走 CAN 总线 1 Mbps，candleLight 适配器接主臂 IN/CAN1 口。
    # 之所以用 dict 而不是单个对象，是为了兼容 lerobot 的
    # make_motors_buses_from_configs() / get_motor_names() 这套按名字索引的工具函数。
    follower_arm: dict[str, MotorsBusConfig] = field(
        default_factory=lambda: {
            "main": PiperMotorsBusConfig(
                # Linux SocketCAN 接口名；Ubuntu 上需先 `sudo ip link set can0 up type can bitrate 1000000`
                can_name="can0",
                motors={
                    # name: (index, model)
                    # 索引决定 observation.state / action 向量的字段顺序，
                    # 必须与训练时的数据集字段顺序完全一致，否则推理会「张冠李戴」
                    "joint_1": [1, "agilex_piper"],
                    "joint_2": [2, "agilex_piper"],
                    "joint_3": [3, "agilex_piper"],
                    "joint_4": [4, "agilex_piper"],
                    "joint_5": [5, "agilex_piper"],
                    "joint_6": [6, "agilex_piper"],
                    # 夹爪列在这里只是为了让 motor_names 凑满 7 维，
                    # 实际下发走 GripperCtrl（行程 + 力矩），不走关节指令通道
                    "gripper": (7, "agilex_piper"),
                },
            ),
        }
    )

    # 相机：默认留空（调试期把 OpenCV 直连相机注释掉了，因为 VMware USB 直通不稳）。
    # 正式采集时改成 TcpCamera 拉 Windows 宿主机推流的 MJPEG：
    #   "one": TcpCameraConfig(host=..., port=..., fps=30, width=640, height=480)
    # 键名最终会变成 `observation.images.one` / `observation.images.two`，
    # 而 ACT 模型是按这些键名取图的，训练/推理必须用同一套键名。
    cameras: dict[str, CameraConfig] = field(
        default_factory=lambda: {
            # 临时禁用相机，主从测试通过后再接网络推流
            # "one": OpenCVCameraConfig(
            #     camera_index=0,
            #     fps=30,
            #     width=640,
            #     height=480,
            # ),
            # "two": OpenCVCameraConfig(
            #     camera_index=2,
            #     fps=30,
            #     width=640,
            #     height=480,
            # ),
        }
    )
