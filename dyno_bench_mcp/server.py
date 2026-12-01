"""威衡台架首次上机核对。通过 stdio 提供读取、限时采集和历史回放。"""
import csv
import json
import math
import os
import statistics
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from mcp.server.fastmcp import FastMCP
from pydantic import Field, FiniteFloat
from . import discovery

ROOT = Path(os.environ.get("DYNO_PROJECT_ROOT") or Path.home()/".dyno-bench-mcp").resolve()
UI = ROOT / "a_control_ui"
sys.path[:0] = [str(UI), str(ROOT / "sdks")]
SDK_ROOT = Path(os.environ.get("DYNO_SDK_ROOT") or discovery.profile(ROOT).get("sdk_root") or ROOT.parent/"sdk")
if SDK_ROOT.is_dir():
    sys.path.append(str(SDK_ROOT))
mcp = FastMCP("dyno-bench")
hardware = Lock()
Device = Literal["acs50", "acs500", "dc", "wh6503", "wh6300", "freelink", "encoder", "temp"]
Backend = Literal["local", "ssh"]
FAMILIES = {
    "acs50": "2# 50 N·m 对拖变频器，TCP；SDK 目标 20 Hz",
    "acs500": "1# 500 N·m 对拖变频器，TCP；SDK 目标 20 Hz",
    "dc": "BSC68100-340 被测侧双向直流电源，串口；独立 SDK 目标 5 Hz",
    "wh6503": "轴转矩、转速和电参数；TCP；仪表可设 10–500 ms 刷新",
    "wh6300": "动态采集仪，TCP；现场笔记记录 20 Hz，各通道接线待核",
    "freelink": "共享信号切换仪；只读适配器快照，通道读数需核实来源",
    "encoder": "SAE128 外部角度；专用串行协议；独立 SDK 目标 100 Hz",
    "temp": "四路温度记录仪；串口；实际更新频率及各探头位置待测",
}


@mcp.tool()
def bench_discover(check_network: bool = True) -> dict:
    """在本机枚举 CANable 与 USB 串口，解析已绑定的角色，按配置检查四个 LAN 端点。TCP 可达仅代表端口可达。"""
    with exclusive():
        return discovery.discover(ROOT, check_network)


@mcp.tool()
def bind_usb(device: Literal["dc","encoder","freelink","temp"], port: str) -> dict:
    """用户核实线缆后，把一个现场 USB 口对应的稳定身份绑定到设备角色。只写本机配置。"""
    with exclusive(), discovery.device_lock("mcp_bindings"):
        cfg = discovery.profile(ROOT)
        rows = discovery.ports()
        row = next((p for p in rows if p["port"].casefold() == port.casefold()),None)
        if not row:
            raise ValueError("当前端口列表中找不到该端口")
        binding = {k: row[k] for k in ("vid","pid","serial_number") if row[k] is not None}
        if discovery.match_port(rows,binding)["state"] != "matched_adapter":
            binding["location"] = row["location"]
        cfg.setdefault("usb",{})[device] = binding
        resolved = discovery.serial_map(rows,cfg)[device]
        if resolved["state"] != "matched_adapter":
            raise ValueError(f"无法唯一绑定：{resolved}")
        target = ROOT / "data" / "bench_mcp.local.json"
        target.parent.mkdir(parents=True,exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2),encoding="utf-8")
        temp.replace(target)
        return {"device": device, "binding": binding, **resolved}


@mcp.tool()
def bench_inventory() -> dict:
    """离线列出三套台架、只读接口和本机依赖，不连接硬件。"""
    return {"project": str(ROOT), "version": "0.1.0", "bench_profiles": {
        "dyno_50nm": {"drive": "acs50", "configured_torque_route": 1, "configured_pulses": 1024},
        "dyno_500nm": {"drive": "acs500", "configured_torque_route": 2, "configured_pulses": 1400,
                       "note": "1400 为待核配置；历史切换超时"},
        "magnetic_brake": {"note": "验收资料称 1000n；铭牌、励磁控制和单独传感器路由待核"}},
        "remote_snapshots": FAMILIES, "local_c2": "指定 CANable 序列号和节点，只接收 C2 V1 反馈",
        "not_mapped": ["三路绝对编码器选择拓扑", "磁粉励磁控制器", "PLC 联锁与电源二次开关",
                       "三相电流测点与极性", "PCIeCANFD-200U 是否在用"],
        "files_present": {p: (ROOT/p).is_file() for p in (
            "a_control_ui/config.json", "a_control_ui/acs2_session.py", "sdks/c2_v1_sdk/bus.py")}}


@contextmanager
def exclusive():
    if not hardware.acquire(blocking=False):
        raise RuntimeError("本服务已有设备会话，稍后再试")
    try:
        yield
    finally:
        hardware.release()


def unpack(reply):
    if not reply.get("ok") or not isinstance(reply.get("snapshot"), dict):
        raise RuntimeError(reply.get("error") or "设备未返回快照")
    return reply["snapshot"]


@contextmanager
def session_for(device, backend):
    if backend == "local":
        with discovery.local_session(ROOT, device) as result:
            yield result
        return
    from acs2_session import Session
    from backend import load_config
    drives = {"acs50": "dyno_50nm", "acs500": "dyno_500nm"}
    if not (UI / "config.json").is_file():
        raise ValueError("请先在采集电脑配置 a_control_ui/config.json（可参考 config.example.json）")
    drive = device in drives
    session = Session(load_config(), drives.get(device, device), "acs2_remote" if drive else "device_remote")
    try:
        first = unpack(session.open())
        yield first, lambda: unpack(session.call({"action" if drive else "op": "snapshot"}))
    finally:
        session.close()


@mcp.tool()
def device_snapshot(device: Device, backend: Backend = "local") -> dict:
    """从现场本机或已有 SSH 设备机读取单台设备，返回真实快照和主机时间。"""
    with exclusive(), session_for(device, backend) as (first, _):
        return {"device": device, "backend": backend, "host_received_ns": time.time_ns(), "snapshot": first}


def destination(label):
    directory = ROOT / "data" / "mcp_runs"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + label + "_" + uuid4().hex[:8] + ".jsonl")


def write_line(stream, obj):
    stream.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")


def frequency(times):
    if len(times) < 2:
        return {"samples": len(times), "host_rate_hz": None}
    gaps = sorted((b-a)/1e6 for a,b in zip(times,times[1:]))
    return {"samples": len(times), "host_rate_hz": (len(times)-1)*1e9/(times[-1]-times[0]),
            "median_gap_ms": statistics.median(gaps), "p95_gap_ms": gaps[math.ceil(.95*len(gaps))-1],
            "max_gap_ms": max(gaps)}


@contextmanager
def recording(label, config):
    path = destination(label)
    with path.open("x", encoding="utf-8") as stream:
        write_line(stream, {"type": "start", "utc": datetime.now(timezone.utc).isoformat(), **config})
        try:
            yield stream, path
        except Exception as exc:
            write_line(stream, {"type": "interrupted", "error": str(exc)})
            raise RuntimeError(f"采集未完成。阶段记录 {path}。{exc}") from exc
        write_line(stream, {"type": "finished"})


@mcp.tool()
def device_capture(device: Device, samples: Annotated[int, Field(ge=2, le=60)] = 10,
                   rate_hz: Annotated[FiniteFloat, Field(ge=1, le=10)] = 2,
                   backend: Backend = "local") -> dict:
    """限次记录单台设备的本地或 SSH 快照。速率描述到达节拍，适合调试链路。"""
    times = []
    config = dict(device=device, backend=backend, requested_samples=samples, requested_hz=rate_hz)
    with exclusive(), session_for(device, backend) as (first, read), recording(device, config) as (out, path):
        for i in range(samples):
            if i:
                time.sleep(max(0, next_poll - time.monotonic()))
                next_poll = time.monotonic() + 1/rate_hz
                snapshot = read()
            else:
                snapshot = first
                next_poll = time.monotonic() + 1/rate_hz
            stamp = time.monotonic_ns()
            times.append(stamp)
            write_line(out, {"seq": i, "host_monotonic_ns": stamp, "host_utc_ns": time.time_ns(), "snapshot": snapshot})
    return {"file": str(path), **frequency(times), "rate_basis": "主机收到完整快照；设备内部可能重复刷新值"}


@mcp.tool()
def c2_receive(node_id: Annotated[int, Field(ge=1, le=127)], serial_number: str | None = None,
               seconds: Annotated[FiniteFloat, Field(ge=.1, le=10)] = 2) -> dict:
    """在 CANable 所接电脑接收指定 C2 V1 节点已有反馈；打开配置的 CAN FD 总线，应用层不发送请求。"""
    from canable_sdk import connect
    from c2_v1_sdk import MotorBus
    if not serial_number:
        items = discovery.canables()
        if len(items) != 1 or not items[0]["serial_number"]:
            raise ValueError(f"需要唯一的 CANable，或显式指定其序列号。候选：{items}")
        serial_number = items[0]["serial_number"]
    times = []
    observed = 0
    config = dict(serial_number=serial_number, node_id=node_id, seconds=seconds, bitrate=1000000, data_bitrate=4000000)
    with exclusive(), recording("c2", config) as (out, path):
        can = connect(serial_number=serial_number, fd=True, bitrate=1000000, data_bitrate=4000000, low_latency=False)
        try:
            bus = MotorBus(can)
            bus.motor(node_id)
            deadline = time.monotonic() + seconds
            while (left := deadline-time.monotonic()) > 0:
                event = bus.recv(timeout=min(.05, left))
                if event is None:
                    continue
                observed += 1
                st = event.state
                if st is None or st.node_id != node_id:
                    continue
                times.append(event.received_at_ns)
                write_line(out, {"host_received_ns": event.received_at_ns, "sdk_timestamp_ns": st.timestamp_ns,
                                 "frame_hex": st.raw_data.hex(), "position_rad": st.position,
                                 "velocity_rad_s": st.velocity, "torque_nm": st.torque,
                                 "motor_temp_c": st.motor_temperature, "driver_temp_c": st.driver_temperature,
                                 "error": st.error_code})
        finally:
            can.close()
    return {"file": str(path), "observed_bus_frames": observed, **frequency(times),
            "outcome": "feedback" if times else "no_matching_feedback"}


@mcp.tool()
def replay_position(filename: str) -> dict:
    """离线复算现有绝对定位 CSV。输入 data/实验数据/绝对定位精度 下的 CSV 文件名。"""
    base = (ROOT/"data"/"实验数据"/"绝对定位精度").resolve()
    path = (base/filename).resolve()
    if path.parent != base or Path(filename).name != filename or path.suffix.lower() != ".csv":
        raise ValueError("请选择该实验目录下的 CSV 文件名")
    tiers = defaultdict(lambda: defaultdict(list))
    excluded = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["有效"] != "是":
                excluded += 1
                continue
            target, angle = float(row["指令位置(°)"]), float(row["外部编码器角(°)"])
            if not all(map(math.isfinite, (target, angle))):
                raise ValueError("标为有效的行含非有限角度")
            tiers[row["速度档"]][target].append(angle)
    if not tiers:
        raise ValueError("没有有效的外部角度记录")
    result = {}
    for tier, points in tiers.items():
        errors = {t: statistics.mean(v)-t for t,v in points.items()}
        worst = max(errors, key=lambda t: abs(errors[t]))
        result[tier] = {"ap_deg": abs(errors[worst]), "worst_target_deg": worst,
                        "signed_error_deg": errors[worst], "valid_rows": sum(map(len, points.values())),
                        "point_counts": {str(t): len(v) for t,v in points.items()}}
    return {"file": path.name, "tiers": result, "excluded_rows": excluded}


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
