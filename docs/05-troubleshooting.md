# 问题排查手册

本项目从零搭建到真机跑通，累计遇到 **20+ 个问题**。本文按层次整理：虚拟化 → 机械臂与 CAN → 数据集格式 → 依赖与云端 → 其他。

---

## 一、虚拟化与相机

### 1. VMware 无法启用 USB 3.1

**现象**：虚拟机设置里 USB 兼容性改成 3.1 时提示「无可用热插拔插槽」，或改完不生效。

**根因**：USB 控制器版本只能在虚拟机**关机状态**下修改，运行中热改会失败。

**解决**：
1. 完全关闭虚拟机（不是挂起）
2. 编辑虚拟机设置 → USB 控制器 → USB 兼容性 → **USB 3.1**
3. 确认「显示所有 USB 输入设备」已勾选
4. 开机后重新插拔相机

### 2. RealSense 在 VMware 下频繁掉线

**现象**：采集中途报 `-EPROTO`、`-71`、`xHCI host controller not responding`，相机会突然消失。

**根因**：VMware 的 USB 3.0 直通在持续高带宽（双路 640×480@30fps）下不稳定，属已知限制。

**解决**：放弃 USB 直通，改为 **Windows 宿主机推流 + 虚拟机内网拉流**。
- 宿主机跑 `windows/cam_stream_server.py`
- 虚拟机用 `vm/tcp_camera.py` 拉流
- 带宽仅 6 Mbps，走 NAT 网络完全够用

详见 [02-camera-streaming.md](02-camera-streaming.md)。

### 3. 两台 RealSense 抢同一设备

**现象**：启动第二个相机进程时报设备被占用，或两路画面完全相同。

**根因**：`rs.config()` 未指定序列号时，SDK 会分配「第一个可用设备」，两个进程都拿到同一台。

**解决**：用序列号显式绑定。

```python
config = rs.config()
config.enable_device("263122076193")   # 必须指定
config.enable_stream(rs.stream.color, 640, 480, rs.format.bgr8, 30)
```

查看序列号：`rs-enumerate-devices -s` 或 `windows/cam_view.py`。

### 4. 双相机同时开深度流带宽不足

**现象**：两台 D435 都开 RGB + Depth 时丢帧严重。

**解决**：本项目只用 RGB 流（ACT 不需要深度），`config.enable_stream(rs.stream.color, ...)` 单流即可，带宽立刻下降。

---

## 二、机械臂与 CAN

### 5. `GetArmJointMsgs()` 解析异常

**现象**：`piper_sdk` 0.7.x 调用 `GetArmJointMsgs()` 返回的关节值全 0 或跳变。

**根因**：新版 SDK 的消息结构体字段变更，旧解析路径失效。

**解决**：绕开 SDK 封装，用 `python-can` 直接监听关节反馈帧。

```python
# 关节反馈 CAN ID：0x2A5 / 0x2A6 / 0x2A7
# 每个 ID 承载 2 个关节，16 位有符号整数，单位 0.001°
```

见 `vm/raw_can_watch.py`。

### 6. 动作下发后机械臂不动，或幅度小 1000 倍

**现象**：发出的角度值机械臂几乎不响应。

**根因**：Piper SDK 的 `write()` 使用**毫度制**（0.001°），而 lerobot 内部使用**度**。

**解决**：写入前乘 1000。

```python
raw = int(value_deg * 1000)
```

见 `vm/motors_piper.py` 的 `write()` 实现。

### 7. 使能/失能不稳定

**现象**：`safe_disable_position()` 报参数错误，或使能后机械臂抖动。

**解决**：修正参数签名，并在使能后加 0.5 s 等待再读状态。见 `vm/enable_and_read.py`、`vm/disable_arm.py`。

### 8. CAN 总线完全静默

**检查顺序**：

```bash
# 1. 适配器是否识别
lsusb | grep -i candle
ip link show can0

# 2. 总线是否 up（1 Mbps）
sudo ip link set can0 down
sudo ip link set can0 up type can bitrate 1000000

# 3. 是否有流量
candump can0
```

**接线**：candleLight 接**主臂 IN/CAN1**，主从级联线接 **OUT/CAN2**。这两个口物理隔离，接错则总线静默、`candump` 无任何输出。

### 9. 采集中断后无法重新开始

**现象**：第二次运行时提示数据集已存在或端口被占用。

**解决**：采集脚本开头先清理残留进程并删除旧数据集。

```bash
for p in control_robot cam_view_vm joints_writer; do pkill -f "$p"; done
rm -rf data/catch
```

见 `vm/record_catch.sh`。**注意 lerobot 不支持向已有数据集追加 episode。**

---

## 三、数据集格式

### 10. 数据集出现 4 路相机，但只有 2 台硬件

**现象**：`meta/info.json` 里有 `cam_high` / `cam_low` / `cam_left_wrist` / `cam_right_wrist` 四路。

**定位**：逐像素比对，`cam_high` 与 `cam_low` 差值为 **0.0** —— 同一台相机被重复配置。

**解决**：裁剪为 2 路真实视角，数据体积 4.1 GB → 2.0 GB。

```bash
python vm/fix_cameras.py
```

### 11. `TypeError: Must be called with a dataclass type or instance`

**现象**：云端加载数据集时 dataclass 解析崩溃，**降级三个 datasets 版本仍然复现**。

**根因**（本次最隐蔽的坑）：parquet 文件内嵌的 `huggingface` metadata 里 feature 名写的是 `one` / `two`，但实际列名是 `cam_high` / `cam_left_wrist`。名字对不上，解析器拿到错误类型。

**解决**：把列名对齐为 metadata 中声明的名字。

```python
import pyarrow.parquet as pq
t = pq.read_table(path)
t = t.rename_columns(["observation.images.one", "observation.images.two", ...])
```

**经验**：LeRobot 数据集有 **三处命名必须完全一致**：
1. `meta/info.json` 的 `features`
2. parquet 文件的**列名**
3. parquet 内嵌的 `huggingface` metadata

少对一处就会报看起来毫无关联的错误。

### 12. `FileNotFoundError: meta/stats.json`

**现象**：加载旧数据集时报 stats 文件缺失。

**解决**：脚本里做容错，缺失时跳过归一化统计。

```python
stats_path = os.path.join(root, "meta", "stats.json")
if os.path.exists(stats_path):
    ...
```

### 13. 如何判断数据能不能用来训练

`vm/check_quality.py` 输出六项指标，全部通过即可训练：

| 检查项 | 通过标准 |
|---|---|
| episode 完整性 | 无截断、无空条 |
| action 全零帧 | 0 个 |
| 关节幅度 | 6 维 std 均 > 0，无僵住维度 |
| 夹爪维度 | std > 15°，每条都有开合 |
| 图像方差 | > 1000，无黑帧 |
| 动作时序 | 覆盖接近—夹紧—抬升—放置—松开 |

---

## 四、依赖与云端环境

### 14. `datasets` / `pyarrow` / `numpy` 版本连锁冲突

**现象**：`pip install -e .` 后启动训练，在数据加载阶段报各种深层错误。

**根因**：`lerobot_piper` 是 2024 年的代码，锁定的是 `torch 2.x + datasets 2.19 + pyarrow 15` 组合。直接装会拉到最新版，触发连锁不兼容。

**解决**：锁定组合。

```bash
pip install "datasets==2.19.0" "pyarrow==15.0.2" "numpy==1.26.0"
```

`numpy` 必须锁 1.26，2.x 会破坏 numba 与 torch 的部分接口。

### 15. 本地数据集仍触发 Hub 校验

**现象**：完全离线的本地数据集，加载时报 `ConnectionError` 或 `RepositoryNotFoundError`。

**根因**：lerobot 的 `get_safe_version()` 无条件访问 HF Hub 查询版本。

**解决**：patch 该函数直接返回。

```python
def get_safe_version(repo_id, version):
    return version      # 跳过远程校验
```

### 16. `TypeError: stack(): argument 'tensors' must be tuple of Tensors, not Column`

**解决**：把 `torch.stack(Column)` 改为 `np.array()` 再转 tensor。

### 17. `RuntimeError: Could not infer dtype of dict`

**现象**：`lerobot/common/datasets/utils.py:271` 报错。

**根因**：图像在 parquet 中以 **bytes** 存储，`hf_transform_to_torch` 未做解码。

**解决**：patch 增加 dict 分支。

```python
if isinstance(v, dict) and "bytes" in v:
    img = Image.open(io.BytesIO(v["bytes"])).convert("RGB")
    return torch.from_numpy(np.array(img)).permute(2, 0, 1).float() / 255.0
```

### 18. `pyav` 安装失败

**现象**：`pip install -e .` 编译 `av` 时报错。

**解决**：从 `pyproject.toml` 移除 `pyav>=12.0.5`，改为手动安装。

```bash
pip install av
```

### 19. `httpcore.ConnectError: [Errno 99] Cannot assign requested address`

**根因**：代理环境变量残留，导致连不上 HF。

**解决**：

```bash
unset http_proxy https_proxy all_proxy
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
```

### 20. conda 安装 403

**解决**：换国内镜像或改用 venv。本项目最终使用 **venv**（Python 3.10.8），避开了 conda 的网络问题。

### 21. GPU 利用率 0% 是不是卡死了

**不一定**。lerobot 每次存 checkpoint（默认 5000 步）时会有几秒到十几秒的 GPU 空闲，`nvidia-smi` 显示 0%。

**判断方法**：看日志时间戳是否继续推进，而不是看 GPU 瞬时占用。

```bash
tail -f logs/act_catch_*.log     # 看 step 是否增长
```

---

## 五、部署与推理

### 22. 推理启动后机械臂不动

**检查清单**：

1. `--robot.inference_time=true` 是否设置
2. 模型 `input_features` 的相机名（`observation.images.one/two`）是否与推理端配置**完全一致**
3. CAN 总线是否 up、机械臂是否已使能
4. 相机拉流是否正常（先用 `cam_view_vm.py` 看两路画面）

### 23. 推理频率只有 2~5 Hz

**这是正常的**。虚拟机无 GPU 直通，52M 参数模型在 CPU 上单次前向约 200~400 ms。

**缓解**：`n_action_steps=100`，一次前向执行 100 步动作，实际控制仍可达 10 Hz 以上（动作块内插值执行）。

---

## 六、经验总结

1. **先验证最小闭环，再追求性能**。相机能出图 → 关节能读 → 能录一条 → 能训 1000 步 → 能推理，每一步单独验证。
2. **报错信息经常指向错误的方向**。`dataclass TypeError` 的真凶是 parquet 列名，不是 datasets 版本。
3. **版本锁定比升级更省时间**。2024 年的代码配 2024 年的依赖。
4. **数据质量比数量重要**。50 条高质量演示胜过 200 条随手录的。
