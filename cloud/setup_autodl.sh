#!/bin/bash
# AutoDL 上 ACT 训练环境一键配置
# 用法: 上传到 /root/autodl-tmp/ 后执行 bash setup_autodl.sh [数据集路径]
# 幂等：重复执行会跳过已完成的步骤

set -u

WORK=/root/autodl-tmp
ENV=$WORK/envs/act
REPO=$WORK/lerobot_piper
MIRROR=https://mirrors.aliyun.com/pypi/simple/
TORCH_INDEX=https://download.pytorch.org/whl/cu124
DATA=${1:-$WORK/data/catch}

echo "=========== [1/7] 系统依赖 ==========="
apt-get update -qq 2>/dev/null
apt-get install -y -qq ffmpeg libgl1 libglib2.0-0 unzip 2>/dev/null && echo "系统库 OK" || echo "系统库安装失败（可忽略，后续若报错再补）"

echo "=========== [2/7] Python 环境 ==========="
if [ ! -x "$ENV/bin/python" ]; then
  /root/miniconda3/bin/python -m venv "$ENV"
  echo "已创建 venv: $ENV"
else
  echo "venv 已存在: $ENV"
fi
export PATH="$ENV/bin:$PATH"
python -m pip install --upgrade pip -i $MIRROR -q
echo "Python: $(python -V 2>&1) | pip: $(pip -V | cut -d' ' -f2)"

echo "=========== [3/7] PyTorch ==========="
if python -c "import torch" 2>/dev/null; then
  echo "torch 已安装: $(python -c 'import torch;print(torch.__version__)')"
else
  echo "开始安装 torch (约 2~3GB)..."
  pip install torch torchvision --index-url $TORCH_INDEX --extra-index-url $MIRROR
fi
python -c "import torch; print('CUDA 可用:', torch.cuda.is_available())"

echo "=========== [4/7] 拉取代码 ==========="
if [ -f "$REPO/pyproject.toml" ]; then
  echo "代码已存在: $REPO"
else
  cd $WORK
  source /etc/network_turbo 2>/dev/null || true
  git clone -b piper https://github.com/brucecai-2001/lerobot_piper.git 2>/dev/null \
    || git clone -b piper https://ghfast.top/https://github.com/brucecai-2001/lerobot_piper.git 2>/dev/null \
    || git clone -b piper https://gh-proxy.com/https://github.com/brucecai-2001/lerobot_piper.git \
    || { echo "代码拉取失败，请手动下载 zip 上传到 $WORK"; exit 1; }
fi

echo "=========== [5/7] 修正 pyav 依赖 ==========="
cd $REPO
if grep -q "pyav>=12.0.5" pyproject.toml; then
  sed -i '/pyav>=12.0.5/d' pyproject.toml
  echo "已从 pyproject.toml 移除 pyav 依赖行（改用 av 包）"
else
  echo "pyav 依赖行已处理"
fi
pip install av -i $MIRROR -q && echo "av 安装 OK"

echo "=========== [6/7] 安装 lerobot 依赖 ==========="
pip install -e . -i $MIRROR
pip install numpy==1.26.0 -i $MIRROR -q

echo "=========== [7/7] 验证 ==========="
python -c "import torch,torchvision;print('[1] torch:',torch.__version__, torchvision.__version__, '| CUDA:', torch.cuda.is_available())"
python -c "import av,cv2,datasets,diffusers,draccus,numpy;print('[2] 依赖OK | numpy:',numpy.__version__)"
if [ -d "$DATA" ]; then
  python -c "
from lerobot.common.datasets.lerobot_dataset import LeRobotDataset
d = LeRobotDataset('catch', root='$DATA')
print('[3] 数据集OK:', len(d), '帧')
" || echo "[3] 数据集加载失败，检查路径: $DATA"
else
  echo "[3] 数据集目录不存在: $DATA（先解压 catch_50ep.tar.gz）"
fi

echo ""
echo "=========== 配置完成 ==========="
echo "激活环境: source $ENV/bin/activate"
echo "启动训练: bash $(dirname "$0")/train_act.sh"
