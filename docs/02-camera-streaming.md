# 相机推流方案

## 一、为什么不用 USB 直通

RealSense D435 在 VMware 下 USB 3.0 直通存在已知缺陷：

- 持续高带宽传输时频繁报 `-EPROTO`（协议错误）、`-71`（协议错误）
- `xHCI host controller not responding`，相机会突然从设备列表消失
- 采集中途掉线一次，整条 episode 作废

尝试过的方法与结果：

| 方案 | 结果 |
|---|---|
| VMware USB 3.1 + 直通 | 单相机可用，双相机 10 分钟内必掉 |
| 降低分辨率到 320×240 | 掉线概率下降但仍会发生 |
| 仅开 RGB 流（关深度） | 有改善，仍不稳定 |
| **宿主机推流 + 内网拉流** | **稳定，连续采集 50 条无掉线** |

## 二、架构

```
┌──────────────── Windows 宿主机 ────────────────┐
│  RealSense D435 #1 (263122076193)              │
│        │ rs.pipeline                          │
│        v                                       │
│  capture_loop  ──>  latest[color]  ──┐         │
│                                      │         │
│  TCP Server :8899  <── handle_client ┘         │
│                                                │
│  RealSense D435 #2 (263022071024)              │
│        │                                       │
│  TCP Server :8900                              │
└───────────────────┬────────────────────────────┘
                    │ 内网 NAT 192.168.169.x
                    │ MJPEG over TCP
                    v
┌──────────────── 虚拟机 Ubuntu ────────────────┐
│  TcpCamera(host=192.168.169.1, port=8899)      │
│        │ socket.recv                          │
│        v                                       │
│  cv2.imdecode ──> numpy RGB ──> lerobot       │
└───────────────────────────────────────────────┘
```

## 三、协议

极简自定义协议，无握手、无重传，牺牲可靠性换取实时性：

```
┌──────────────┬────────────────────────┐
│ 4 字节长度(BE) │ JPEG 数据（该长度）      │   ← 循环
└──────────────┴────────────────────────┘
```

- 帧格式：640×480 BGR JPEG，质量 80
- 单帧约 25 KB，30 fps 带宽约 **6 Mbps**
- 服务端在 `accept` 后持续推送，客户端无需请求

## 四、服务端实现要点

`windows/cam_stream_server.py`：

```python
CAMERAS = [
    {"serial": "263122076193", "port": 8899, "name": "cam0"},
    {"serial": "263022071024", "port": 8900, "name": "cam1"},
]
```

**三个关键设计**：

1. **必须显式指定序列号**。不指定时 SDK 分配给"第一个可用设备"，两个进程会抢同一台。
2. **采集与发送解耦**。`capture_loop` 独立线程持续更新 `latest["color"]`，`handle_client` 只读最新帧，避免多客户端互相拖慢采集。
3. **容忍客户端断开**。捕获 `BrokenPipeError` / `ConnectionResetError`，单个客户端退出不影响服务。

## 五、客户端实现要点

`vm/tcp_camera.py` 实现了一个与 lerobot `OpenCVCamera` **接口完全一致**的类：

```python
cam = TcpCamera(cfg)
cam.connect()
frame = cam.read()          # (H, W, 3) RGB ndarray
frame = cam.async_read()    # 异步读，内部起线程
cam.disconnect()
```

必须实现的方法（lerobot 会调用）：

| 方法 | 用途 |
|---|---|
| `connect()` | 建连并拉一帧验证 |
| `read()` | 同步读一帧 |
| `async_read()` | 异步读，供高频采集使用 |
| `disconnect()` | 关闭 socket |
| `logs` 字典 | 必须含 `delta_timestamp_s`、`timestamp_utc`，否则上层 KeyError |

**踩坑**：`logs` 必须预填，不能等到第一次 `read()` 才创建。lerobot 的录制逻辑会先读 `logs` 再读帧。

## 六、分辨率一致性校验

客户端在 `read()` 中校验收到的帧尺寸与配置一致，不一致直接抛错：

```python
if h != self.height or w != self.width:
    raise OSError(f"got {w}x{h}, expected {self.width}x{self.height}")
```

这能捕获「服务端换了分辨率但客户端配置没改」的问题，避免训练时图像尺寸对不上。

## 七、常见问题

| 现象 | 原因 | 解决 |
|---|---|---|
| 连不上，`Connection refused` | 服务端没起或防火墙 | 检查 `netstat -an \| findstr 8899` |
| 帧率远低于 30 | 网络跨了网段 | 确认虚拟机用 NAT，IP 为 `192.168.169.x` |
| 画面撕裂 | 多客户端竞争 | 单客户端使用；或改用共享内存 |
| 采集中途卡住 | 服务端 `sendall` 阻塞 | 客户端及时 `recv`，不要长时间不读 |

## 八、带宽与延迟

实测（VMware NAT，千兆内网）：

| 指标 | 数值 |
|---|---|
| 单路码率 | 约 3 Mbps |
| 双路总码率 | 约 6 Mbps |
| 单帧端到端延迟 | 30~60 ms |
| 连续运行稳定性 | 50 条采集全程无掉线 |
