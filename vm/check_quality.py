#!/usr/bin/env python3
"""数据集质量检查：episode 数、action 有效性、图像信息量"""
import json, glob, os, sys
import numpy as np
import pyarrow.parquet as pq
import cv2

ROOT = "/home/shenao/lerobot_piper/data/catch"
OUTDIR = "/tmp/ds_frames"
os.makedirs(OUTDIR, exist_ok=True)

# ---------- 1. 元信息 ----------
try:
    meta = json.load(open(f"{ROOT}/meta/info.json"))
    print("=== 数据集概览 ===")
    print(f"total_episodes = {meta['total_episodes']}")
    print(f"total_frames   = {meta['total_frames']}")
    print(f"fps            = {meta['fps']}")
except Exception as e:
    print("读取 info.json 失败:", e)
    sys.exit(1)

eps = []
try:
    with open(f"{ROOT}/meta/episodes.jsonl") as f:
        eps = [json.loads(l) for l in f if l.strip()]
except Exception as e:
    print("读取 episodes.jsonl 失败:", e)

print("\n=== 每条 episode ===")
for e in eps:
    n = e["length"]
    tag = "❌ 太短" if n < 30 else ("⚠️ 偏短" if n < 90 else "✅")
    print(f"ep{e['episode_index']:02d}: {n:4d} 帧 ({n/30:5.1f}s) {tag}")

# ---------- 2. 逐 parquet 检查 ----------
files = sorted(glob.glob(f"{ROOT}/data/chunk-000/*.parquet"))
print(f"\n=== parquet 文件：{len(files)} 个 ===")

summary = []
for fp in files:
    try:
        df = pq.read_table(fp).to_pandas()
    except Exception as e:
        print(f"{os.path.basename(fp)}: 读取失败 {e}")
        continue

    ep = int(df["episode_index"].iloc[0]) if "episode_index" in df.columns else -1
    nf = len(df)
    print(f"\n--- ep{ep:02d} ({nf} 帧) ---")

    # action 检查
    if "action" in df.columns:
        act = np.array(df["action"].tolist(), dtype=np.float64)
        if act.ndim == 2:
            std = act.std(axis=0)
            zero_rows = int((act == 0).all(axis=1).sum())
            moved = np.abs(act[-1] - act[0])
            print(f"  action shape  : {act.shape}")
            print(f"  action std    : {np.round(std, 1)}")
            print(f"  全零帧        : {zero_rows}/{nf}")
            print(f"  首尾位移(度)  : {np.round(moved, 1)}")
            # 判断：std 太小说明几乎没动
            if std[0:6].max() < 1.0:
                print("  ⚠️ 警告：关节几乎没有变化（可能没操作机械臂）")
            else:
                print("  ✅ 关节有明显运动")

    # 图像质量
    for cam in ["observation.images.one", "observation.images.two"]:
        if cam not in df.columns:
            continue
        vals = df[cam].tolist()
        idxs = np.linspace(0, max(len(vals) - 1, 0), 8).astype(int)
        variances, means, saved = [], [], 0
        for k, i in enumerate(idxs):
            v = vals[i]
            raw = None
            if isinstance(v, dict) and "bytes" in v:
                raw = v["bytes"]
            elif isinstance(v, (bytes, bytearray)):
                raw = bytes(v)
            if not raw:
                continue
            arr = np.frombuffer(raw, np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            variances.append(float(img.var()))
            means.append(float(img.mean()))
            # 保存中间一帧供人工查看
            if k == 4:
                p = f"{OUTDIR}/ep{ep:02d}_{cam.split('.')[-1]}.jpg"
                cv2.imwrite(p, img, [cv2.IMWRITE_JPEG_QUALITY, 85])
                saved = 1

        if variances:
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
    if total_low / max(total_n, 1) > 0.3:
        print("❌ 低信息帧过多（>30%），建议继续调整相机")
    elif total_low / max(total_n, 1) > 0.15:
        print("⚠️ 低信息帧偏多（15~30%），可接受但建议优化")
    else:
        print("✅ 图像质量良好（低信息帧 <15%）")

valid = [e for e in eps if e["length"] >= 30]
print(f"有效 episode: {len(valid)}/{len(eps)}")
print(f"有效帧总数: {sum(e['length'] for e in valid)}")
print(f"\n样本图已保存到 {OUTDIR}")
