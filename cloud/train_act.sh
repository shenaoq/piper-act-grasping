#!/bin/bash
# ==============================================================================
# train_act.sh —— AutoDL 上后台启动 ACT 策略训练
# ------------------------------------------------------------------------------
# 用途：
#   在 setup_autodl.sh 配好的环境里，用 nohup 后台拉起 lerobot 的 train.py 训练 ACT
#   策略。脚本会自动探测当前 lerobot 版本的参数命名风格（新版 --training.xxx /
#   旧版平铺 --xxx），因此同一份脚本可在不同版本的 lerobot_piper 上直接复用。
#
# 前置条件：
#   1. 已执行过 setup_autodl.sh，$ENV 环境可用、$REPO 代码就位；
#   2. 数据集已解压到 $DATA（必须包含 meta 目录，否则脚本直接退出）；
#   3. GPU 空闲（建议先 nvidia-smi 看一眼，V100S-32GB 上 batch=8 的 ACT 占用约 10~15GB）。
#
# 用法：
#   bash train_act.sh
#
# 可传环境变量（均有默认值，不传就用下面的默认）：
#   STEPS=50000                      训练总步数（offline_steps），默认 50000
#   BATCH=8                          每卡 batch size，默认 8（V100S 32GB 可承受）
#   DATA=/root/autodl-tmp/data/catch 数据集根目录
#   OUT=/root/autodl-tmp/outputs/act_catch  checkpoint / 训练产物输出目录
#   GPU=0                            使用哪张卡（写入 CUDA_VISIBLE_DEVICES）
#   JOB=act_catch                    任务名，同时用于日志文件名前缀
#   示例：STEPS=100000 BATCH=16 GPU=0 bash train_act.sh
#
# 预期耗时：
#   50k 步 / batch 8 ≈ 38 个 epoch，V100S-32GB 上约 2 小时 20 分钟，
#   loss 从 8.643 收敛到 0.061。AutoDL 按 2.3 元/时计费，一轮约 5.4 元。
#
# 注意事项：
#   - 训练在后台 nohup 跑，SSH 断开不影响；但 AutoDL 关机/重置会丢进程与 autodl-tmp 之外的产物；
#   - 每 5000 步存一次 checkpoint（见下方 P_SAVE），显存/磁盘吃紧时可调大间隔；
#   - 脚本启动后只等 60 秒看日志头部，真正的训练进度请用 tail -f 持续观察。
# ==============================================================================

# set -u：未定义变量直接报错，避免路径变量拼错时把产物写到意外位置。
# 同样不加 set -e：训练本身在后台跑，脚本主体失败与否要自己控制。
set -u

# ---------------------------- 路径与训练超参 ----------------------------------
WORK=/root/autodl-tmp                            # AutoDL 数据盘根目录
ENV=$WORK/envs/act                               # setup_autodl.sh 创建的 venv
REPO=$WORK/lerobot_piper                         # lerobot_piper 代码目录
DATA=${DATA:-$WORK/data/catch}                   # 数据集路径（可用环境变量 DATA 覆盖）
OUT=${OUT:-$WORK/outputs/act_catch}               # 训练输出目录（checkpoint、日志）
STEPS=${STEPS:-50000}                            # 总训练步数，默认 50k
BATCH=${BATCH:-8}                                # batch size，默认 8
JOB=${JOB:-act_catch}                            # 任务名，用于 job_name 与日志命名

# 把 venv 的 bin 放到 PATH 最前，保证用的就是配好的那个 python
export PATH="$ENV/bin:$PATH"
# 限定可见 GPU：lerobot 内部按 cuda:0 使用，这里通过环境变量把它映射到指定物理卡
export CUDA_VISIBLE_DEVICES=${GPU:-0}

# ------------------------------------------------------------------------------
# 启动前校验
#   两个最容易出问题的前置条件先检查，避免后台进程起来就死、日志里翻半天才发现：
#   1) 代码目录是否就位（有没有跑过 setup_autodl.sh）；
#   2) 数据集是否含 meta 目录（lerobot 数据集的结构标志，缺了说明没解压/路径写错）。
# ------------------------------------------------------------------------------
if [ ! -f "$REPO/pyproject.toml" ]; then
  echo "找不到代码目录: $REPO，请先运行 setup_autodl.sh"
  exit 1
fi
if [ ! -d "$DATA/meta" ]; then
  echo "找不到数据集: $DATA，请先解压 catch_50ep.tar.gz"
  exit 1
fi

# 切到仓库根目录：train.py 用相对路径 lerobot/scripts/train.py 调用
cd $REPO
# 预建 logs 与输出目录：nohup 重定向和 checkpoint 保存都需要目录已存在
mkdir -p logs "$OUT"

# ------------------------------------------------------------------------------
# 自动探测参数命名：新版用 --training.xxx，旧版用 --xxx
#   为什么必须探测：lerobot 上游在某个版本把训练超参从平铺参数（--batch_size）
#   改成了分组参数（--training.batch_size）。同一份脚本若写死其中一种，在另一个
#   版本上会直接报 "unrecognized arguments" 而无法训练。这里先跑 --help 抓取帮助
#   文本，用 grep 判断是否存在 --training.batch_size，据此切换整组参数名。
#   （注意：这里只探测一次，把 5 个参数名一次性绑定到 P_* 变量，后面统一引用。）
# ------------------------------------------------------------------------------
HELP=$(python lerobot/scripts/train.py --help 2>&1)
if echo "$HELP" | grep -q -- "--training.batch_size"; then
  # 新版命名空间风格
  P_BS="--training.batch_size"; P_STEPS="--training.offline_steps"
  P_SAVE="--training.save_freq"; P_NW="--training.num_workers"
  P_AMP="--training.use_amp"
  echo "参数风格: --training.* (新版)"
else
  # 旧版平铺风格
  P_BS="--batch_size"; P_STEPS="--steps"
  P_SAVE="--save_freq"; P_NW="--num_workers"
  P_AMP="--use_amp"
  echo "参数风格: 平铺 (旧版)"
fi

# 日志文件：logs/<任务名>_<月日_时分>.log，同一任务多次训练不会互相覆盖
LOG=./logs/${JOB}_$(date +%m%d_%H%M).log

# 启动前把关键配置回显一遍，便于事后对照日志确认这次跑的是什么配置
echo "数据集: $DATA"
echo "输出:   $OUT"
echo "步数:   $STEPS | batch: $BATCH"
echo "日志:   $LOG"
echo ""

# ------------------------------------------------------------------------------
# 正式启动训练（后台）
#   用 nohup + & 让训练脱离当前 SSH 会话常驻；stdout/stderr 全部重定向到 $LOG。
#   注意续行符 \ 后不能跟注释，所以各参数含义统一写在下方说明里。
# ------------------------------------------------------------------------------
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

# 参数速查（解释「为什么这样设」）：
#   --dataset.repo_id=catch  与采集时 --control.repo_id=.../catch 的末尾名保持一致，
#                            lerobot 用 repo_id 作为数据集标识去找/校验本地数据；
#   --dataset.root=$DATA     真正的本地数据路径，配合 repo_id 定位 meta/info.json 等；
#   --policy.type=act        使用 ACT（Action Chunking Transformer）策略；
#   --device=cuda            在 GPU 上训练（V100S-32GB）；
#   $P_BS=$BATCH             batch size，8 是 V100S 32GB 上的稳妥值；
#   $P_STEPS=$STEPS          总训练步数 50k ≈ 38 个 epoch；
#   $P_SAVE=5000             每 5000 步存一次 checkpoint，中途可断点/挑最优；
#   $P_NW=4                  dataloader 4 个 worker，兼顾 IO 吞吐与内存；
#   $P_AMP=true              开启混合精度，V100 上明显提速且几乎不影响精度；
#   --output_dir=$OUT        checkpoint 与训练状态输出目录；
#   --job_name=$JOB          任务名，用于子目录命名与日志标识；
#   --wandb.enable=false     关掉 wandb 联网上报（AutoDL 上省去登录与网络请求）；
#   > $LOG 2>&1 &            日志写入文件，且放到后台运行。

# $! 取上一条后台命令的 PID，后续可用它 kill 掉训练
PID=$!
echo "训练已在后台启动 (PID=$PID)"
echo ""
# 等 60 秒：足够 torch 完成初始化并打印前几十行日志（数据加载、模型结构、首轮 loss），
# 这样启动脚本结束时就能当场看到是否报错，而不用事后翻日志。
echo "等待 60 秒后输出日志头部..."
sleep 60
tail -30 $LOG
echo ""
# 训练通常要跑 2 小时以上，这些是最常用的运维命令
echo "---- 持续查看: tail -f $LOG"
echo "---- 显存监控: watch -n 5 nvidia-smi"
echo "---- 停止训练: kill $PID"
