# 驱动开发指南

alight 的核心只做三件事：**接事件、算状态、闪灯**。
「状态怎么变成字节」全部交给 `drivers/` 下的插件——**核心里没有任何厂商的名字**。

所以接一盏新灯，不需要改 `alight.py`，只需要往 `drivers/` 放一个 `.py`。

---

## 1. 目录约定

```
alight.py            核心：事件契约、聚合、灯语、渲染
drivers/
  example.py         模板（本仓库自带，可当参考）
  <你的灯>.py         你的驱动（本地文件，默认不进 Git）
alight.json          配置：用哪个驱动、哪个串口
```

`drivers/` 已被 `.gitignore` 排除，只有 `example.py` 会被提交。
厂商协议、寄存器表、私有实现留在本地，不会因为 fork 或 PR 泄露出去。

配置示例：

```json
{
  "transport": "driver",
  "driver": "your-lamp",
  "serial_port": "auto",
  "baud": 0,
  "buzzer": false
}
```

一台机器上有多盏灯时，用列表，状态会同时发给每一盏：

```json
{
  "transport": "driver",
  "drivers": [
    {"driver": "lamp-a"},
    {"driver": "lamp-b", "serial_port": "COM6"}
  ],
  "serial_port": "auto",
  "buzzer": false
}
```

| 字段 | 说明 |
|---|---|
| `driver` / `drivers` | 单个驱动名，或多个驱动的列表；后者可并存 |
| `serial_port` | `auto` = 让驱动自己认领；也可写死 `COM4` |
| `baud` | `0` = 用驱动里的 `DEFAULT_BAUD` |
| `buzzer` | 默认 `false`（办公室静音），`demo` 模式会临时打开 |

多盏灯并存的前提是 `probe()` 能分辨彼此。认不出来就在各自的配置里写死 `serial_port`。

---

## 2. 驱动契约

```python
NAME = "your-lamp"          # 必填，与文件名一致
DEFAULT_BAUD = 9600         # 可选

def probe(port, baud):      # 可选，port="auto" 时用来认领串口
    return True

class Driver:
    def __init__(self, api, cfg): ...
    def open(self): ...                      # 必填，失败就抛异常
    def close(self): ...                     # 必填
    def apply(self, state, force=False): ...  # 必填
    def beep(self, times=1): ...             # 可选
```

### `state` 是什么

```python
{"green": bool, "yellow": bool, "red": bool, "blue": bool}
```

这是**灯语层**的状态，不是颜色。驱动负责把它变成自己设备的表达方式：

| 你的灯 | 怎么实现 |
|---|---|
| 三色/多层，每路独立 | 每路一个开关，直接照搬 |
| 单颗 RGB，一次只能一色 | `color = api.reduce(state)` 取最严重的一色 |
| 只有红绿两色 | 黄降级成红或绿，自己定规则，写在注释里 |
| 需要混色 | 自己算 PWM，`api.reduce` 可不用 |

`api.reduce()` 的优先级是固定的：**红（阻塞）> 蓝（离线）> 黄（待确认）> 绿（在跑）**。
和你自己发明一套优先级相比，用它的好处是所有灯表现一致。

### `force` 是干什么的

核心每 5 秒会用 `force=True` 重发一次状态。原因是有些灯**只写不读**，拔掉线根本发现不了；
只有真的写一次、写失败，核心才知道该重连。

所以：`force=True` 时必须真的把状态发出去，**不能因为「和上次一样」就跳过**。

---

## 3. 三步写一个驱动

### 第一步：抄模板

```bash
cp drivers/example.py drivers/your-lamp.py
```

### 第二步：按厂家协议填 `apply()`

`apply` 每收到一次状态变化就会被调用一次（外加每 5 秒的强制重发）。
内部记得做两件事：

1. **只发变化的通道**，减少串口抖动；
2. **缓存上一次状态**，但 `force=True` 时绕过缓存。

参考两个真实驱动（都在本地，未入库）：
- 三色灯、4 字节帧、只写不读 —— 每次只发变化的那一路；
- 单灯 Modbus、寄存器写入 —— 一帧把所有寄存器写完，避免中间态闪烁。

### 第三步：配好并验证

```bash
python alight.py doctor                  # 看驱动列表、串口、能否打开
python alight.py lamp red yellow green   # 逐路点灯，肉眼确认
python alight.py                         # 正常跑，灯跟着事件走
```

---

## 4. `probe()` 怎么写

`serial_port` 填 `auto` 时，核心拿 `probe()` 挨个串口问「这是不是你」。
**认不出来就返回 `False`，不要返回 `True` 蒙混过关**——否则多盏灯会互相抢端口。

三种常见做法，从强到弱：

| 情况 | 做法 |
|---|---|
| 设备会应答 | 发一条读命令，校验应答（最可靠） |
| 只写不读 | 按 USB 芯片 PID 认，例如 `%04X % p.pid == "5523"` |
| 同一型号多盏 | 认不出，改用写死端口 + 不同 `driver` 配置 |

```python
def probe(port, baud):
    import serial.tools.list_ports as lp
    for p in lp.comports():
        if p.device == port and p.pid:
            return "%04X" % p.pid == "7523"
    return False
```

---

## 5. 验收清单

| # | 场景 | 期望 |
|---|---|---|
| 1 | `doctor` | 能列出驱动、打开设备、不报错 |
| 2 | `lamp red/yellow/green` | 三色都对，不串色 |
| 3 | 三路同时亮 | 不互相压制（单色灯则应显示最严重的一色） |
| 4 | 拔掉 USB 再插回 | 端口号变了也能自动恢复 |
| 5 | 灯没插 | 悬浮窗照常工作，后台退避重连，不刷屏 |
| 6 | 演示模式 | 有声音；正常模式全程静音 |
| 7 | 连续闪 3 下 | 干脆停下，不会自己一直闪 |

---

## 6. 常见坑

- **把「收到数据」当成「设备应答」**。USB-485 适配器会把发送内容原样回显，
  连垃圾字节都能收回来。判断在线要看**内容是否合理**，不能只看有没有收到字节。
- **用设备自带的闪烁模式**。多数灯的「闪烁」是一直闪，无法表达「闪 3 下就停」。
  让核心的渲染层去切亮/灭，驱动只负责单次开关。
- **上电自检 / 蜂鸣**。不少工业灯上电会闪一下、响一声。办公室用必须关掉——
  写寄存器或发静音指令，放在 `open()` 里最先做。
- **轮询心跳**。只写型设备没有心跳可言，靠核心的定期重发就够了，不要在驱动里再开线程轮询。

---

## 7. 让 AI 帮你写

不知道怎么下手？把 `DRIVER_PROMPT.md` 整个丢给你的 Agent，附上厂家协议，
它就能把这个驱动写出来并自己验证。
