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
        C3["SerialTransport<br/>唯一硬件适配点"]
    end

    L["灯光设备<br/>USB 串口三色灯"]

    H1 --> A1
    H2 --> A1
    H4 --> A2
    H3 --> A3
    A1 -->|"HTTP / CLI"| C1
    A2 --> C1
    A3 --> C1
    C1 --> C2 --> C3 -->|"串口协议"| L
```

| 层 | 谁负责 | 产出 |
|---|---|---|
| Harness | 各工具自己 | 生命周期事件（开始 / 待确认 / 结束 / 阻塞） |
| 连接器 | 各工具或社区，**不在本仓库** | 把自家事件翻译成标准事件，调 HTTP `/emit` 或 CLI |
| alight | 本仓库 | 多 Agent 聚合、灯语与闪烁编排 |
| 设备驱动 | 本仓库 `SerialTransport` | 把「哪层亮 + 闪烁」编码成厂家协议 |
| 灯光设备 | 厂家 | 亮 / 灭 |

连接器只依赖事件契约（见 [CONNECTORS.md](CONNECTORS.md)），所以任何 harness 都能自己接；alight 只依赖「每层一个开关」的抽象，不关心灯长什么样。

### 换了设备要改哪里

不同厂家的灯，串口协议通常不一样（字节格式、是否有校验、是逐层写还是整帧写）。换设备时只需要动一处：

1. 找到厂家协议文档（波特率、帧格式）；
2. 改 `alight.py` 里 `SerialTransport._write()` 的编码，或新增一个 `Transport` 子类；
3. 在 `alight.json` 里把 `transport` 指向新实现。

**聚合逻辑、灯语、连接器都不用动。** 现在的默认实现发的是 JSON Lines：

```json
{"v":1,"layers":{"g":1,"y":0,"r":0,"b":0}}
{"v":1,"ev":{"ch":"r","n":3,"on":250,"off":250}}
{"v":1,"hb":1}
```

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

**红灯只有一条规则**：阻塞异常出现 → 闪 3 下 → 常亮；异常解除 → 熄灭。
工具报错、测试失败、重试成功这类非阻塞错误一律不上灯——否则一次假红就会让人永久不再信任这盏灯。
红灯按 Agent 独立记录，多个 Agent 同时阻塞时红灯保持亮，全部解除才熄灭，且不影响绿黄两层。
| 红黄绿 | 逐层亮 + 全闪 2 次 | 开机自检（无声） |

两条设计取舍：

- **红色只表示故障。** 完成用绿，避免「好事的红」和「坏事的红」混在一起，远处不用数闪次。
- **「眨 N 下」是在当前状态上 toggle。** 绿灯已经常亮时，新任务开始会先熄灭再亮，否则根本看不见。

## 快速开始

需要 Windows + Python 3.9+，**无第三方依赖**（只用标准库）。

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
python alight.py emit claude error           # 红常亮 + 红急闪
python alight.py status                      # 查看所有 Agent
```

窗口交互：拖动移动、右键菜单（静音 / 自检 / 状态 / 退出）、双击看详情、`ESC` 退出。

演示全部灯语：

```bash
python alight.py demo
```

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

## 硬件（规划中）

目标硬件：二手工业多层信号灯（DC24V、常亮型、3–4 层）+ ESP32-C3 + 3 路 MOS，总成本约 ¥45–55。

- 接线：共阳极，低电平驱动，MOS 低边开关
- 静音：无蜂鸣器、无继电器、PWM ≥1kHz
- 360°：乳白扩散罩 + 层间隔光 + 顶部遮光檐

串口适配层在 `alight.py` 的 `SerialTransport`。换不同厂家的设备，只需按厂家协议改这一处，见上面的「换了设备要改哪里」。

## License

MIT
