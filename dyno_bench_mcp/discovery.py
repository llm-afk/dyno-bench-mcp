"""现场笔记本的本地发现和只读连接。"""
import dataclasses
import importlib
import json
import socket
import sys
import tempfile
import subprocess
from contextlib import contextmanager
from pathlib import Path

LAN = {"acs50": ("192.168.1.21", 502), "acs500": ("192.168.1.20", 502),
       "wh6503": ("192.168.1.12", 5000), "wh6300": ("192.168.1.14", 5000)}
SERIAL = ("dc", "encoder", "freelink", "temp")


def ports():
    from serial.tools import list_ports
    return [dict(port=p.device, description=p.description, vid=p.vid, pid=p.pid,
                 serial_number=p.serial_number, location=p.location) for p in list_ports.comports()]


def profile(root):
    path = root / "data" / "bench_mcp.local.json"
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def match_port(rows, binding):
    if not binding or not (binding.get("serial_number") or binding.get("location")):
        return {"state": "unbound"}
    keys = ("vid", "pid", "serial_number", "location")
    found = [p["port"] for p in rows if all(p.get(k) == binding[k] for k in keys if binding.get(k) is not None)]
    if len(found) == 1:
        return {"state": "matched_adapter", "port": found[0]}
    return {"state": "ambiguous" if found else "missing", "candidates": found}


def serial_map(rows, cfg):
    result = {d: match_port(rows,cfg.get("usb",{}).get(d)) for d in SERIAL}
    assigned = [r["port"] for r in result.values() if "port" in r]
    for r in result.values():
        if "port" in r and assigned.count(r["port"]) > 1:
            r["state"] = "conflicting_roles"
    return result


def endpoint(device, cfg):
    host, port = LAN[device]
    item = cfg.get("lan", {}).get(device, {})
    return item.get("host", host), int(item.get("port", port))


def canables():
    try:
        from canable_sdk import detect
    except ImportError:
        cmd = ("Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object "
               "{$_.InstanceId -like 'USB\\VID_1D50&PID_606F\\*'} | "
               "Select-Object -ExpandProperty InstanceId")
        result = subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",cmd],
                                capture_output=True,timeout=12,check=True)
        return [{"serial_number": item.rsplit("\\",1)[-1], "evidence":"PNP compatible VID/PID"}
                for item in result.stdout.decode(errors="replace").splitlines() if item.strip()]
    return [{"serial_number": item["serial_number"]} for item in detect(timeout=2)]


def discover(root, check_network):
    cfg = profile(root)
    rows = ports()
    try:
        can = {"devices": canables()}
    except Exception as e:
        can = {"error": str(e)}
    lan = {}
    for device in LAN:
        host, port = endpoint(device,cfg)
        item = {"host": host, "port": port, "state": "configured"}
        if check_network:
            try:
                with socket.create_connection((host,port),timeout=.4):
                    item["state"] = "tcp_reachable"
            except OSError as e:
                item.update(state="unreachable", error=str(e))
        lan[device] = item
    return {"usb_ports": rows, "bindings": serial_map(rows,cfg), "canable": can, "lan": lan}


def plain(value):
    if dataclasses.is_dataclass(value):
        return plain(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(k): plain(v) for k,v in value.items()}
    if isinstance(value, (list,tuple)):
        return [plain(v) for v in value]
    return value.hex() if isinstance(value,bytes) else value


@contextmanager
def device_lock(device):
    """Match the Windows lock used by the original device-machine service."""
    import msvcrt
    name = {"acs50": "acs880_dyno_50nm", "acs500": "acs880_dyno_500nm"}.get(device, "dev_"+device)
    with (Path(tempfile.gettempdir())/f"a_control_{name}.lock").open("a+b") as f:
        f.seek(0)
        if not f.read(1):
            f.write(b"0")
            f.flush()
        f.seek(0)
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)


@contextmanager
def local_session(root, device):
    cfg = profile(root)
    sdks = Path(cfg.get("sdk_root") or root.parent/"sdk")
    if sdks.is_dir() and str(sdks) not in sys.path:
        sys.path.append(str(sdks))
    settings = {}
    if device in SERIAL:
        selected = serial_map(ports(),cfg)[device]
        if selected["state"] != "matched_adapter":
            raise ValueError(f"{device}: {selected}. 核对 bench_discover 的 USB 标识和现场接线后绑定。")
        settings["port"] = selected["port"]
    else:
        settings["host"],settings["port"] = endpoint(device,cfg)
    with device_lock(device):
        if device == "wh6503":
            from .wh6503 import Reader
            with socket.create_connection((settings["host"],settings["port"]),timeout=1.5) as sock:
                read = Reader(sock).snapshot
                yield read(),read
            return
        if device in ("wh6300","temp"):
            vendor = cfg.get("vendor_root")
            if not vendor:
                raise ValueError("请指定现场原项目 vendor_root（含 ui/app/devices 与 sdks_wcy），或使用 ssh 后端")
            for folder in ("ui","sdks_wcy"):
                path = str(Path(vendor)/folder)
                if path not in sys.path:
                    sys.path.append(path)
            mod, cls = ("wh6300","Wh6300Adapter") if device=="wh6300" else ("temp","TempAdapter")
            params = {"read_only":True} if device=="wh6300" else {"unit":1,"baudrate":9600}
            adapter = getattr(importlib.import_module("app.devices."+mod),cls)(**settings,**params)
            try:
                adapter.open()
                def read():
                    return plain({"metrics":adapter.read_metrics(), "status":adapter.read_status(),
                                  "settings":adapter.read_settings()})
                yield read(), read
            finally:
                adapter.close()
            return
        module = {"acs50":"acs880_sdk","acs500":"acs880_sdk","dc":"bsc68100_sdk",
                  "encoder":"sae128_sdk","freelink":"wh_freelink10_sdk"}[device]
        if device in ("acs50","acs500"):
            settings["rated_torque_nm"] = 50 if device=="acs50" else 500
        elif device in ("dc","freelink"):
            settings["baudrate"] = int(cfg.get("baudrate",{}).get(device,9600))
        if device in SERIAL:
            settings["ports"] = [settings["port"]]
        adapter = importlib.import_module(module).connect(**settings)
        try:
            def read():
                if device == "freelink":
                    return {"identity": plain(adapter.identify()), "physical_route_verified": False}
                return {"metrics": plain(adapter.read())}
            yield read(), read
        finally:
            adapter.close()
