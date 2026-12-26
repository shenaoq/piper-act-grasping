#!/bin/bash
# ==============================================================================
# record_catch.sh —— Piper 机械臂 "catch" 抓取任务的数据采集脚本（VM/本机侧运行）
# ------------------------------------------------------------------------------
# 用途：
#   使用 lerobot 的 control_robot.py record 模式，驱动 Piper 机械臂 + 相机采集
#   50 条遥操作示教 episode，输出到 data/catch，作为 ACT 模仿学习的训练数据。
#   本脚本采用「全新重采」策略：先删除旧数据集，再从第 1 条开始重录。
#
# 前置条件：
#   1. conda 环境 xjm_piper 已创建，且已装好 lerobot_piper（piper 分支）及 piper_sdk；
#   2. Piper 机械臂已上电、CAN 口已拉起（can0 已 up），可被控制；
#   3. USB 相机（腕部 + 全局视角）已插好，设备号与 robot 配置一致；
#   4. 仓库路径为 /home/shenao/lerobot_piper，如需改动请同步修改脚本内路径。
#
# 用法：
#   bash record_catch.sh
#   （本脚本未读取外部环境变量，所有参数硬编码在下方命令中）
#
# 预期耗时：
#   单条约 120s 示教 + 120s 复位 ≈ 4 分钟/条，50 条 ≈ 3~3.5 小时（不含人工操作延误）。
#
# 注意事项：
#   - 脚本会 rm -rf 旧数据集，属于破坏性操作，执行前确认无需保留历史数据；
#   - 采集中途若异常退出，重跑脚本会清空已采部分，需一次性录完；
#   - 采集过程会写日志 /tmp/record_log.txt，Windows 端轮询该文件做提示音提醒。
# ==============================================================================

# 加载 conda 到当前 shell（非交互式脚本必须手动 source 才能用 conda activate）
source /home/shenao/miniconda3/etc/profile.d/conda.sh
# 切到已装好 lerobot_piper 的环境
conda activate xjm_piper
# 切到仓库根目录，保证 python lerobot/scripts/control_robot.py 的相对路径可用
cd /home/shenao/lerobot_piper

# ------------------------------------------------------------------------------
# 1. 终止残留进程（避免抢 CAN / 占用相机端口）
#   上一次采集若被 Ctrl+C 或异常中断，control_robot / cam_view_vm / joints_writer
#   可能仍在后台运行：它们会持续占用 CAN 总线和相机设备，导致新进程打不开设备
#   或收到串扰的关节指令。先按进程名 pkill 清理，sleep 1 等内核真正释放句柄。
# ------------------------------------------------------------------------------
for p in control_robot cam_view_vm joints_writer; do
    # pkill 找不到匹配进程时返回非 0，用 && echo / || true 吞掉，避免脚本被误判失败
    pkill -f "$p" 2>/dev/null && echo "已终止: $p" || true
done
sleep 1

# ------------------------------------------------------------------------------
# 2. 清空旧数据（lerobot 不允许追加到已有数据集）
#   lerobot 的 record 只在数据集不存在时新建；若 data/catch 已存在，它不会续写
#   也不会覆盖，而是直接报错或产生 episode 索引错乱。因此必须先整目录删除。
#   删除前先打印旧数据体积和 episode 条数，便于人工确认删的是哪一份数据。
# ------------------------------------------------------------------------------
if [ -d /home/shenao/lerobot_piper/data/catch ]; then
    # 打印旧数据集总大小（du -sh），留档确认
    echo "旧数据: $(du -sh /home/shenao/lerobot_piper/data/catch 2>/dev/null | cut -f1)"
    # 打印旧 episode 数量：episodes.jsonl 一行一条 episode，用 wc -l 统计
    echo -n "旧 episode 数: "
    wc -l < /home/shenao/lerobot_piper/data/catch/meta/episodes.jsonl 2>/dev/null || echo "?"
fi
# 彻底删除旧数据集目录（这是必须的破坏性操作，见上方说明）
rm -rf /home/shenao/lerobot_piper/data/catch
# 刷盘，确保删除落到磁盘，避免后续判断目录是否存在时读到缓存态的中间结果
sync

# ------------------------------------------------------------------------------
# 3. 确认已清空
#   再检查一次目录是否真的不存在：若删除失败（权限/文件被占用），立即退出，
#   绝不带着旧数据继续采集，否则会重演上面的数据集冲突。
# ------------------------------------------------------------------------------
if [ -d /home/shenao/lerobot_piper/data/catch ]; then
    echo "❌ catch 仍存在，请手动检查"
    exit 1
else
    echo "✅ data/catch 已删除，开始全新采集"
fi

# ------------------------------------------------------------------------------
# 4. 日志（供 Windows 端提示音轮询）
#   先删旧日志，再让下面的 tee 重新创建；Windows 端脚本轮询该文件内容，
#   识别到特定关键字就响提示音，提醒操作员「本条录完 / 进入复位阶段」。
# ------------------------------------------------------------------------------
rm -f /tmp/record_log.txt

# 数据集根目录：直接用仓库下的 data 目录，repo_id 会被拼成 data/catch
HF_USER=$PWD/data
echo "数据将保存到: ${HF_USER}/catch （目标 50 条）"

# ------------------------------------------------------------------------------
# 5. 启动采集（这次调用会阻塞，直到 50 条录完或人工 Ctrl+C 中断）
#    各参数作用见行内注释；注意续行符 \ 后面不能再跟任何字符（包括注释），
#    所以参数说明只能写在这里或写在整条命令之前。
# ------------------------------------------------------------------------------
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

# 参数速查（对应上面命令，逐项说明「为什么这样设」）：
#   --robot.type=piper          使用 Piper 机械臂的 robot 实现（lerobot_piper 分支自带）
#   --robot.inference_time=false 采集阶段不做推理/耗时统计，减少无关开销
#   --control.type=record       使用遥操作示教录制模式（另一模式为 replay）
#   --control.fps=30            30 fps 采集，与 ACT 训练常用帧率对齐；过高会撑爆内存/显存
#   --control.single_task=catch 整个数据集只用一个任务描述，ACT 训练时作为语言指令输入
#   --control.repo_id=.../catch 数据集标识（本地路径），后面训练脚本用 dataset.repo_id=catch 对应
#   --control.num_episodes=50   采 50 条 episode，约够 ACT 小规模任务收敛
#   --control.warmup_time_s=10  开录前留 10s 准备时间，便于操作员就位、相机自动曝光稳定
#   --control.episode_time_s=120 单条示教上限 120s，到点自动结束本条
#   --control.reset_time_s=120  条间复位时间 120s：把物体/机械臂复位到初始位后再录下一条
#   --control.play_sounds=true  本地播放提示音，标识开始/结束/复位等阶段
#   --control.push_to_hub=false 不推送 HuggingFace Hub，纯本地数据集（后续打包上传云端）
#   --control.display_cameras=true 实时预览相机画面，便于人工确认取景与对焦
#   --control.video=false       不额外录制视频文件，只保存图像帧（省磁盘、省 IO）
#   2>&1 | tee /tmp/record_log.txt  同时输出到屏幕和日志文件，供 Windows 端轮询
