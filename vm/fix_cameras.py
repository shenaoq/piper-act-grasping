#!/usr/bin/env python3
"""把 4 路相机的数据集裁剪为 2 路：删除重复配置的相机列

背景：采集时 configs.py 里配了 4 个相机名，但实际只有 2 台物理相机，
导致 cam_high == cam_low（完全重复），两个 wrist 是同一路的不同帧。

判定依据（为什么不是靠肉眼看）：对两个相机列逐帧取出 JPEG、解码成像素矩阵后
做逐像素比对，像素差为 0.0 才判定「同一台相机被重复配置」——颜色、光照、
噪声这些因素对同一帧的两个解码结果完全一致，只有同一路视频流才会出现 0 差异；
真两台相机哪怕对着同一场景，噪声也一定让差值非零。

用途
----
按人工确认后的 KEEP / DROP 名单，把 LeRobot 数据集里多余相机列彻底删掉，
保证「info.json 的 features、parquet 列名、parquet 内嵌的 huggingface metadata」
三处命名一致，否则下游加载会报 `TypeError: Must be called with a dataclass type`。

依赖
----
    pip install pyarrow pandas

用法
----
    python fix_cameras.py            # 默认保留 cam_high + cam_left_wrist
    python fix_cameras.py --dry-run  # 只看不写

预期输出示例
------------
    python fix_cameras.py --dry-run
    源: /root/autodl-tmp/dataset/catch
    目标: /root/autodl-tmp/dataset/catch2
    保留: ['observation.images.cam_high', 'observation.images.cam_left_wrist']
    删除: ['observation.images.cam_low', 'observation.images.cam_right_wrist']
    原始列: ['action', 'observation.images.cam_high', 'observation.images.cam_low',
             'observation.images.cam_left_wrist', 'observation.images.cam_right_wrist', ...]
    裁剪后列: ['action', 'observation.images.cam_high', 'observation.images.cam_left_wrist', ...]

    python fix_cameras.py
    parquet 10/50
    ...
    parquet 完成: 50 个文件
    info.json features 已同步
    stats.json 已同步
    episodes_stats.jsonl 已同步

    完成。训练时用: --dataset.root=/root/autodl-tmp/dataset/catch2
"""
import json
import os
import shutil
import sys

SRC = "/root/autodl-tmp/dataset/catch"
DST = "/root/autodl-tmp/dataset/catch2"

# 保留哪两路：按你肉眼看图的结果改这里
# 必须严格保留 2 项且与 DROP 互补，否则裁剪后 features 与真实物理相机数就对不上
KEEP = [
    "observation.images.cam_high",        # 侧视（全局视角）
    "observation.images.cam_left_wrist",  # 腕部
]
# 需要删除的列：cam_low 与 cam_high 像素差 0.0（重复配置），cam_right_wrist 是左腕的重复流
DROP = [
    "observation.images.cam_low",
    "observation.images.cam_right_wrist",
]

# 试运行开关：用命令行参数而非环境变量，避免远程 shell 环境变量丢失时误写入数据
DRY = "--dry-run" in sys.argv


def main():
    """裁剪数据集相机列，把 SRC 复制成只含 KEEP 两路相机的 DST。

    参数:
        无（路径与开关取自模块级常量 SRC / DST / KEEP / DROP / DRY）

    返回:
        None。副作用是写出整个 DST 目录；--dry-run 模式下只打印列名、不落盘。
    """
    import pyarrow.parquet as pq

    if not os.path.isdir(SRC):
        sys.exit(f"源数据集不存在: {SRC}")

    print(f"源: {SRC}")
    print(f"目标: {DST}")
    print(f"保留: {KEEP}")
    print(f"删除: {DROP}")

    if DRY:
        # 只读第一个 parquet 的头信息来核对列名，不解析整份数据，几毫秒即可返回
        f = sorted(os.listdir(f"{SRC}/data/chunk-000"))[0]
        t = pq.read_table(f"{SRC}/data/chunk-000/{f}")
        print("原始列:", t.column_names)
        print("裁剪后列:", [c for c in t.column_names if c not in DROP])
        return

    # 先清空目标目录：pyarrow 写文件不会自动覆盖已有文件，
    # 残留的旧 parquet 会让新老数据混在一起，出现 episode 数翻倍
    if os.path.exists(DST):
        print("目标已存在，先删除...")
        shutil.rmtree(DST)

    # 1. parquet 逐文件删列
    os.makedirs(f"{DST}/data/chunk-000", exist_ok=True)
    files = sorted(f for f in os.listdir(f"{SRC}/data/chunk-000") if f.endswith(".parquet"))
    for i, f in enumerate(files):
        t = pq.read_table(f"{SRC}/data/chunk-000/{f}")
        # 用 select 只挑保留列：行数、行顺序、episode_index 全部原样搬运，
        # 保证 episode 长度与 episodes.jsonl 里记录的一致
        keep_cols = [c for c in t.column_names if c not in DROP]
        pq.write_table(t.select(keep_cols), f"{DST}/data/chunk-000/{f}")
        # 每 10 个文件打一次进度：50 个 parquet 处理约十几秒，没有进度提示容易以为卡死
        if (i + 1) % 10 == 0:
            print(f"  parquet {i + 1}/{len(files)}")
    print(f"parquet 完成: {len(files)} 个文件")

    # 2. 复制 meta 并同步删除 features / stats
    shutil.copytree(f"{SRC}/meta", f"{DST}/meta")

    # 必须同步删 features：LeRobot 构建数据集 schema 时以 info.json 的 features 为准，
    # 若 features 里还留着已被删除的相机列，就会按不存在的列去实例化 dataclass，
    # 直接抛 `TypeError: Must be called with a dataclass type`（这也是三处命名必须一致的根因）
    info = json.load(open(f"{DST}/meta/info.json"))
    for d in DROP:
        info["features"].pop(d, None)
    json.dump(info, open(f"{DST}/meta/info.json", "w"), indent=4)
    print("info.json features 已同步")

    # stats.json 保存全局归一化用的 mean/std：残留已删列的统计量本身无害，
    # 但会让人误以为这些相机还在，且按 features 遍历取 stats 的代码可能 KeyError
    stats_path = f"{DST}/meta/stats.json"
    if os.path.exists(stats_path):
        stats = json.load(open(stats_path))
        for d in DROP:
            stats.pop(d, None)
        json.dump(stats, open(stats_path, "w"), indent=4)
        print("stats.json 已同步")

    # episodes_stats.jsonl 是逐条 episode 的归一化统计，同样需要把已删相机的键清掉。
    # 逐行流式处理（不整体 load）是为了 50 条大 JSON 时不把内存打满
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
