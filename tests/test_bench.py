import csv
import json
import struct
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from dyno_bench_mcp import discovery, server
from dyno_bench_mcp.wh6503 import Reader


class FakeSocket:
    def __init__(self, payload):
        self.data = bytearray(payload)
        self.requests = []

    def sendall(self, request):
        self.requests.append(request)

    def recv(self, n):
        n = min(n,3,len(self.data))
        part = bytes(self.data[:n])
        del self.data[:n]
        return part


def modbus(tx, data):
    return struct.pack(">HHHB",tx,0,len(data)+1,1)+data


class BenchTests(unittest.TestCase):
    def test_registers_read_only_and_split_packets(self):
        sock = FakeSocket(modbus(1,b"\x03\x0c"+struct.pack(">fff",12,-.5,3))
                          +modbus(2,b"\x03\x04"+struct.pack(">i",500)))
        snap = Reader(sock).snapshot()
        self.assertEqual(snap["metrics"]["motor1_torque_nm"],-.5)
        self.assertEqual(snap["settings"]["motor1_torque_full_nm"],50)
        self.assertEqual([r[7] for r in sock.requests],[3,3])
        self.assertEqual([struct.unpack(">HH",r[8:]) for r in sock.requests],[(0,6),(2007,2)])

    def test_wrong_transaction_and_exception(self):
        for reply in (modbus(2,b"\x03\x02\x00\x01"), modbus(1,b"\x83\x02"),b""):
            with self.subTest(reply=reply), self.assertRaises((ValueError,ConnectionError)):
                Reader(FakeSocket(reply)).registers(0,1)

    def test_replug_and_ambiguity(self):
        binding = {"vid":12,"pid":34,"serial_number":"A"}
        rows = [{**binding,"port":"COM22","location":"1.1"}]
        self.assertEqual(discovery.match_port(rows,binding)["port"],"COM22")
        self.assertEqual(discovery.match_port(rows*2,binding)["state"],"ambiguous")
        cfg = {"usb":{"dc":binding,"encoder":binding}}
        self.assertEqual(discovery.serial_map(rows,cfg)["dc"]["state"],"conflicting_roles")
        self.assertEqual(discovery.match_port([],binding)["state"],"missing")

    def test_replay_uses_independent_feedback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,"ROOT",Path(tmp)):
            path = Path(tmp)/"data"/"实验数据"/"绝对定位精度"/"test.csv"
            path.parent.mkdir(parents=True)
            with path.open("w",encoding="utf-8-sig",newline="") as f:
                w=csv.writer(f)
                w.writerows([["有效","速度档","指令位置(°)","外部编码器角(°)"],["是","10%",2,1],
                             ["是","10%",2,2],["否","10%",2,99]])
            result=server.replay_position(path.name)
            self.assertEqual(result["tiers"]["10%"]["signed_error_deg"],-.5)
            self.assertEqual(result["excluded_rows"],1)
            with self.assertRaises(ValueError):
                server.replay_position("../test.csv")

    def test_capture_marks_interrupted(self):
        @contextmanager
        def broken(*args):
            yield {"metrics":{"test":1}}, Mock(side_effect=TimeoutError("test"))
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,"ROOT",Path(tmp)), patch.object(server,"session_for",broken):
            with self.assertRaisesRegex(RuntimeError,"未完成"):
                server.device_capture("wh6503",2,10)
            f, = (Path(tmp)/"data"/"mcp_runs").glob("*.jsonl")
            rows = [json.loads(r) for r in f.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([rows[0]["type"],rows[1]["seq"],rows[-1]["type"]],["start",0,"interrupted"])

    def test_no_usb_selection_on_missing_identity(self):
        rows = [{"vid":1,"pid":2,"serial_number":None,"location":None,"port":"COM7"}]
        self.assertEqual(discovery.match_port(rows,{"vid":1,"pid":2})["state"],"unbound")
