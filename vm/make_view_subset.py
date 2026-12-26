# -*- coding: utf-8 -*-
"""多视角消融实验的数据集裁剪工具。

用途
----
从双相机抓取数据集（observation.images.one = 侧视，observation.images.two = 腕部）
零成本派生出单相机子集，用于「视角配置对抓取性能的影响」对照实验。
不需要重新采集数据，只做列裁剪。

派生出的三组数据
----------------
    A 组：双相机       one + two   （原始数据，无需裁剪）
    B 组：仅腕部       two
    C 组：仅侧视       one

用法
----
    # 生成仅腕部子集
    python make_view_subset.py \
        --src /root/autodl-tmp/data/catch \
        --dst /root/autodl-tmp/data/catch_wrist \
        --keep two

    # 生成仅侧视子集
    python make_view_subset.py \
        --src /root/autodl-tmp/data/catch \
        --dst /root/autodl-tmp/data/catch_side \
        --keep one

    # 目标已存在时加 --overwrite 覆盖
    python make_view_subset.py ... --overwrite

依赖
----
    pyarrow（读写 parquet）、标准库 json / shutil / argparse

为什么不能只删 info.json 的字段
--------------------------------
LeRobot 数据集有「三处命名」必须保持一致，少对一处就会报
`TypeError: Must be called with a dataclass type or instance`：
    1. meta/info.json         的 features
    2. parquet 文件的列名
    3. parquet 内嵌的 b"huggingface" metadata 里的 features
本项目历史上就因为第 3 处没同步而排查了很久，所以本脚本三处一起改。

设计取舍
--------
保留的列**不改名**（仍是 observation.images.one / observation.images.two），
只把不用的列删掉。这样推理端的 camera 配置只需删除对应项，无需重命名，
减少出错概率。若需要改名，请另写映射，不要在此脚本里混做。
"""

import argparse
import glob
import json
import os
import shutil
import sys

import pyarrow as pa
import pyarrow.parquet as pq

IMAGE_PREFIX = "observation.images."


def parse_args():
    ap = argparse.ArgumentParser(
        description="从双相机 LeRobot 数据集裁剪出单相机子集（多视角消融实验用）"
    )
    ap.add_argument("--src", required=True, help="源数据集根目录（含 meta/ 与 data/）")
    ap.add_argument("--dst", required=True, help="目标数据集根目录，不存在会自动创建")
    ap.add_argument(
        "--keep",
        required=True,
        help="要保留的相机后缀，逗号分隔。例如 two（仅腕部）、one（仅侧视）、one,two（全保留）",
    )
    ap.add_argument(
        "--overwrite",
        action="store_true",
        help="目标目录已存在时删除重建（默认拒绝，避免误删）",
    )
    return ap.parse_args()


def validate(src):
    """检查源目录是否符合 LeRobot 结构，避免在错误路径上白跑一遍。"""
    need = [
        os.path.join(src, "meta", "info.json"),
        os.path.join(src, "meta", "episodes.jsonl"),
        os.path.join(src, "data"),
    ]
    for p in need:
        if not os.path.exists(p):
            sys.exit("源数据集结构不完整，缺少: %s" % p)


def is_dropped(key, keep):
    """判断某个 feature 键是否要删除。

    先按前缀筛选出图像列，再取最后一段与 keep 集合比对。
    非图像列（action / observation.state / timestamp ...）一律保留。
    """
    if not key.startswith(IMAGE_PREFIX):
        return False
    suffix = key[len(IMAGE_PREFIX):]
    return suffix not in keep


def patch_info_json(dst, keep):
    """改写 meta/info.json：从 features 中移除不用的相机。

    注意 total_frames / total_episodes 保持不变 —— 裁剪是删列不是删帧，
    数据条数和时序长度完全不变。
    """
    path = os.path.join(dst, "meta", "info.json")
    with open(path, encoding="utf-8") as f:
        info = json.load(f)

    removed = [k for k in list(info["features"]) if is_dropped(k, keep)]
    for k in removed:
        del info["features"][k]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(info, f, indent=4, ensure_ascii=False)

    return removed


def patch_stats_json(dst, keep):
    """改写 meta/stats.json（若存在）：移除对应相机的统计项。

    本项目的数据集没有 stats.json（旧版 lerobot 不一定生成），
    所以这里做存在性判断，缺失时静默跳过。
    """
    path = os.path.join(dst, "meta", "stats.json")
    if not os.path.exists(path):
        return False

    with open(path, encoding="utf-8") as f:
        stats = json.load(f)

    for k in list(stats):
        if is_dropped(k, keep):
            del stats[k]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=4, ensure_ascii=False)
    return True


def patch_parquet(src_file, dst_file, keep):
    """裁剪单个 parquet：删列 + 同步内嵌 metadata。

    关键点：pyarrow 的 schema.metadata 里有一个 b"huggingface" 键，内容是
    {"info": {"features": {...}}} 结构。删列之后必须把这里的 features 一起删掉，
    否则 datasets 解析时会因为「metadata 声明的列在表里不存在」而崩溃。
    """
    table = pq.read_table(src_file)

    drop_cols = [c for c in table.column_names if is_dropped(c, keep)]
    if drop_cols:
        table = table.select([c for c in table.column_names if c not in drop_cols])

    md = dict(table.schema.metadata or {})
    if b"huggingface" in md:
        hf = json.loads(md[b"huggingface"])
        feats = hf.get("info", {}).get("features", {})
        for k in drop_cols:
            feats.pop(k, None)
        md[b"huggingface"] = json.dumps(hf, ensure_ascii=False).encode("utf-8")
        table = table.replace_schema_metadata(md)

    os.makedirs(os.path.dirname(dst_file), exist_ok=True)
    pq.write_table(table, dst_file)
    return drop_cols


def copy_meta(src, dst):
    """复制 meta 目录（info.json / episodes.jsonl / tasks.jsonl 等）。

    info.json 与 stats.json 稍后会被 patch 覆盖。
    """
    shutil.copytree(os.path.join(src, "meta"), os.path.join(dst, "meta"))


def main():
    args = parse_args()
    src = os.path.abspath(args.src)
    dst = os.path.abspath(args.dst)

    validate(src)

    keep = {x.strip() for x in args.keep.split(",") if x.strip()}
    if not keep:
        sys.exit("--keep 不能为空")

    # 目标目录处理：默认拒绝覆盖，防止误删已生成的实验数据
    if os.path.exists(dst):
        if not args.overwrite:
            sys.exit("目标已存在，加 --overwrite 才会覆盖: " + dst)
        shutil.rmtree(dst)
    os.makedirs(dst, exist_ok=True)

    print("源数据集:", src)
    print("目标目录:", dst)
    print("保留相机:", sorted(keep))

    # 1) meta
    copy_meta(src, dst)
    removed = patch_info_json(dst, keep)
    has_stats = patch_stats_json(dst, keep)

    # 2) 逐 parquet 裁剪
    files = sorted(
        glob.glob(os.path.join(src, "data", "**", "*.parquet"), recursive=True)
    )
    if not files:
        sys.exit("源数据集里没有 parquet 文件")

    total_in = total_out = 0
    for i, p in enumerate(files, 1):
        rel = os.path.relpath(p, src)
        out = os.path.join(dst, rel)
        patch_parquet(p, out, keep)
        total_in += os.path.getsize(p)
        total_out += os.path.getsize(out)
        if i % 10 == 0 or i == len(files):
            print("  已处理 %d/%d 个 parquet" % (i, len(files)))

    # 3) 汇总
    print("")
    print("完成")
    print("  删除的相机列 :", removed if removed else "（无）")
    print("  处理 parquet : %d 个" % len(files))
    print("  体积         : %.2f GB -> %.2f GB" % (total_in / 1024**3, total_out / 1024**3))
    print("  stats.json   :", "已同步" if has_stats else "源数据无此文件，跳过")
    print("")
    print("训练时把 --dataset.root 指向该目录即可：")
    print("  --dataset.root=%s" % dst)


if __name__ == "__main__":
    main()
