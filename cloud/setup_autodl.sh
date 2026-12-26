#!/bin/bash
# ==============================================================================
# setup_autodl.sh —— AutoDL 云主机上的一键环境配置（ACT 训练环境）
# ------------------------------------------------------------------------------
# 用途：
#   在一台全新的 AutoDL 实例（Tesla V100S-32GB，约 2.3 元/时）上，从零搭好
#   lerobot_piper 的 ACT 训练环境：系统库 → Python venv → PyTorch → 拉代码 →
#   修 pyav 依赖 → 装 lerobot 及其依赖 → 环境自检。
#
# 前置条件：
#   1. AutoDL 实例已开机，网络可用（脚本只用阿里云 pypi 镜像 + torch 官方 cu124 源）；
#   2. 本脚本已上传到 /root/autodl-tmp/（数据盘，关机不丢，重装系统也能保留）；
#   3. 数据集 catch_50ep.tar.gz 已解压到 $WORK/data/catch（否则第 7 步自检会提示）。
#
# 用法：
#   bash setup_autodl.sh                    # 数据集用默认路径 /root/autodl-tmp/data/catch
#   bash setup_autodl.sh /root/autodl-tmp/data/其他路径   # 位置参数 1 = 数据集路径
#
# 预期耗时：
#   全新机器约 15~25 分钟（大部分时间花在下载 torch/torchvision，约 2~3GB）。
#
# 注意事项：
#   - 脚本是幂等的：重复执行会跳过已完成的步骤（venv/torch/代码目录已存在则跳过）；
#   - 依赖版本必须严格锁定：datasets==2.19.0 + pyarrow==15.0.2 + numpy==1.26.0，
#     任意一个版本不对都会引发连锁不兼容（详见各步骤注释）；
#   - 全程不要用 root 系统 python 装包，一律用 $ENV 这个独立 venv，避免污染镜像。
# ==============================================================================

# set -u：引用未定义变量时直接报错退出，避免变量名写错时静默跑出错误路径。
# 这里刻意不加 set -e / set -o pipefail，因为个别步骤（如 apt、git clone 重试）允许失败，
# 由脚本里的 if / || 自行兜底处理。
set -u

# ---------------------------- 路径与镜像常量 ----------------------------------
WORK=/root/autodl-tmp                    # AutoDL 数据盘根目录（大容量、关机保留）
ENV=$WORK/envs/act                       # 独立 Python venv，所有依赖装在这里
REPO=$WORK/lerobot_piper                 # lerobot_piper 代码目录（piper 分支）
MIRROR=https://mirrors.aliyun.com/pypi/simple/          # 阿里云 pypi 镜像，国内快
TORCH_INDEX=https://download.pytorch.org/whl/cu124      # torch 官方 cu124 wheel 源
DATA=${1:-$WORK/data/catch}              # 数据集路径：优先取位置参数 1，否则用默认值

# ------------------------------------------------------------------------------
# [1/7] 系统依赖
#   ffmpeg   —— lerobot/av 解码视频帧、以及数据集里 mp4 的读写都依赖它；
#   libgl1 / libglib2.0-0 —— opencv-python 的运行时库，缺了 import cv2 会直接报错；
#   unzip    —— 解压上传的数据集压缩包。
#   这一步失败通常不致命（镜像多半已自带），所以用 && / || 只做提示、不中断脚本。
# ------------------------------------------------------------------------------
echo "=========== [1/7] 系统依赖 ==========="
apt-get update -qq 2>/dev/null
apt-get install -y -qq ffmpeg libgl1 libglib2.0-0 unzip 2>/dev/null && echo "系统库 OK" || echo "系统库安装失败（可忽略，后续若报错再补）"

# ------------------------------------------------------------------------------
# [2/7] Python 环境
#   用 venv 而不是 conda：AutoDL 自带 miniconda，但新建 venv 更轻、更干净，
#   也方便直接 source $ENV/bin/activate 进入。
#   用 [ ! -x "$ENV/bin/python" ] 判断是否已建好，保证幂等（重跑不会重建覆盖）。
# ------------------------------------------------------------------------------
echo "=========== [2/7] Python 环境 ==========="
if [ ! -x "$ENV/bin/python" ]; then
  # 用 miniconda 自带的 python 创建虚拟环境（AutoDL 镜像里固定在这个路径）
  /root/miniconda3/bin/python -m venv "$ENV"
  echo "已创建 venv: $ENV"
else
  echo "venv 已存在: $ENV"
fi
# 把 venv 的 bin 放到 PATH 最前面，之后所有 python/pip 都指向这个环境
export PATH="$ENV/bin:$PATH"
# 升级 pip：老版本 pip 解析依赖树能力差，容易装出互相冲突的版本组合
python -m pip install --upgrade pip -i $MIRROR -q
# 打印 python / pip 版本，便于排查「装到了系统 python」这类问题
echo "Python: $(python -V 2>&1) | pip: $(pip -V | cut -d' ' -f2)"

# ------------------------------------------------------------------------------
# [3/7] PyTorch
#   先试 import torch：已装好就跳过（幂等 + 省 2~3GB 下载）。
#   --index-url 指向 cu124 wheel 源，--extra-index-url 指向阿里云补依赖包，
#   这样既能拿到 CUDA 版 torch，又不会被官方源拖慢。
# ------------------------------------------------------------------------------
echo "=========== [3/7] PyTorch ==========="
if python -c "import torch" 2>/dev/null; then
  echo "torch 已安装: $(python -c 'import torch;print(torch.__version__)')"
else
  echo "开始安装 torch (约 2~3GB)..."
  pip install torch torchvision --index-url $TORCH_INDEX --extra-index-url $MIRROR
fi
# 关键自检：CUDA 不可用说明装成了 CPU 版 torch，后面训练会慢到不可接受，必须在这里发现
python -c "import torch; print('CUDA 可用:', torch.cuda.is_available())"

# ------------------------------------------------------------------------------
# [4/7] 拉取代码
#   固定用 piper 分支（官方 lerobot 没有 Piper 支持，必须用这个 fork）。
#   网络不稳，所以三级兜底：直连 GitHub → ghfast.top 代理 → gh-proxy.com 代理，
#   全失败则提示手动下载 zip。source /etc/network_turbo 是 AutoDL 的学术加速开关，
#   存在就开，不存在也不影响（|| true）。
# ------------------------------------------------------------------------------
echo "=========== [4/7] 拉取代码 ==========="
if [ -f "$REPO/pyproject.toml" ]; then
  echo "代码已存在: $REPO"
else
  cd $WORK
  # AutoDL 学术加速（可选，失败忽略）
  source /etc/network_turbo 2>/dev/null || true
  git clone -b piper https://github.com/brucecai-2001/lerobot_piper.git 2>/dev/null \
    || git clone -b piper https://ghfast.top/https://github.com/brucecai-2001/lerobot_piper.git 2>/dev/null \
    || git clone -b piper https://gh-proxy.com/https://github.com/brucecai-2001/lerobot_piper.git \
    || { echo "代码拉取失败，请手动下载 zip 上传到 $WORK"; exit 1; }
fi

# ------------------------------------------------------------------------------
# [5/7] 修正 pyav 依赖（patch ④）
#   为什么必须移除 pyav：pyav 的 pip 包在编译时需要系统级 FFmpeg 头文件，AutoDL 上
#   常常编译失败；而 lerobot 实际只需要 av 这个包提供的解码能力。
#   因此把 pyproject.toml 里写死版本的 pyav>=12.0.5 整行删掉，改用手动 pip install av，
#   让 pip 直接装预编译 wheel，避开源码编译。
#   grep -q 判断该行是否还存在，保证幂等（重跑不会重复 sed）。
# ------------------------------------------------------------------------------
echo "=========== [5/7] 修正 pyav 依赖 ==========="
cd $REPO
if grep -q "pyav>=12.0.5" pyproject.toml; then
  # -i 原地修改，/pattern/d 删除匹配行
  sed -i '/pyav>=12.0.5/d' pyproject.toml
  echo "已从 pyproject.toml 移除 pyav 依赖行（改用 av 包）"
else
  echo "pyav 依赖行已处理"
fi
# 手动装 av（预编译 wheel），补齐被删掉的视频解码依赖
pip install av -i $MIRROR -q && echo "av 安装 OK"

# ------------------------------------------------------------------------------
# [6/7] 安装 lerobot 依赖
#   pip install -e . 以可编辑模式安装当前仓库，这样对仓库源码的 patch 会直接生效。
#   版本锁定说明（这三条是踩坑后确定的唯一可用组合，改动任一版本都会连锁报错）：
#     datasets==2.19.0  —— 新版 datasets(3.x) 改了 load_dataset/features 的 API，
#                          lerobot 的 LeRobotDataset 会直接报错；
#     pyarrow==15.0.2   —— datasets 2.19.0 与更高版本 pyarrow 的组合存在 ABI /
#                          序列化不兼容（读写 parquet 时崩），必须钉在 15.0.2；
#     numpy==1.26.0     —— numpy 2.x 与 pyarrow 15 / torch 的 C-API 不兼容，
#                          会出现 "numpy.dtype size changed" 之类的崩溃，必须回退 1.26。
#   注意 numpy 要在装完 lerobot 之后再钉，否则会被 lerobot 的依赖解析覆盖掉。
# ------------------------------------------------------------------------------
echo "=========== [6/7] 安装 lerobot 依赖 ==========="
pip install -e . -i $MIRROR
pip install numpy==1.26.0 -i $MIRROR -q

# ------------------------------------------------------------------------------
# [7/7] 验证
#   三步自检，逐一打印，便于快速定位是哪一层没配好：
#     [1] torch + torchvision 版本、CUDA 是否可用（GPU 版是否装对）；
#     [2] 一次性 import 训练会用到的全部关键依赖（av/cv2/datasets/diffusers/
#         draccus/numpy），缺哪个这里就会抛 ImportError；
#     [3] 真正用 LeRobotDataset 打开数据集，能算出帧数就说明数据集格式与依赖都 OK。
# ------------------------------------------------------------------------------
echo "=========== [7/7] 验证 ==========="
python -c "import torch,torchvision;print('[1] torch:',torch.__version__, torchvision.__version__, '| CUDA:', torch.cuda.is_available())"
python -c "import av,cv2,datasets,diffusers,draccus,numpy;print('[2] 依赖OK | numpy:',numpy.__version__)"
if [ -d "$DATA" ]; then
  # 直接实例化数据集并 len() 取帧数，是最贴近真实训练的验证方式
  python -c "
from lerobot.common.datasets.lerobot_dataset import LeRobotDataset
d = LeRobotDataset('catch', root='$DATA')
print('[3] 数据集OK:', len(d), '帧')
" || echo "[3] 数据集加载失败，检查路径: $DATA"
else
  echo "[3] 数据集目录不存在: $DATA（先解压 catch_50ep.tar.gz）"
fi

# ------------------------------------------------------------------------------
# 收尾：打印后续操作提示（激活环境 → 启动训练）
#   $(dirname "$0") 让提示里的 train_act.sh 使用与当前脚本相同的目录，避免路径写死。
# ------------------------------------------------------------------------------
echo ""
echo "=========== 配置完成 ==========="
echo "激活环境: source $ENV/bin/activate"
echo "启动训练: bash $(dirname "$0")/train_act.sh"
