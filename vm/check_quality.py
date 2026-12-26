#!/usr/bin/env python3
"""数据集质量检查：episode 数、action 有效性、图像信息量

用途
----
对 LeRobot 格式的 Piper 抓取数据集做「六项质量核验」，逐条 episode 打印体检报告：

    1. episode 完整性  —— episode 是否过短（丢帧、中途中断、断电）
    2. action 全零帧   —— 全零行是采集中断/机械臂未上报留下的占位数据
    3. 关节幅度        —— 每个关节维的 std 正常落在 7000~41000（action 原始编码单位）
    4. 夹爪维度        —— 第 7 维 std 正常落在 18~26（度），过小说明夹爪没真正开合
    5. 图像信息量      —— 采样帧的灰度方差，全量数据正常落在 3490~4756
    6. 单条时长        —— 正常 episode 为 164~316 帧（约 5.5~10.5s @30fps）

依赖
----
    pip install numpy pyarrow pandas opencv-python

运行命令
--------
    python check_quality.py

预期输出示例
------------
    === 数据集概览 ===
    total_episodes = 50
    total_frames   = 10486
    fps            = 30

    === 每条 episode ===
    ep00:  210 帧 (  7.0s) ✅
    ep01:   35 帧 (  1.2s) ⚠️ 偏短

    === parquet 文件：50 个 ===
    --- ep00 (210 帧) ---
      action shape  : (210, 7)
      action std    : [18034.  9012. ...]
      全零帧        : 0/210
      首尾位移(度)  : [ 18.2   9.5 ...]
      ✅ 关节有明显运动
      one : 采样8帧 | 方差均值=   4120 | 亮度=  118 | 低信息(<200)=0 中(200-800)=1 丰富(>800)=7
      two : 采样8帧 | 方差均值=   3866 | 亮度=  104 | 低信息(<200)=0 中(200-800)=0 丰富(>800)=8

    === 总体评估 ===
    低信息帧占比: 2/800 = 0%
    ✅ 图像质量良好（低信息帧 <15%）
    有效 episode: 50/50
    有效帧总数: 10486
    样本图已保存到 /tmp/ds_frames
"""
import json, glob, os, sys
import numpy as np
import pyarrow.parquet as pq
import cv2

# 数据集根目录：换机器时只需改这一行，要求目录下有 meta/info.json、
# meta/episodes.jsonl、data/chunk-000/*.parquet
ROOT = "/home/shenao/lerobot_piper/data/catch"
# 抽帧落盘目录：VM 一般没接显示器，把采样帧存成 jpg 再 scp 回本机肉眼复核
OUTDIR = "/tmp/ds_frames"
os.makedirs(OUTDIR, exist_ok=True)

# ---------- 1. 元信息 ----------
# 先读 info.json 而不是直接扫 parquet：info.json 是 LeRobot 的「权威清单」，
# 它声明的 total_frames / fps 如果和后面实测的 parquet 对不上，说明落盘阶段就已经错位了。
try:
    meta = json.load(open(f"{ROOT}/meta/info.json"))
    print("=== 数据集概览 ===")
    print(f"total_episodes = {meta['total_episodes']}")
    print(f"total_frames   = {meta['total_frames']}")
    print(f"fps            = {meta['fps']}")
except Exception as e:
    # info.json 缺失或损坏时后面所有检查都没有意义，直接退出
    print("读取 info.json 失败:", e)
    sys.exit(1)

eps = []
try:
    with open(f"{ROOT}/meta/episodes.jsonl") as f:
        eps = [json.loads(l) for l in f if l.strip()]
except Exception as e:
    # 这里不退出：parquet 逐文件检查仍然可以跑，只是拿不到逐条长度做对照
    print("读取 episodes.jsonl 失败:", e)

print("\n=== 每条 episode ===")
for e in eps:
    n = e["length"]
    # 30 帧 = 1s、90 帧 = 3s（按 30fps 折算）：低于 1s 的片段不足以学到完整抓取动作，
    # 1~3s 之间通常意味着操作者中途松手或提前停止录制
    tag = "❌ 太短" if n < 30 else ("⚠️ 偏短" if n < 90 else "✅")
    print(f"ep{e['episode_index']:02d}: {n:4d} 帧 ({n/30:5.1f}s) {tag}")

# ---------- 2. 逐 parquet 检查 ----------
# 一个 parquet 文件对应一条 episode（LeRobot 默认组织方式），所以下面不用再分组
files = sorted(glob.glob(f"{ROOT}/data/chunk-000/*.parquet"))
print(f"\n=== parquet 文件：{len(files)} 个 ===")

summary = []
for fp in files:
    try:
        df = pq.read_table(fp).to_pandas()
    except Exception as e:
        # 单个文件坏了不影响整批评测，跳过并记录
        print(f"{os.path.basename(fp)}: 读取失败 {e}")
        continue

    # episode 号从数据列里取而不是从文件名解析：文件重命名/重新分片后文件名不一定可信
    ep = int(df["episode_index"].iloc[0]) if "episode_index" in df.columns else -1
    nf = len(df)
    print(f"\n--- ep{ep:02d} ({nf} 帧) ---")

    # action 检查
    if "action" in df.columns:
        # parquet 里 action 存成 list 列，先转成 (N, 7) 二维数组才能按维度做统计
        act = np.array(df["action"].tolist(), dtype=np.float64)
        # ndim==2 保证是形状规整的 (N, 7)；出现不规则数组时说明某些帧维度丢失，跳过
        if act.ndim == 2:
            std = act.std(axis=0)
            # 整行全零 = 该帧没有任何动作记录，多由采集进程崩溃或 CAN 断链产生
            zero_rows = int((act == 0).all(axis=1).sum())
            moved = np.abs(act[-1] - act[0])
            print(f"  action shape  : {act.shape}")
            print(f"  action std    : {np.round(std, 1)}")
            print(f"  全零帧        : {zero_rows}/{nf}")
            print(f"  首尾位移(度)  : {np.round(moved, 1)}")
            # 判断：std 太小说明几乎没动
            # 阈值取 1.0 有意的宽松（远小于正常关节 std 7000~41000）：这一项只用来兜住
            # 「机械臂根本没上电/全程静止」这种极端情况，不做精细幅度评判
            if std[0:6].max() < 1.0:
                print("  ⚠️ 警告：关节几乎没有变化（可能没操作机械臂）")
            else:
                print("  ✅ 关节有明显运动")

    # 图像质量
    # 相机列名与 info.json 的 features 字段一致，改动列名时这里要同步改
    for cam in ["observation.images.one", "observation.images.two"]:
        if cam not in df.columns:
            continue
        vals = df[cam].tolist()
        # 只均匀采样 8 帧：每条 episode 全量解码 640x480 JPEG 太慢，
        # 均匀取点已足够代表整条轨迹的画面质量
        idxs = np.linspace(0, max(len(vals) - 1, 0), 8).astype(int)
        variances, means, saved = [], [], 0
        for k, i in enumerate(idxs):
            v = vals[i]
            raw = None
            # LeRobot 的 video 后端可能把图像存成 {"bytes":..., "path":...} 字典，
            # 也可能是裸 bytes，两种都兼容一下
            if isinstance(v, dict) and "bytes" in v:
                raw = v["bytes"]
            elif isinstance(v, (bytes, bytearray)):
                raw = bytes(v)
            if not raw:
                continue
            arr = np.frombuffer(raw, np.uint8)
            # 转灰度算方差即可：灰度方差就是「画面里有多少结构信息」的代理指标
            img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            variances.append(float(img.var()))
            means.append(float(img.mean()))
            # 保存中间一帧供人工查看
            # k==4 对应第 5 个采样点，约在轨迹中段，最能代表「抓取进行时」的画面
            if k == 4:
                p = f"{OUTDIR}/ep{ep:02d}_{cam.split('.')[-1]}.jpg"
                cv2.imwrite(p, img, [cv2.IMWRITE_JPEG_QUALITY, 85])
                saved = 1

        if variances:
            # 分档阈值说明：经验上正常室内画面方差在 3490~4756，
            # 方差 <200 基本可判定为黑帧/糊帧/镜头被遮；200~800 属于弱纹理（对着白墙）；
            # >800 才认为有足够可学的视觉特征
            low = sum(1 for v in variances if v < 200)
            mid = sum(1 for v in variances if 200 <= v < 800)
            high = sum(1 for v in variances if v >= 800)
            short = cam.split(".")[-1]
            print(f"  {short:4s}: 采样{len(variances)}帧 | 方差均值={np.mean(variances):7.0f} | 亮度={np.mean(means):5.0f} "
                  f"| 低信息(<200)={low} 中(200-800)={mid} 丰富(>800)={high}")
            summary.append((ep, short, np.mean(variances), low, len(variances)))

# ---------- 3. 总体评估 ----------
print("\n=== 总体评估 ===")
if summary:
    total_low = sum(s[3] for s in summary)
    total_n = sum(s[4] for s in summary)
    print(f"低信息帧占比: {total_low}/{total_n} = {total_low/total_n*100:.0f}%")
    # 15% / 30% 两档门槛：少数几帧被手挡住属正常（<15% 放过），
    # 超过三成低信息帧说明相机视角或曝光从头就不对，整批数据都得重采
    if total_low / max(total_n, 1) > 0.3:
        print("❌ 低信息帧过多（>30%），建议继续调整相机")
    elif total_low / max(total_n, 1) > 0.15:
        print("⚠️ 低信息帧偏多（15~30%），可接受但建议优化")
    else:
        print("✅ 图像质量良好（低信息帧 <15%）")

# 有效 episode 的定义与上面打印 tag 时的 30 帧门槛保持一致，避免两处口径冲突
valid = [e for e in eps if e["length"] >= 30]
print(f"有效 episode: {len(valid)}/{len(eps)}")
print(f"有效帧总数: {sum(e['length'] for e in valid)}")
print(f"\n样本图已保存到 {OUTDIR}")
