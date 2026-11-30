# -*- coding: utf-8 -*-
"""KiraDana KD-ALB 报警灯 Modbus RTU 驱动（USB/RS485/RS232 通用）。

手册：KD-ALB 系列数据手册 V1.1
默认站号 1，9600 8N1，功能码 03/06/10，CRC16 低字节在前（也可用 00 00 代替）。

寄存器：
    0x0001 红 PWM 0-1999
    0x0002 蓝 PWM 0-1999
    0x0003 绿 PWM 0-1999
    0x0004 灯使能 0/1
    0x0005 闪烁周期 ms（0=常亮）
    0x0006 蜂鸣音调（0=静音，1=长鸣，2-21=500-8000Hz）
    0x0007 灯自动关闭（秒，0=不自动关）
    0x0008 蜂鸣闪烁（0=常响，1=跟随灯，2+=ms）
    0x0009 蜂鸣自动关闭（秒）
    0x00FB 3色/7色模式（掉电保存，重启生效）
    0x00FC 上电配置（bit[1:0] 0=自检 1=关自检；bit[4:2] 上电默认色；bit[7:5] 上电蜂鸣）
    0x00FD 在位标识（读回 0xA5A5）
    0x00FE 串口参数打包
"""

import time

REG_RED, REG_BLUE, REG_GREEN = 0x0001, 0x0002, 0x0003
REG_ENABLE, REG_BLINK, REG_BUZZ = 0x0004, 0x0005, 0x0006
REG_AUTOOFF, REG_BUZZ_RHYTHM, REG_BUZZ_OFF = 0x0007, 0x0008, 0x0009
REG_PRESENCE, REG_POWERON = 0x00FD, 0x00FC

PWM_MAX = 1999

# 手册给的标准配色（红, 绿, 蓝）
COLORS = {
    "off":    (0, 0, 0),
    "red":    (PWM_MAX, 0, 0),
    "yellow": (PWM_MAX, 600, 0),
    "green":  (0, PWM_MAX, 0),
    "white":  (PWM_MAX, 1000, 1000),
    "cyan":   (0, 1600, PWM_MAX),
    "purple": (PWM_MAX, 0, 1000),
    "blue":   (0, 0, PWM_MAX),
}


def crc16(data):
    """Modbus CRC16，返回低字节在前的两字节。"""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def frame(slave, body):
    pkt = bytes([slave]) + bytes(body)
    return pkt + crc16(pkt)


class LampError(Exception):
    pass


class KiraLamp:
    """一盏 KD-ALB 报警灯。全部写操作都静音，不并发。"""

    def __init__(self, port, baud=9600, slave=1, brightness=1.0, timeout=0.4):
        import serial
        self.slave = slave
        self.brightness = max(0.0, min(1.0, brightness))
        self.ser = serial.Serial(port, baud, bytesize=8, parity="N",
                                 stopbits=1, timeout=timeout, write_timeout=0.4)
        time.sleep(0.15)
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        self._cur_key = None
        self._cur_name = None

    # -- 底层 ----------------------------------------------------------
    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def _transact(self, body, expect=8):
        sent = frame(self.slave, body)
        self.ser.reset_input_buffer()
        self.ser.write(sent)
        resp = self.ser.read(expect)
        # 有些 USB-485 适配器会把发送内容回显到接收端，先排空回声再读应答
        if resp and sent.startswith(resp):
            rest = len(sent) - len(resp)
            if rest > 0:
                self.ser.read(rest)
            resp = self.ser.read(expect)
        if len(resp) < 4:
            raise LampError("无应答（%d 字节），检查灯的接线与供电" % len(resp))
        if crc16(resp[:-2]) != bytes(resp[-2:]):
            raise LampError("CRC 校验失败: " + resp.hex(" "))
        if resp[0] != self.slave:
            raise LampError("站号不符: 0x%02X" % resp[0])
        if resp[1] & 0x80:
            raise LampError("设备异常码: 0x%02X" % resp[2])
        return bytes(resp)

    def write_reg(self, reg, value):
        self._transact([0x06, reg >> 8, reg & 0xFF, value >> 8, value & 0xFF])

    def read_regs(self, reg, count):
        r = self._transact([0x03, reg >> 8, reg & 0xFF, 0, count], expect=5 + count * 2)
        n = r[2]
        data = r[3:3 + n]
        return [(data[i] << 8) | data[i + 1] for i in range(0, n, 2)]

    def ping(self):
        return self.read_regs(REG_PRESENCE, 1)[0] == 0xA5A5

    # -- 高层 ----------------------------------------------------------
    def prepare(self):
        """上电初始化：关自检、关蜂鸣、关自动关闭。返回是否在线。"""
        if not self.ping():
            return False
        self.write_reg(REG_BUZZ, 0)          # 静音
        self.write_reg(REG_BUZZ_RHYTHM, 0)   # 蜂鸣常响（音量为 0，实际无声）
        self.write_reg(REG_AUTOOFF, 0)
        self.write_reg(REG_BUZZ_OFF, 0)
        self.write_reg(REG_POWERON, 0x01)    # 关自检 + 不点亮 + 静音（重启生效）
        return True

    def _scale(self, rgb):
        r, g, b = rgb
        k = self.brightness
        return int(r * k), int(g * k), int(b * k)

    def read_mode(self):
        """0x00FB：1 = 三色灯（红/绿/黄），0 = 七色灯（红/绿/蓝）。"""
        return self.read_regs(0x00FB, 1)[0]

    def set_layers(self, red, yellow, green):
        """三色灯：三个通道各自独立，可同时亮。

        寄存器 0x0001 = 红，0x0003 = 绿，0x0002 = 第三个通道
        （三色灯是黄，七色灯是蓝）。整帧一次写完，避免中间态闪烁。
        """
        v = PWM_MAX * self.brightness
        r = int(v) if red else 0
        y = int(v) if yellow else 0
        g = int(v) if green else 0
        key = (r, y, g)
        if key == self._cur_key:
            return
        any_on = bool(r or y or g)
        self.ser.reset_input_buffer()
        body = [0x10, 0, 0x01, 0, 5, 10,
                r >> 8, r & 0xFF,      # 0x0001 红
                y >> 8, y & 0xFF,      # 0x0002 黄 / 蓝
                g >> 8, g & 0xFF,      # 0x0003 绿
                0, 1 if any_on else 0,  # 0x0004 使能
                0, 0]                   # 0x0005 常亮
        self._transact(body, expect=8)
        self._cur_key = key
        self._cur_name = None if not any_on else "custom"

    def set_color(self, name):
        """单色便捷入口（给命令行调试用）。"""
        if name == "off":
            self.set_layers(False, False, False)
        elif name == "red":
            self.set_layers(True, False, False)
        elif name in ("yellow", "blue"):
            self.set_layers(False, True, False)
        elif name == "green":
            self.set_layers(False, False, True)
        else:
            r, g, b = self._scale(COLORS.get(name, (0, 0, 0)))
            self.ser.reset_input_buffer()
            body = [0x10, 0, 0x01, 0, 5, 10,
                    r >> 8, r & 0xFF,
                    b >> 8, b & 0xFF,
                    g >> 8, g & 0xFF,
                    0, 1,
                    0, 0]
            self._transact(body, expect=8)
            self._cur_key = (r, b, g)

    def set_reg(self, reg, value):
        """直接写单个寄存器，用来逐路确认硬件接线。"""
        self.write_reg(reg, int(value))
        self._cur_key = None

    def set_blink(self, period_ms):
        """0 = 常亮；正数为闪烁半周期 ms。"""
        self.write_reg(REG_BLINK, max(0, int(period_ms)))

    def selftest(self):
        """逐色点亮一遍：红→黄→绿→灭，每色 250ms，静音。"""
        for name in ("red", "yellow", "green"):
            self.set_color(name)
            time.sleep(0.25)
        self.set_color("off")
