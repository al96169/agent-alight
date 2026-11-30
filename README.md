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
        C3["SerialLampTransport<br/>唯一硬件适配点"]
    end

    L["三色报警灯<br/>红 / 黄 / 绿"]

    H1 --> A1
    H2 --> A1
    H4 --> A2
    H3 --> A3
    A1 -->|"HTTP / CLI"| C1
    A2 --> C1
    A3 --> C1
    C1 --> C2 --> C3 -->|"4 字节串口协议"| L
```

| 层 | 谁负责 | 产出 |
|---|---|---|
| Harness | 各工具自己 | 生命周期事件（开始 / 待确认 / 结束 / 阻塞） |
| 连接器 | 各工具或社区，**不在本仓库** | 把自家事件翻译成标准事件，调 HTTP `/emit` 或 CLI |
| alight | 本仓库 | 多 Agent 聚合、灯语与闪烁编排 |
| 设备驱动 | 本仓库 `kundi_lamp.py` | 把「哪层亮」编码成厂家字节帧 |
| 灯光设备 | 厂家 | 亮 / 灭 |

连接器只依赖事件契约（见 [CONNECTORS.md](CONNECTORS.md)），所以任何 harness 都能自己接；alight 只依赖「每层一个开关」的抽象，不关心灯长什么样。

### 换了设备要改哪里

不同厂家的灯，通信协议通常不一样（帧格式、校验、地址映射）。换设备时只需要动两处：

1. `kundi_lamp.py` 的 `KundiLamp`（或新写一个驱动类），负责「哪一路开 / 关 / 闪」；
2. `alight.py` 的 `SerialLampTransport._connect()`，把驱动类接进来。

**聚合逻辑、灯语、连接器都不用动。**

当前适配的设备是 **昆迪三色报警灯**（USB 串口，9600 8N1），协议极简，**4 字节、只写不读**：

```
A0 | 地址 | 操作 | 校验        校验 = 前三字节相加取低 8 位
```

| 地址 | 含义 | 操作 | 含义 |
|---|---|---|---|
| `01` | 黄灯 | `00` | 关闭 |
| `02` | 绿灯 | `01` | 打开 |
| `03` | 红灯 | `02` | 闪烁 |
| `04` | 蜂鸣 | | |
| `05` / `06` / `07` | 黄/绿/红 + 蜂鸣 | | |
| `00` | 全部 | | |

例：`A0 03 01 A4` = 打开红灯，`A0 00 00 A0` = 全灭。

因为设备没有应答，驱动**不做轮询和心跳**，只按状态变化写；这也意味着掉线无法自动发现，重连时会把当前状态整体重发一遍。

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

### 三路独立，可以同时亮

实机是昆迪三色灯，红/黄/绿三路彼此独立，所以「绿 = 在跑、黄 = 待确认、红 = 阻塞」可以同时出现，
远处一眼就能看出「有活干、但有一件事卡住了」。

闪烁不依赖设备自带的闪烁模式，而是由渲染层每 40ms 切换亮/灭——
这样「闪 3 下就停」才可控，也不会出现设备闪个不停。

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
copy alight.example.json alight.json     # 改成你的串口号（如 COM5）
python alight.py doctor                  # 检查串口能否打开
python alight.py lamp test               # 依次点亮红/黄/绿，肉眼确认
python alight.py lamp probe              # 不知道波特率时，逐档扫描
python alight.py                        # 正常启动，灯跟着状态变
```

灯没接上也不会报错，悬浮窗照常工作，后台每 1–30 秒重试一次连接。
这套协议只写不读，设备不会回话，所以**能不能亮只能看灯**。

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

### 当前实机：昆迪三色报警灯

成品工业三色灯，USB 串口直连电脑（CH340/CH341 虚拟串口），无需自搭电路。

- **三路独立**：红 / 黄 / 绿各自开关，可同时亮
- **协议**：4 字节，`A0 | 地址 | 操作 | 校验`，只写不读，9600 8N1
- **静音**：协议里蜂鸣是独立地址（`04`），驱动从不发送，所以全程无声
- **360°**：圆柱灯罩，全向可视

上一版曾按另一家厂商（KiraDana，Modbus RTU）的资料写过一版驱动，后确认实物不是那一款，已删除。

## License

MIT
