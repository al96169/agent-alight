# alight

给电脑上同时跑着的多个 AI Agent 配一盏物理状态灯。三层塔灯、360° 可视、全程静音。

> 当前是 **v0.1 软件验证版**：灯语、多 Agent 聚合、事件模型已完整实现，先用桌面悬浮窗跑；
> 硬件（USB 串口三色灯）的适配层已预留，协议确定后只改一处编码即可。

![preview](preview.png)

## 为什么做这个

本机经常同时跑 TRAE、Claude Code、Codex、豆包等好几个 Agent，人在办公室做别的事。
状态栏只有坐下来才看得见，弹窗和提示音又会打扰同事。

所以需要一盏**远处能读懂、不发声、不依赖手机**的灯，只回答一个问题：**现在要不要过去看一眼。**

现有方案的问题：商业 busy light 都是单面板（有朝向）、只支持单会话；开源项目多是「一个 Agent 一盏灯」。
本项目把**多 Agent 聚合 + 每层独立语义 + 360° 全向**放在一起。

## 架构

```mermaid
flowchart LR
    subgraph H["Harness 工具"]
        H1["Claude Code"]
        H2["Codex"]
        H3["TRAE / 豆包"]
        H4["自建 Agent"]
    end

    subgraph A["连接器 · 各家自行实现"]
        A1["hooks 适配"]
        A2["MCP / CLI"]
        A3["被动探测"]
    end

    subgraph C["alight · 本工具"]
        C1["事件聚合<br/>每层独立"]
        C2["灯语渲染<br/>持续态 + 事件"]
        C3["色彩归并<br/>多层 → 单色"]
        C4["ModbusTransport<br/>唯一硬件适配点"]
    end

    L["报警灯<br/>KiraDana KD-ALB"]

    H1 --> A1
    H2 --> A1
    H4 --> A2
    H3 --> A3
    A1 -->|"HTTP / CLI"| C1
    A2 --> C1
    A3 --> C1
    C1 --> C2 --> C3 --> C4 -->|"Modbus RTU"| L
```

| 层 | 谁负责 | 产出 |
|---|---|---|
| Harness | 各工具自己 | 生命周期事件（开始 / 待确认 / 结束 / 阻塞） |
| 连接器 | 各工具或社区，**不在本仓库** | 把自家事件翻译成标准事件，调 HTTP `/emit` 或 CLI |
| alight | 本仓库 | 多 Agent 聚合、灯语与闪烁编排 |
| 色彩归并 | 本仓库 `ModbusTransport` | 多层归并成一个颜色（单灯硬件） |
| 设备驱动 | 本仓库 `kiradana_lamp.py` | 把颜色编码成厂家 Modbus 帧 |
| 灯光设备 | 厂家 | 亮 / 灭 |

连接器只依赖事件契约（见 [CONNECTORS.md](CONNECTORS.md)），所以任何 harness 都能自己接；alight 只依赖「每层一个开关」的抽象，不关心灯长什么样。

### 换了设备要改哪里

不同厂家的灯，通信协议通常不一样（帧格式、校验、寄存器地址）。换设备时只需要动两处：

1. `kiradana_lamp.py` 的 `KiraLamp`（或新写一个驱动类），负责「设颜色 / 开关 / 静音」；
2. `alight.py` 的 `ModbusTransport._connect()`，把驱动类接进来。

**聚合逻辑、灯语、连接器都不用动。**

当前适配的设备是 KiraDana **KD-ALB** 系列（USB/RS485/RS232，Modbus RTU 从站，默认站号 1、9600 8N1）：

| 寄存器 | 作用 |
|---|---|
| `0x0001` / `0x0002` / `0x0003` | 红 / 蓝 / 绿 PWM，0–1999 |
| `0x0004` | 灯使能 0/1 |
| `0x0005` | 闪烁周期 ms（0=常亮） |
| `0x0006` | 蜂鸣音调（0=静音） |
| `0x00FC` | 上电配置（写 `0x01` = 关自检 + 不点亮 + 静音） |
| `0x00FD` | 在位标识，读回 `0xA5A5` |

驱动启动时会先写 `0x00FC=0x01` 关掉**上电自检和蜂鸣**，对应「放办公室不能响」的要求。

## 灯语

每一层是独立的存在性指示器；**持续状态用常亮，瞬时事件用闪烁，两者叠加而不是互相覆盖**。

| 灯 | 动效 | 含义 |
|---|---|---|
| 全灭 | — | 完全空闲 |
| 绿 | 常亮 | 有任务在跑 |
| 绿 | 眨 3 下 | 有新任务开始 |
| 绿 | 慢闪 5 下 | 任务完成 |
| 黄 | 常亮 | 有待确认事项 |
| 黄 | 眨 3 下 | 有新的待确认事项 |
| 红 | 闪 3 下后常亮 | 有会话阻塞，需要人介入 |
| 红 | 熄灭 | 阻塞解除 |
| 红黄绿 | 逐层亮 + 全闪 2 次 | 开机自检（无声） |

**红灯只有一条规则**：阻塞异常出现 → 闪 3 下 → 常亮；异常解除 → 熄灭。
工具报错、测试失败、重试成功这类非阻塞错误一律不上灯——否则一次假红就会让人永久不再信任这盏灯。
红灯按 Agent 独立记录，多个 Agent 同时阻塞时红灯保持亮，全部解除才熄灭，且不影响绿黄两层。

两条设计取舍：

- **红色只表示故障。** 完成用绿，避免「好事的红」和「坏事的红」混在一起，远处不用数闪次。
- **「眨 N 下」是在当前状态上 toggle。** 绿灯已经常亮时，新任务开始会先熄灭再亮，否则根本看不见。

### 单灯硬件怎么显示「三层」

本项目适配的第一款实机是 **KiraDana KD-ALB**：一颗 RGB 灯珠 + 蜂鸣器，Modbus RTU，同一时刻只能显示一个颜色。
所以上表的三层在单灯上会被压成一个颜色，按严重度归并：

```
阻塞(红) > 离线(蓝) > 待确认(黄) > 在跑(绿) > 熄
```

只要有会话阻塞就显示红，红解除后自动回落到黄或绿。闪烁仍由渲染层每 40ms 切换亮/灭实现，
不依赖设备自身的闪烁周期（这样「闪 3 下就停」才可控）。

要真正做到多层同时亮，需要换成多层塔灯（每层一路开关）。

## 快速开始

需要 Windows + Python 3.9+。软件悬浮灯**零第三方依赖**；接硬件只多一个 `pyserial`。

```bash
git clone https://github.com/al96169/agent-alight.git
cd agent-alight
python alight.py
```

窗口出现在屏幕右下角。另开一个终端上报状态：

```bash
python alight.py emit claude turn.start      # 绿常亮 + 绿眨 3 下
python alight.py emit claude permission      # 黄常亮 + 黄眨 3 下
python alight.py emit claude turn.end        # 熄灭 + 绿闪 5 下
python alight.py emit claude blocked         # 红闪 3 下 + 红常亮
python alight.py emit claude resolved        # 红灯熄灭
python alight.py status                      # 查看所有 Agent
```

窗口交互：拖动移动、右键菜单（静音 / 自检 / 状态 / 退出）、双击看详情、`ESC` 退出。

演示全部灯语：

```bash
python alight.py demo
```

### 接硬件

```bash
python -m pip install pyserial
copy alight.example.json alight.json     # 改成你的串口号
python alight.py doctor                  # 诊断：串口在不在、灯有没有应答
python alight.py lamp red yellow green blue off   # 直接点灯，不开窗口
python alight.py                         # 正常启动，灯跟着状态变
```

灯没接上也不会报错，悬浮窗照常工作，后台每 1–30 秒重试一次连接。

## HTTP API

监听 `127.0.0.1:7788`，只绑本机。

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/emit` | 语义事件 `{"agent","event","session"?}` |
| POST | `/report` | 直接上报状态 `{"id","state","ttl"}` |
| POST | `/mute` | `{"on": true}` |
| POST | `/selftest` | 触发一次自检 |
| GET | `/status` | 当前分层状态与所有 Agent |

```bash
curl -s --max-time 1 -X POST http://127.0.0.1:7788/emit \
  -d "{\"agent\":\"mybot\",\"event\":\"turn.start\"}"
```

## 接入你的 Agent

不同 harness 的接入方式（hooks / MCP / 被动探测）和连接器开发规范，见：

**[CONNECTORS.md](CONNECTORS.md)**

## 硬件

### 当前实机：KiraDana KD-ALB

成品工业报警灯，USB（CH340/CH341 虚拟串口）直连电脑，无需自搭电路。

- **单灯**：一颗 RGB 灯珠，7 种颜色，带蜂鸣器
- **协议**：Modbus RTU 从站，默认站号 1、9600 8N1
- **静音**：驱动启动即写 `0x00FC=0x01` 关掉上电自检，蜂鸣音量写 0
- **360°**：圆柱乳白罩，全向可视

### 规划中：多层塔灯

如果要多层同时亮（真正独立的三色），需要工业塔灯 + ESP32-C3 + 3 路 MOS，约 ¥45–55：
共阳极、低电平驱动、无蜂鸣器、PWM ≥1kHz。届时只需新增一个 `Transport` 子类，聚合逻辑不用改。

## License

MIT
