# dyno-bench-mcp

电机测功台首次上机使用的 Windows MCP。输入端接 USB Hub 和设备网，由本机识别设备、读取状态、记录通讯节拍。第一版也能复算已有的绝对定位实验，默认通过 stdio 启动。

## 笔记本安装

需要 Windows、Python 3.11 或更高版本、Git 和 Codex。在 PowerShell 中执行：

```powershell
git clone https://github.com/llm-afk/dyno-bench-mcp.git
cd dyno-bench-mcp
py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install .
codex mcp add dyno-bench -- (Resolve-Path .\.venv\Scripts\dyno-bench-mcp.exe).Path
codex mcp get dyno-bench
```

在能看到新工具的 Codex 会话里说：“运行 bench_discover，列出 USB 串口、CANable 和设备网可达端点，告诉我哪些已经绑定。”这一步只枚举 USB、检查指定地址的 TCP 端口。首次接线时核对标签、设备品牌和台架位置。用 `bind_usb(device, port)` 保存实际 USB 适配器身份；优先匹配序列号，缺少唯一序列号时使用 Hub 物理位置。更换电脑、Hub 或口位后重新核对。端点可达或串口匹配之后，用设备快照检查协议和量程。

## 能用什么

| 工具 | 用途 |
|---|---|
| `bench_inventory()` | 离线看台架、设备角色和待确认的信号链 |
| `bench_discover(check_network=True)` | 列出串口、CANable 候选和配置的四个网口；允许只看 USB |
| `bind_usb(device,port)` | 将已核对的电源、切换器、绝对编码器或温度仪绑定到本机 USB 标识 |
| `device_snapshot(device,backend="local")` | 读单台设备的真实快照；支持切换为现有项目的 `ssh` 设备机 |
| `device_capture(device,samples=10,rate_hz=2)` | 一次会话记录 2–60 个快照，返回主机到达频率及中位/P95/最大间隔。目标 1–10 Hz |
| `c2_receive(node_id,serial_number=None,seconds=2)` | 唯一 CANable 自动选中；多台时指定 SN。正常 CAN FD 模式打开接口，应用层只接收已有 C2 V1 反馈，保存逐帧数据 |
| `replay_position(filename)` | 按速度档、目标位置复算历史绝对定位 CSV，保留符号和各点样本数 |

**最小实机测试**：网线接设备网，笔记本网卡能访问目标网段，先发现，再要求“用 WH6503 连读 30 个快照、每秒 5 个，返回轴转矩、转速、传感器量程和到达间隔”。本地 WH6503 使用内置只读 Modbus TCP 客户端（FC03、单元 1），无需厂商 SDK。轴功率原始字段保留仪表原值，需现场核对单位。

## 驱动和本地资料

基础安装即可使用发现、本地 WH6503 和 CSV 回放。以下后端按所用硬件加载：

| 本地硬件 | 所需 Python 包或设备驱动 |
|---|---|
| 两台 ACS880、电源 BSC68100、SAE128、Freelink | 对应独立 SDK 文件夹 `acs880_sdk`、`bsc68100_sdk`、`sae128_sdk`、`wh_freelink10_sdk` |
| CANable 和 C2 | Windows WinUSB、`canable_sdk`、`c2_v1_sdk`。没有 SDK 也可从 Windows PnP 列出兼容 USB 标识 |
| WH6300 和温度仪 | 现场原设备机项目中的 `ui/app/devices`、`sdks_wcy`，配置 `vendor_root`；或使用已有 SSH 设备机 |
| 现有项目的 SSH 后端 | `DYNO_PROJECT_ROOT` 指向含 `a_control_ui/` 的项目。沿用其本机配置、主机密钥和远端设备锁 |

默认工作目录是用户目录下的 `.dyno-bench-mcp`。现场档案保存在其 `data/bench_mcp.local.json`。可按下例指定 SDK 位置、仪表地址和实际串口波特率。将以下配置与绑定工具写入的 `usb` 字段合并。两台电脑分别保留自己的绑定。

```json
{
  "sdk_root": "D:/lab/sdk",
  "vendor_root": "D:/lab/设备机项目",
  "lan": {"wh6503":{"host":"192.168.1.12","port":5000}},
  "baudrate":{"dc":9600,"freelink":9600}
}
```

使用现有数据目录和 SDK 时也可在注册时指定两项环境变量：

```powershell
codex mcp add dyno-bench --env "DYNO_PROJECT_ROOT=D:\lab\威衡科技" --env "DYNO_SDK_ROOT=D:\lab\sdk" -- (Resolve-Path .\.venv\Scripts\dyno-bench-mcp.exe).Path
```

采集保存在工作目录的 `data/mcp_runs/`，原始快照或逐帧记录为 JSONL。完整文件有 `finished` 尾记录，中断文件保留已取得的证据。CSV 回放目录为 `data/实验数据/绝对定位精度/`。现场端点、驱动、历史数据和 SSH 凭据分别管理。运行测试：`python -m unittest discover -s tests`。

见 [系统、接口和实验验证顺序](docs/系统与实验设计.md)。
