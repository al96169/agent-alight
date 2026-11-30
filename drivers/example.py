# -*- coding: utf-8 -*-
"""alight 驱动模板 —— 复制成 drivers/<你的灯>.py 后按厂家协议填。

核心只提供「哪几层该亮」，协议、校验、颜色混色全部由这个文件负责。
写完后在 alight.json 里填 "driver": "<文件名>" 即可。

必须提供的：
    NAME           驱动名（和文件名一致）
    Driver         类，构造签名 Driver(api, cfg)
        .open()            打开串口；失败就抛异常
        .close()           关闭串口
        .apply(state, force=False)
                           state = {"green": bool, "yellow": bool,
                                    "red": bool, "blue": bool}
                           force=True 表示必须真的发一次（核心用它探活）

可选的：
    DEFAULT_BAUD   默认波特率
    probe(port, baud) -> bool
                   端口填 "auto" 时，核心会拿它挨个串口问「这是不是你」。
                   写只型设备认不出来，就按 USB 芯片 PID 判断。
        .beep(times)       蜂鸣器；演示模式才会调用

api 提供的工具：
    api.reduce(state) -> "red" | "yellow" | "green" | "blue" | None
        多层归并成一色（单色灯的驱动直接用它，别自己发明优先级）
    api.log(msg)        打日志
"""

NAME = "example"
DEFAULT_BAUD = 9600


def probe(port, baud):
    """认领串口。认不出就返回 False，核心会跳过。"""
    return False


class Driver:
    def __init__(self, api, cfg):
        self.api = api
        self.port = cfg.get("serial_port")
        self.baud = int(cfg.get("baud") or DEFAULT_BAUD)
        self.ser = None

    def open(self):
        import serial
        self.ser = serial.Serial(self.port, self.baud, timeout=0.2)
        self.api.log("已打开 %s" % self.port)
        self.apply({"green": False, "yellow": False, "red": False, "blue": False},
                   force=True)

    def close(self):
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def apply(self, state, force=False):
        # 在这里把 state 翻译成厂家协议的字节
        # 例如单色灯：color = self.api.reduce(state)
        pass

    def beep(self, times=1):
        pass
