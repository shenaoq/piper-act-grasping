# 硬件与软件环境搭建

## 一、硬件清单

| 部件 | 型号 | 规格 | 作用 |
|---|---|---|---|
| 机械臂 | AgileX Piper 主从臂 | 6 DoF + 平行夹爪 | 主臂示教，从臂执行 |
| 腕部相机 | Intel RealSense D435 | 640×480 @30fps | 近距离抓取视角 |
| 侧视相机 | Intel RealSense D435 | 640×480 @30fps | 全局场景视角 |
| CAN 适配器 | candleLight USB-CAN | 1 Mbps | 接入上位机 |
| 采集主机 | VMware Ubuntu 22.04 | 4 核 / 6 GB | 数据采集 + CPU 推理 |
| 相机主机 | Windows 10/11 | — | RealSense 推流 |
| 训练平台 | AutoDL Tesla V100S | 32 GB 显存 | 云端训练，约 2.3 元/时 |

### 接线

```
Piper 主臂 ──IN/CAN1──> candleLight ──USB──> 上位机（虚拟机）
Piper 主臂 ──OUT/CAN2──> Piper 从臂（级联）
```

**注意**：`IN/CAN1` 与 `OUT/CAN2` 物理隔离。适配器必须接 `IN/CAN1`，接错则总线静默、`candump` 无输出。

## 二、软件版本

### 虚拟机（Ubuntu 22.04）

| 组件 | 版本 | 说明 |
|---|---|---|
| Python | 3.10 | conda 环境 `xjm_piper` |
| PyTorch | 2.4.1+cpu | 无 GPU 直通，CPU 推理 |
| lerobot | `lerobot_piper`（piper 分支） | 含 Piper 硬件适配 |
| piper_sdk | 0.7.0a1 | 新版，需适配旧代码 |
| numpy | 1.26.0 | 与 numba 兼容的锁定版本 |
| opencv-python | 4.x | 图像编解码 |
| python-can | 4.x | 原始 CAN 帧监听 |

### 云端（AutoDL）

| 组件 | 版本 |
|---|---|
| PyTorch | 2.6.0+cu124 |
| datasets | **2.19.0** |
| pyarrow | **15.0.2** |
| numpy | **1.26.0** |

**这三个版本必须锁定**，否则会触发连锁不兼容。详见 [05-troubleshooting.md](05-troubleshooting.md#14-datasets--pyarrow--numpy-版本连锁冲突)。

## 三、安装步骤

### 1. Windows 侧（相机推流）

```bash
pip install pyrealsense2 opencv-python numpy
python windows/cam_view.py        # 先确认两路相机都能出图
```

### 2. 虚拟机侧（lerobot + Piper）

```bash
# 克隆 Piper 适配版 lerobot
git clone -b piper https://github.com/<your-fork>/lerobot_piper.git
cd lerobot_piper

# 创建环境
conda create -n xjm_piper python=3.10 -y
conda activate xjm_piper

# 安装（注意锁定 numpy）
pip install torch==2.4.1 torchvision==0.16.1 --index-url https://download.pytorch.org/whl/cpu
pip install "numpy==1.26.0"
pip install -e .

# Piper SDK
pip install piper_sdk==0.7.0a1
```

### 3. 合入本项目代码

把以下文件放到 lerobot 对应位置：

```
vm/tcp_camera.py    -> lerobot/common/robot_devices/cameras/tcp.py
vm/configs.py       -> lerobot/common/robot_devices/robots/configs.py（合并）
vm/robots_piper.py  -> lerobot/common/robot_devices/robots/piper.py
vm/motors_piper.py  -> lerobot/common/robot_devices/motors/piper.py
```

### 4. CAN 总线初始化

```bash
sudo ip link set can0 up type can bitrate 1000000
candump can0                     # 应能看到持续帧
```

### 5. 机械臂使能

```bash
python vm/enable_and_read.py     # 使能并打印 6 个关节角度
```

---

## 四、验证清单

按顺序逐项验证，每项通过后再进入下一步：

- [ ] `rs-enumerate-devices -s` 能看到两台 D435 序列号
- [ ] `python windows/cam_view.py` 两路画面正常
- [ ] `python vm/cam_view_vm.py` 虚拟机内能拉到两路流
- [ ] `candump can0` 有持续输出
- [ ] `python vm/enable_and_read.py` 能读出 6 个关节角
- [ ] `bash vm/record_catch.sh` 能录出 1 条完整 episode
- [ ] `python vm/check_quality.py` 六项全绿
