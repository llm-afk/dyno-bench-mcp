"""WH6503 motor channel 1, read-only Modbus TCP function 03."""
import math
import struct


def read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size-len(data))
        if not chunk:
            raise ConnectionError("WH6503 closed the connection")
        data.extend(chunk)
    return data


class Reader:
    def __init__(self,sock):
        self.sock = sock
        self.transaction = 0

    def registers(self, address, count):
        self.transaction = (self.transaction + 1) % 65536
        self.sock.sendall(struct.pack(">HHHBBHH", self.transaction,0,6,1,3,address,count))
        tx,proto,length,unit = struct.unpack(">HHHB",read_exact(self.sock,7))
        if (tx,proto,unit) != (self.transaction,0,1) or not 2 <= length <= 254:
            raise ValueError("Invalid Modbus reply header")
        pdu = read_exact(self.sock,length-1)
        if pdu[0] == 0x83:
            raise ValueError(f"Modbus exception {pdu[1:]!r}")
        if len(pdu) != 2+count*2 or pdu[:2] != bytes((3,count*2)):
            raise ValueError("Invalid WH6503 register payload")
        return pdu[2:]

    def snapshot(self):
        rpm,torque,power = struct.unpack(">fff", self.registers(0,6))
        if not all(map(math.isfinite,(rpm,torque,power))):
            raise ValueError("WH6503 returned a non-finite measurement")
        full, = struct.unpack(">i", self.registers(2007,2))
        return {"metrics":{"motor1_speed_rpm":rpm, "motor1_torque_nm":torque, "motor1_shaft_power_raw":power},
                "settings":{"motor1_torque_full_nm":full/10}, "physical_route_verified":False}
