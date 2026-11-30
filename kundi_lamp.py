# -*- coding: utf-8 -*-
"""昆迪三色报警灯：4 字节串口协议，只写不读。

帧格式：  A0 | 地址 | 操作 | 校验
    地址： 01 黄  02 绿  03 红  04 蜂鸣  05 黄+蜂鸣  06 绿+蜂鸣  07 红+蜂鸣
           08 全局  00 全部
    操作： 00 关  01 开  02 闪烁
    校验： 前三字节相加，取低 8 位

设备没有应答，也无法读回状态。所以只能「写下去，看灯」，重连时要把状态整体重发一遍。
"""

import time

START = 0xA0
ADDR_ALL = 0x00
ADDR_YELLOW, ADDR_GREEN, ADDR_RED = 0x01, 0x02, 0x03
ADDR_BUZZ = 0x04
OP_OFF, OP_ON, OP_BLINK = 0x00, 0x01, 0x02


def frame(addr, op):
    return bytes([START, addr, op, (START + addr + op) & 0xFF])


class LampError(Exception):
    pass


class KundiLamp:
    def __init__(self, port, baud=9600, timeout=0.2):
        import serial
        self.ser = serial.Serial(port, baud, bytesize=8, parity="N",
                                 stopbits=1, timeout=timeout, write_timeout=0.4)
        time.sleep(0.1)
        self._cur = None

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    # -- 底层 ----------------------------------------------------------
    def send(self, addr, op):
        try:
            self.ser.write(frame(addr, op))
            self.ser.flush()
        except Exception as exc:
            raise LampError(str(exc))
        time.sleep(0.02)              # 4 字节在 9600 下约 4ms，留点余量

    def raw(self, data):
        """发任意字节，调试用。"""
        self.ser.write(bytes(data))
        self.ser.flush()

    # -- 高层 ----------------------------------------------------------
    def off(self):
        self.send(ADDR_ALL, OP_OFF)
        self._cur = (False, False, False)

    def force_full(self):
        """清掉缓存，下次 set_layers 会把三路状态整体重发一遍。"""
        self._cur = None

    def set_layers(self, red, yellow, green):
        """红/黄/绿三路独立。只对变化的通道发指令；缓存为空时三路全发。"""
        want = (bool(red), bool(yellow), bool(green))
        if want == self._cur:
            return
        prev = self._cur
        for i, addr in ((0, ADDR_RED), (1, ADDR_YELLOW), (2, ADDR_GREEN)):
            if prev is None or want[i] != prev[i]:
                self.send(addr, OP_ON if want[i] else OP_OFF)
        self._cur = want

    def set_color(self, name):
        if name == "red":
            self.set_layers(True, False, False)
        elif name == "yellow":
            self.set_layers(False, True, False)
        elif name == "green":
            self.set_layers(False, False, True)
        else:
            self.set_layers(False, False, False)

    def selftest(self):
        """依次点亮，给肉眼确认接线。"""
        self.off()
        time.sleep(0.15)
        for name in ("red", "yellow", "green"):
            self.set_color(name)
            time.sleep(0.4)
        self.off()
