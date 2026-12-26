# Piper 机械臂 ACT 模仿学习抓取系统

基于 [LeRobot](https://github.com/huggingface/lerobot) 与 [ACT](https://arxiv.org/abs/2304.13705)（Action Chunking Transformer）的机械臂自主抓取全链路实现：**硬件搭建 → 遥操作数据采集 → 云端训练 → 真机部署推理**。

> 用 50 条人类演示、一张云端消费级显卡、不到 6 元算力成本，让一台 AgileX Piper 机械臂学会自主抓取。

---

## 系统概览

```
┌─────────────┐   内网 TCP     ┌──────────────┐   CAN 1Mbps   ┌────────────┐
│ Windows 主机 │ ─────────────> │  Ubuntu 22.04 │ <───────────> │ Piper 主从臂 │
│ 2× D435 推流 │  JPEG 640×480  │   VMware 虚拟机 │              │  6 DoF + 夹爪 │
│ :8899 :8900 │     @30fps     │  采集 / CPU 推理 │              └────────────┘
└─────────────┘                └──────┬───────┘
                                      │ 数据集 4.3 GB（50 条 / 10486 帧）
                                      v
                               ┌──────────────┐
                               │ AutoDL V100S │  ACT 训练 50k 步
                               │  32GB 云端    │  loss 8.643 → 0.061
                               └──────┬───────┘
                                      │ 模型 182 MB 回传
                                      v
                               ┌──────────────┐
                               │ 本地 CPU 推理  │  2~5 Hz 闭环抓取
                               └──────────────┘
```

## 实测结果

| 指标 | 数值 |
|---|---|
| 演示数据 | 50 条 episode / 10,486 帧 / 平均 7.0 s |
| 数据质量 | action 全零帧 0 个，无低信息帧，夹爪行程 18~26° |
| 训练规模 | 50,000 步，batch_size 8，约 38 个 epoch |
| 收敛效果 | loss 8.643 → **0.061** |
| 训练耗时 | 2 h 20 min（Tesla V100S-32GB） |
| 云端成本 | 约 6 元 |
| 模型规模 | 51,975,238 参数（52M），权重 198 MB |
| 推理性能 | CPU 2~5 Hz（无 GPU 直通的虚拟机内） |

---

## 目录结构

```
.
├── windows/                    # Windows 宿主机端（相机推流）
│   ├── cam_stream_server.py    # 双 RealSense D435 MJPEG-over-TCP 推流服务
│   └── cam_view.py             # 本地相机预览与设备调试
├── vm/                         # Ubuntu 虚拟机端（采集与推理）
│   ├── tcp_camera.py           # TcpCamera 类，接口对齐 lerobot OpenCVCamera
│   ├── configs.py              # lerobot 配置扩展（PiperRobotConfig / TcpCameraConfig）
│   ├── robots_piper.py         # PiperRobot 实现（相机 + CAN 主从臂）
│   ├── motors_piper.py         # Piper 电机总线驱动
│   ├── record_catch.sh         # 50 条抓取演示采集脚本
│   ├── check_quality.py        # 数据集六项质量核验
│   ├── fix_cameras.py          # 数据集相机裁剪与列名对齐
│   ├── joints_writer.py        # 关节状态高频写入
│   ├── raw_can_watch.py        # 原始 CAN 帧监听（调试用）
│   ├── disable_arm.py          # 机械臂失能
│   ├── enable_and_read.py      # 机械臂使能并读取关节
│   ├── cam_view_vm.py          # 虚拟机侧双路拉流预览
│   └── dashboard.py            # 采集状态面板
├── cloud/                      # AutoDL 云端训练
│   ├── setup_autodl.sh         # 环境搭建（含四处代码 patch）
│   └── train_act.sh            # ACT 训练启动脚本
└── docs/
    ├── 01-setup.md             # 硬件与软件环境搭建
    ├── 02-camera-streaming.md  # 相机推流方案设计与实现
    ├── 03-data-pipeline.md     # 数据采集与质量分析
    ├── 04-training-deploy.md   # 云端训练与真机部署
    └── 05-troubleshooting.md   # 问题排查手册（20+ 项）
```

---

## 快速开始

### 0. 环境要求

- Windows 10/11（宿主机，接相机）
- Ubuntu 22.04（VMware 虚拟机，接机械臂）
- AgileX Piper 主从臂 + candleLight USB-CAN 适配器
- 2 × Intel RealSense D435
- 云端 GPU（本项目使用 AutoDL Tesla V100S-32GB）

### 1. 启动相机推流（Windows）

```bash
pip install pyrealsense2 opencv-python numpy
python windows/cam_stream_server.py
# 输出：[cam0][SERVER] listening on 0.0.0.0:8899
#       [cam1][SERVER] listening on 0.0.0.0:8900
```

### 2. 采集数据（虚拟机）

```bash
# 前提：lerobot_piper 已就位，TcpCamera 与 configs 已合入
bash vm/record_catch.sh
# 默认采集 50 条、30 fps、单条 120 s 上限
```

### 3. 质量核验

```bash
python vm/check_quality.py
# 检查：episode 完整性、action 零值、关节幅度、夹爪开合、图像方差、时长分布
```

### 4. 云端训练（AutoDL）

```bash
# 上传数据集 tar.gz 到 /root/autodl-tmp/data/ 并解压
bash cloud/setup_autodl.sh          # 建环境 + 打 4 处 patch
bash cloud/train_act.sh             # 50k 步，每 5k 存 checkpoint
```

### 5. 真机部署

```bash
# 模型回传到虚拟机后
python lerobot/scripts/control_robot.py \
  --robot.type=piper \
  --robot.inference_time=true \
  --control.type=record \
  --control.policy.path=/path/to/pretrained_model \
  --control.fps=10
```

---

## 关键设计

### 为什么相机要走 TCP 而不是 USB 直通

RealSense 在 VMware 下 USB 3.0 直通极不稳定（`-EPROTO`、`-71` 错误频发），采集中断一次就得整条重来。改为**宿主机推流 + 虚拟机拉流**：

- 不改变任何数据格式，`TcpCamera` 接口与 lerobot `OpenCVCamera` 完全一致
- 协议极简：`[4 字节大端长度][JPEG 数据]` 循环
- 单帧 640×480 JPEG 约 25 KB，30 fps 带宽约 6 Mbps，内网无压力

详见 [docs/02-camera-streaming.md](docs/02-camera-streaming.md)。

### 为什么选 ACT 而不是 VLA 大模型

| | ACT | pi0.5 |
|---|---|---|
| 参数量 | 52M | ~3B（大 58 倍） |
| 训练数据需求 | 50 条演示即可收敛 | 需大规模预训练 |
| 部署 | CPU 2~5 Hz 可跑 | 需 GPU |

在 50 条演示的小样本条件下，ACT + `chunk_size=100` 是性价比最高的选择。

---

## 踩过的坑

项目共记录 **20+ 个真实问题**及其解决方案，涵盖虚拟化、SDK 兼容、数据集格式、依赖版本、云端环境五个层面，全部整理在 [docs/05-troubleshooting.md](docs/05-troubleshooting.md)。

几个最有代表性的：

| 问题 | 根因 |
|---|---|
| 数据集出现 4 路相机 | 同一相机被重复配置两次，像素差 0.0 |
| `TypeError: Must be called with a dataclass type` | parquet 内嵌 metadata 写 `one/two`，实际列名是 `cam_high` |
| 本地数据集仍触发 Hub 校验 | lerobot 的 `get_safe_version` 无条件访问 Hub |
| `Could not infer dtype of dict` | 图像以 bytes 存储，`hf_transform_to_torch` 未做 PIL 解码 |
| VMware USB 3.1 热插拔失败 | 必须在虚拟机关机状态下改 USB 控制器版本 |

---

## 后续工作

- [ ] 30 次重复抓取试验，统计成功率与失败模式（no_approach / miss_grasp / drop / collision）
- [ ] 对比 40k 与 50k checkpoint 的泛化差异，定位小样本过拟合拐点
- [ ] 多视角消融实验（双相机 / 仅腕部 / 仅侧视）
- [ ] 数据效率曲线（25 / 50 / 100 条演示）

---

## 参考

- [ACT: Learning Fine-Grained Bimanual Manipulation with Low-Cost Hardware](https://arxiv.org/abs/2304.13705) (RSS 2023)
- [LeRobot](https://github.com/huggingface/lerobot) — Hugging Face 机器人学习框架
- [Piper SDK](https://github.com/agilexrobotics/piper_sdk) — AgileX 机械臂 Python SDK

## License

MIT
