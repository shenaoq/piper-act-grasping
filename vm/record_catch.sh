#!/bin/bash
# catch 任务采集脚本（全新重采：先清空旧数据，再从头录 50 条）
source /home/shenao/miniconda3/etc/profile.d/conda.sh
conda activate xjm_piper
cd /home/shenao/lerobot_piper

# 1. 终止残留进程（避免抢 CAN / 占用相机端口）
for p in control_robot cam_view_vm joints_writer; do
    pkill -f "$p" 2>/dev/null && echo "已终止: $p" || true
done
sleep 1

# 2. 清空旧数据（lerobot 不允许追加到已有数据集）
if [ -d /home/shenao/lerobot_piper/data/catch ]; then
    echo "旧数据: $(du -sh /home/shenao/lerobot_piper/data/catch 2>/dev/null | cut -f1)"
    echo -n "旧 episode 数: "
    wc -l < /home/shenao/lerobot_piper/data/catch/meta/episodes.jsonl 2>/dev/null || echo "?"
fi
rm -rf /home/shenao/lerobot_piper/data/catch
sync

# 3. 确认已清空
if [ -d /home/shenao/lerobot_piper/data/catch ]; then
    echo "❌ catch 仍存在，请手动检查"
    exit 1
else
    echo "✅ data/catch 已删除，开始全新采集"
fi

# 4. 日志（供 Windows 端提示音轮询）
rm -f /tmp/record_log.txt

HF_USER=$PWD/data
echo "数据将保存到: ${HF_USER}/catch （目标 50 条）"

python lerobot/scripts/control_robot.py \
  --robot.type=piper \
  --robot.inference_time=false \
  --control.type=record \
  --control.fps=30 \
  --control.single_task="catch" \
  --control.repo_id=${HF_USER}/catch \
  --control.num_episodes=50 \
  --control.warmup_time_s=10 \
  --control.episode_time_s=120 \
  --control.reset_time_s=120 \
  --control.play_sounds=true \
  --control.push_to_hub=false \
  --control.display_cameras=true \
  --control.video=false 2>&1 | tee /tmp/record_log.txt
