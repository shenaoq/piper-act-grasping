# 数据采集与质量分析

## 一、采集流程

```
主臂手动示教 ──> CAN 读取关节角 ──> 与双相机图像同步 ──> lerobot 存 parquet
```

### 启动采集

```bash
bash vm/record_catch.sh
```

脚本做了三件事：

1. **清理残留**：`pkill` 掉 `control_robot` / `cam_view_vm` / `joints_writer`，避免抢 CAN 和相机端口
2. **清空旧数据**：lerobot **不支持向已有数据集追加 episode**，必须删掉 `data/catch` 重来
3. **启动录制**：30 fps，50 条，单条上限 120 s，任务名 `catch`

### 关键参数

```bash
--control.fps=30                    # 与相机帧率一致
--control.num_episodes=50
--control.episode_time_s=120        # 单条最大时长，超时自动截断
--control.reset_time_s=120          # 条间复位时间（摆放物体）
--control.push_to_hub=false         # 不推 Hub
--control.single_task="catch"       # 任务语言标签
```

`reset_time_s` 设成 120 s 是为了留足摆放物体的时间，避免手忙脚乱导致数据不完整。

## 二、数据集结构

LeRobot 格式：

```
data/catch/
├── meta/
│   ├── info.json            # 总帧数、fps、features 定义
│   ├── episodes.jsonl       # 每条 episode 的长度与任务
│   ├── episodes_stats.jsonl
│   └── stats.json           # 归一化统计
└── data/chunk-000/
    └── episode_000000.parquet ...
```

每条 parquet 包含：

| 字段 | 形状 | 说明 |
|---|---|---|
| `observation.images.one` | 480×640×3 | 侧视相机 |
| `observation.images.two` | 480×640×3 | 腕部相机 |
| `observation.state` | 7 | 6 关节角 + 夹爪 |
| `action` | 7 | 同上，作为监督目标 |
| `timestamp` | 1 | 相对时间 |
| `episode_index` / `frame_index` / `index` | 1 | 索引 |

## 三、质量核验

### 运行

```bash
python vm/check_quality.py
```

### 六项指标

| 检查项 | 实测结果 | 判定标准 |
|---|---|---|
| episode 完整性 | 50 条，无截断、无空条 | 数量与时长均正常 |
| action 全零帧 | **0 个** | 为 0 才说明采集链路正常 |
| 关节 action 幅度 | 6 维 std 7000~41000（7°~41°） | 无僵住的维度 |
| 夹爪维度（第 7 维） | std 18°~26° | 每条都有开合 |
| 图像方差 | 双相机 3490~4756 | > 1000，无黑帧 |
| 单条时长 | 164~316 帧（5.5~10.5 s） | 覆盖完整动作序列 |

### 动作时序完整性

一条合格的抓取演示应覆盖五个阶段：

```
接近目标 → 夹紧 → 抬升 → 移动到放置点 → 松开
```

核验方法：检查夹爪维度（第 7 维）的**首尾位姿**。如果首帧和末帧夹爪值接近（都是张开或都是闭合），说明动作没做完。

## 四、本次采集结果

| 指标 | 数值 |
|---|---|
| episode 数 | 50 |
| 总帧数 | 10,486 |
| 平均时长 | 7.0 s |
| 时长标准差 | 1.0 s（变异系数 14%） |
| 数据体积 | 4.3 GB（原始 4 路）/ 2.0 GB（裁剪后 2 路） |

**节奏一致性的意义**：ACT 预测未来 100 帧的动作块，如果演示长短差异过大，动作分块边界会很乱。变异系数 14% 说明节奏高度一致，有利于模型学到稳定的分块模式。

## 五、数据清洗

原始数据存在「4 路相机但只有 2 台硬件」的问题（`cam_high` 与 `cam_low` 像素差 0.0）。

```bash
python vm/fix_cameras.py
```

该脚本：

1. 删除重复相机列
2. 保留 `cam_high`（侧视）和 `cam_left_wrist`（腕部）
3. 把列名重命名为 `observation.images.one` / `observation.images.two`
4. 同步更新 `meta/info.json` 的 features
5. 体积 4.1 GB → 2.0 GB

**注意**：三个地方的命名必须一致 —— `info.json` 的 features、parquet 列名、parquet 内嵌 metadata。详见 [05-troubleshooting.md](05-troubleshooting.md#11-typeerror-must-be-called-with-a-dataclass-type)。

## 六、打包上传云端

```bash
tar -czf catch_50ep.tar.gz -C data catch/
# 约 4.3 GB，用 FileZilla / scp 上传到 /root/autodl-tmp/data/
tar -xzf catch_50ep.tar.gz -C /root/autodl-tmp/data/
```

校验解压结果：

```bash
ls /root/autodl-tmp/data/catch/meta/
# 应看到 info.json, episodes.jsonl, stats.json
```

## 七、采集经验

1. **物体位置要有变化**。全部摆在同一个位置，模型学到的只是"复现轨迹"，泛化会很差。建议覆盖工作空间的四个象限。
2. **条间复位要慢**。机械臂回到初始位姿后再摆放物体，避免把上一个动作的余韵录进下一条。
3. **宁可多录几条再筛**。50 条是目标，实际可以录 60 条，把时长异常、动作卡顿的剔掉。
4. **先跑通 1 条再批量**。录第一条后立刻跑 `check_quality.py`，确认链路无误再继续。
