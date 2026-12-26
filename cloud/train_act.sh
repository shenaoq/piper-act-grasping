#!/bin/bash
# AutoDL 上启动 ACT 训练（自动适配 lerobot 参数命名差异）
# 用法: bash train_act.sh
# 可选环境变量: STEPS=50000 BATCH=8 DATA=/root/autodl-tmp/data/catch GPU=0

set -u

WORK=/root/autodl-tmp
ENV=$WORK/envs/act
REPO=$WORK/lerobot_piper
DATA=${DATA:-$WORK/data/catch}
OUT=${OUT:-$WORK/outputs/act_catch}
STEPS=${STEPS:-50000}
BATCH=${BATCH:-8}
JOB=${JOB:-act_catch}

export PATH="$ENV/bin:$PATH"
export CUDA_VISIBLE_DEVICES=${GPU:-0}

if [ ! -f "$REPO/pyproject.toml" ]; then
  echo "找不到代码目录: $REPO，请先运行 setup_autodl.sh"
  exit 1
fi
if [ ! -d "$DATA/meta" ]; then
  echo "找不到数据集: $DATA，请先解压 catch_50ep.tar.gz"
  exit 1
fi

cd $REPO
mkdir -p logs "$OUT"

# 自动探测参数命名：新版用 --training.xxx，旧版用 --xxx
HELP=$(python lerobot/scripts/train.py --help 2>&1)
if echo "$HELP" | grep -q -- "--training.batch_size"; then
  P_BS="--training.batch_size"; P_STEPS="--training.offline_steps"
  P_SAVE="--training.save_freq"; P_NW="--training.num_workers"
  P_AMP="--training.use_amp"
  echo "参数风格: --training.* (新版)"
else
  P_BS="--batch_size"; P_STEPS="--steps"
  P_SAVE="--save_freq"; P_NW="--num_workers"
  P_AMP="--use_amp"
  echo "参数风格: 平铺 (旧版)"
fi

LOG=./logs/${JOB}_$(date +%m%d_%H%M).log

echo "数据集: $DATA"
echo "输出:   $OUT"
echo "步数:   $STEPS | batch: $BATCH"
echo "日志:   $LOG"
echo ""

nohup python lerobot/scripts/train.py \
  --dataset.repo_id=catch \
  --dataset.root=$DATA \
  --policy.type=act \
  --device=cuda \
  $P_BS=$BATCH \
  $P_STEPS=$STEPS \
  $P_SAVE=5000 \
  $P_NW=4 \
  $P_AMP=true \
  --output_dir=$OUT \
  --job_name=$JOB \
  --wandb.enable=false \
  > $LOG 2>&1 &

PID=$!
echo "训练已在后台启动 (PID=$PID)"
echo ""
echo "等待 60 秒后输出日志头部..."
sleep 60
tail -30 $LOG
echo ""
echo "---- 持续查看: tail -f $LOG"
echo "---- 显存监控: watch -n 5 nvidia-smi"
echo "---- 停止训练: kill $PID"
