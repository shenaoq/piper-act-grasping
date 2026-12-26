# 云端训练与真机部署

## 一、ACT 算法简介

**Action Chunking Transformer**（[arXiv:2304.13705](https://arxiv.org/abs/2304.13705)，RSS 2023）

| 特性 | 说明 |
|---|---|
| 核心思想 | 一次预测未来 100 帧动作序列（action chunk），而非逐步预测 |
| 优势 | 显著缓解误差累积，动作更连贯 |
| 网络结构 | 双路 ResNet18 视觉编码 + 关节状态编码 → Transformer 编解码 |
| 训练目标 | L1 重建损失 + CVAE 隐变量 KL 正则 |
| 时序平滑 | temporal ensemble，对相邻 chunk 加权融合 |

### 本项目超参数

| 超参数 | 取值 |
|---|---|
| `chunk_size` | 100 |
| `n_action_steps` | 100 |
| `vision_backbone` | resnet18 |
| `dim_model` | 512 |
| `heads` | 8 |
| `encoder_layers` | 4 |
| `decoder_layers` | 1 |
| `latent_dim`（VAE） | 32 |
| **总参数** | **51,975,238（52M）** |

### 为什么选 ACT

| | ACT | pi0.5 |
|---|---|---|
| 参数量 | 52M | ~3B（58 倍） |
| 数据需求 | 50 条演示可收敛 | 需大规模预训练 |
| 部署 | CPU 2~5 Hz | 需 GPU |

## 二、云端环境（AutoDL）

### 实例配置

| 项 | 值 |
|---|---|
| GPU | Tesla V100S-32GB |
| 计费 | 约 2.3 元/时 |
| 镜像 | PyTorch 2.6.0 / Python 3.10 / CUDA 12.4 |
| 数据盘 | `/root/autodl-tmp`（不随镜像保存） |

### 依赖锁定

```bash
pip install "datasets==2.19.0" "pyarrow==15.0.2" "numpy==1.26.0"
pip install av
```

**不要**直接 `pip install -e .`，会拉到最新版并触发连锁不兼容。

### 四处代码 patch

`cloud/setup_autodl.sh` 自动完成：

| # | 位置 | 改动 |
|---|---|---|
| 1 | `get_safe_version()` | 直接 return version，跳过 Hub 校验 |
| 2 | `torch.stack(Column)` | 改为 `np.array()` |
| 3 | `hf_transform_to_torch` | 增加 dict 图像解码（PIL 从 bytes 打开） |
| 4 | `pyproject.toml` | 移除 `pyav>=12.0.5`，手动装 av |

### 启动训练

```bash
bash cloud/train_act.sh
```

内部逻辑：

1. 探测参数风格（新版 `--training.batch_size` / 旧版 `--batch_size`）
2. 启动 `lerobot/scripts/train.py`
3. 每 5000 步存 checkpoint
4. 日志写入 `logs/act_catch_<日期>.log`

```bash
# 关键参数
--policy.type=act
--training.batch_size=8
--training.save_freq=5000
--training.num_workers=4
--device=cuda
```

## 三、训练结果

| 指标 | 数值 |
|---|---|
| 完成步数 | 50,000 |
| 最终 loss | **0.061** |
| 耗时 | 2 h 20 min |
| 成本 | 约 6 元 |
| 数据集通过次数 | 约 38 个 epoch（50k × 8 ÷ 10,486） |
| checkpoint 数量 | 10 个（每 5k 一个） |

### 收敛过程

```
step    1000   loss 1.656      ← 快速下降期
step    7000   loss ~0.1x      ← 进入精细收敛
step   41000   loss 0.070
step   50000   loss 0.061      ← 结束
```

前 1000 步从 8.643 快速降到 1.6 左右，学的是基本动作映射；6000 步后进入精细收敛。

### 关于过拟合

batch_size 8、10,486 帧、50k 步 ≈ 38 个 epoch。对 52M 参数的模型来说，这个轮数已进入容易记忆训练数据的区间。

因此保留全部 10 个 checkpoint，用于后续对比「训练步数 vs 真机成功率」曲线，定位小样本过拟合拐点。

## 四、模型回传

```bash
# 云端打包
cd /root/autodl-tmp/outputs/act_catch2/checkpoints
tar -czf ~/act_catch2_model.tar.gz last/pretrained_model
```

模型包内容（182 MB 压缩后 / 198 MB 解压后）：

```
last/pretrained_model/
├── config.json          # 策略结构定义
├── model.safetensors    # 198 MB 权重
└── train_config.json    # 训练超参数
```

**下载方式**（1.9 GB 全量 checkpoint 用 curl 更稳）：

```bash
curl -L -C - --retry 3 \
  -o "F:\TreaProject\Lo-robot\act_catch2_all_ckpt.tar.gz" \
  "http://<jupyter-host>:8888/files/autodl-tmp/act_catch2_all_ckpt.tar.gz?token=<token>"
```

`-C -` 支持断点续传，中断后重跑同一条命令即可继续。

## 五、真机部署

### 四步流程

| 步骤 | 操作 |
|---|---|
| 1. 模型回传 | 解压到 `pretrained/act_catch2` |
| 2. 配置校验 | 确认 `input_features` 为 `one`/`two` + `state` |
| 3. 启动推理 | `control_robot.py --robot.inference_time=true` |
| 4. 闭环验证 | 从臂自主伸向目标，主臂静止 |

### 启动命令

```bash
python lerobot/scripts/control_robot.py \
  --robot.type=piper \
  --robot.inference_time=true \
  --control.type=record \
  --control.policy.path=/home/shenao/lerobot_piper/pretrained/act_catch2 \
  --control.fps=10 \
  --control.num_episodes=1
```

### 配置校验要点

模型 `config.json` 里的 `input_features` 必须与推理端完全一致：

```json
"observation.images.one": {"shape": [3, 480, 640]},
"observation.images.two": {"shape": [3, 480, 640]},
"observation.state": {"shape": [7]}
```

**任何一处名字或形状不一致，推理时都会直接报错或静默输出错误动作。**

### 推理性能

| 指标 | 数值 |
|---|---|
| 推理设备 | CPU（虚拟机，无 GPU 直通） |
| 单次前向 | 200~400 ms |
| 有效控制频率 | 2~5 Hz（配合 chunk 内插值可达 10 Hz+） |
| 输入 | 2 路 640×480 图像 + 7 维状态 |

### 闭环验证标准

- [ ] 从臂主动伸向目标物体（非手动引导）
- [ ] 主臂全程静止，只提供状态输入
- [ ] 夹爪正常开合
- [ ] 抬升动作完整
- [ ] 无剧烈抖动或失控

## 六、下一步实验设计

### 成功率统计（30 次）

记录表结构：

```csv
ckpt,trial,success,failure_type,duration_s,obj_x_cm,obj_y_cm
50000,1,1,,12.3,-3,2
50000,2,0,miss_grasp,15.1,-2,3
```

失败类型固定四类：

| 类型 | 含义 |
|---|---|
| `no_approach` | 没伸向目标 |
| `miss_grasp` | 到位但夹空 |
| `drop` | 抓起后掉落 |
| `collision` | 撞到物体或桌面 |

### checkpoint 对比

用 `040000` 和 `050000` 各测 15 次，**同一批物体摆放位置**，只改一个参数：

```bash
--control.policy.path=.../checkpoints/040000/pretrained_model
--control.policy.path=.../checkpoints/last/pretrained_model
```

目标：画出「训练 loss 单调下降 vs 真机成功率可能先升后降」的双轴图，定位过拟合拐点。

## 七、成本与时间

| 阶段 | 耗时 | 成本 |
|---|---|---|
| 数据采集（50 条） | 约 2 h | — |
| 数据上传（4.3 GB） | 约 20 min | — |
| 环境搭建 + patch | 约 1 h | 约 2 元 |
| 训练 50k 步 | 2 h 20 min | 约 5 元 |
| 模型回传（182 MB） | 约 5 min | — |
| **合计** | **约 6 h** | **约 7 元** |
