#!/usr/bin/env python3
"""把 4 路相机的数据集裁剪为 2 路：删除重复配置的相机列

背景：采集时 configs.py 里配了 4 个相机名，但实际只有 2 台物理相机，
导致 cam_high == cam_low（完全重复），两个 wrist 是同一路的不同帧。

用法：
    python fix_cameras.py            # 默认保留 cam_high + cam_left_wrist
    python fix_cameras.py --dry-run  # 只看不写
"""
import json
import os
import shutil
import sys

SRC = "/root/autodl-tmp/dataset/catch"
DST = "/root/autodl-tmp/dataset/catch2"

# 保留哪两路：按你肉眼看图的结果改这里
KEEP = [
    "observation.images.cam_high",        # 侧视（全局视角）
    "observation.images.cam_left_wrist",  # 腕部
]
DROP = [
    "observation.images.cam_low",
    "observation.images.cam_right_wrist",
]

DRY = "--dry-run" in sys.argv


def main():
    import pyarrow.parquet as pq

    if not os.path.isdir(SRC):
        sys.exit(f"源数据集不存在: {SRC}")

    print(f"源: {SRC}")
    print(f"目标: {DST}")
    print(f"保留: {KEEP}")
    print(f"删除: {DROP}")

    if DRY:
        f = sorted(os.listdir(f"{SRC}/data/chunk-000"))[0]
        t = pq.read_table(f"{SRC}/data/chunk-000/{f}")
        print("原始列:", t.column_names)
        print("裁剪后列:", [c for c in t.column_names if c not in DROP])
        return

    if os.path.exists(DST):
        print("目标已存在，先删除...")
        shutil.rmtree(DST)

    # 1. parquet 逐文件删列
    os.makedirs(f"{DST}/data/chunk-000", exist_ok=True)
    files = sorted(f for f in os.listdir(f"{SRC}/data/chunk-000") if f.endswith(".parquet"))
    for i, f in enumerate(files):
        t = pq.read_table(f"{SRC}/data/chunk-000/{f}")
        keep_cols = [c for c in t.column_names if c not in DROP]
        pq.write_table(t.select(keep_cols), f"{DST}/data/chunk-000/{f}")
        if (i + 1) % 10 == 0:
            print(f"  parquet {i + 1}/{len(files)}")
    print(f"parquet 完成: {len(files)} 个文件")

    # 2. 复制 meta 并同步删除 features / stats
    shutil.copytree(f"{SRC}/meta", f"{DST}/meta")

    info = json.load(open(f"{DST}/meta/info.json"))
    for d in DROP:
        info["features"].pop(d, None)
    json.dump(info, open(f"{DST}/meta/info.json", "w"), indent=4)
    print("info.json features 已同步")

    stats_path = f"{DST}/meta/stats.json"
    if os.path.exists(stats_path):
        stats = json.load(open(stats_path))
        for d in DROP:
            stats.pop(d, None)
        json.dump(stats, open(stats_path, "w"), indent=4)
        print("stats.json 已同步")

    ep_path = f"{SRC}/meta/episodes_stats.jsonl"
    if os.path.exists(ep_path):
        with open(ep_path) as fin, open(f"{DST}/meta/episodes_stats.jsonl", "w") as fout:
            for line in fin:
                if not line.strip():
                    continue
                obj = json.loads(line)
                if "stats" in obj:
                    for d in DROP:
                        obj["stats"].pop(d, None)
                fout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        print("episodes_stats.jsonl 已同步")

    print(f"\n完成。训练时用: --dataset.root={DST}")


if __name__ == "__main__":
    main()
