# alight

给电脑上同时跑着的多个 AI Agent 配一盏物理状态灯。三层塔灯、360° 可视、全程静音。

> 当前 **v0.2**：灯语、多 Agent 聚合、事件模型完整实现；硬件走 `drivers/` 插件，
> 已实测两款完全不同的三色灯（4 字节自定义帧 / Modbus RTU），可以同时插在一台机器上。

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
        C3["DriverTransport<br/>只认「哪几层亮」"]
    end

    subgraph D["drivers/ · 每人自己写"]
        D1["vendor-a.py"]
        D2["vendor-b.py"]
    end

    L["任意报警灯"]

    H1 --> A1
    H2 --> A1
    H4 --> A2
    H3 --> A3
    A1 -->|"HTTP / CLI"| C1
    A2 --> C1
    A3 --> C1
    C1 --> C2 --> C3
    C3 --> D1 --> L
    C3 --> D2 --> L
```

| 层 | 谁负责 | 产出 |
|---|---|---|
| Harness | 各工具自己 | 生命周期事件（开始 / 待确认 / 结束 / 阻塞） |
| 连接器 | 各工具或社区，**不在本仓库** | 把自家事件翻译成标准事件，调 HTTP `/emit` 或 CLI |
| alight 核心 | 本仓库 | 多 Agent 聚合、灯语与闪烁编排 |
| 驱动插件 | **各人自己写，放本地 `drivers/`** | 把「哪层亮」编码成厂家协议的字节 |
| 灯光设备 | 厂家 | 亮 / 灭 |

核心不认识任何厂商，只认「哪几层该亮」这个抽象；驱动只认协议，不关心灯语。
两边靠一份很小的契约对接（见 [DRIVERS.md](DRIVERS.md)）。

### 换灯 = 加一个文件

不同厂家的协议千差万别（帧格式、校验、地址映射、有没有应答）。
接一盏新灯**不需要改核心**：

1. 复制 `drivers/example.py` 成 `drivers/<你的灯>.py`；
2. 按厂家协议实现 `open / close / apply / beep`；
3. `alight.json` 里写 `"driver": "<你的灯>"`。

`drivers/` 默认被 `.gitignore` 排除，只有模板会进仓库——厂商协议和私有实现留在本地。

一台机器插多盏灯时，把配置写成列表，状态会同时发给每一盏：

```json
"drivers": [{"driver": "lamp-a"}, {"driver": "lamp-b"}]
```

不知道怎么下手？[DRIVERS.md](DRIVERS.md) 是契约和验收清单，
[DRIVER_PROMPT.md](DRIVER_PROMPT.md) 是一段可以直接丢给 AI 的提示词，让它把驱动写完并自测。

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

### 多层可以同时亮

红/黄/绿若在硬件上彼此独立，三层就能同时出现：
「有活干、但有一件事卡住了」一眼可辨。
单色灯则由驱动用 `api.reduce()` 归并成最严重的一色，表现依然一致。

闪烁不依赖设备自带的闪烁模式，而是由渲染层每 40ms 切换亮/灭——
这样「闪 3 下就停」才可控，也不会出现设备闪个不停。

## 快速开始

需要 Windows + Python 3.9+。软件悬浮灯**零第三方依赖**；接硬件只多一个 `pyserial`。

```bash
git clone https://github.com/al96169/agent-alight.git
cd agent-alight
python alight.py
```

Windows 也可以直接双击包里的 `启动.bat`（会先检查 Python 是否装好）。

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

退出时会自动把灯全灭。如果进程被强杀（任务管理器、`Stop-Process`），灯会停在最后一个状态，
用 `python alight.py off` 手动灭一次即可。

演示全部灯语：

```bash
python alight.py demo
```

### 接硬件

```bash
python -m pip install pyserial
cp drivers/example.py drivers/my-lamp.py   # 按厂家协议改这个文件
copy alight.example.json alight.json       # 填 "driver": "my-lamp"
python alight.py doctor                    # 看驱动、串口、能否打开
python alight.py lamp red yellow green     # 逐路点灯，肉眼确认
python alight.py                           # 正常启动，灯跟着状态变
```

灯没接上也不会报错，悬浮窗照常工作，后台每 1–30 秒重试一次连接。
只写不读的设备不会回话，所以**能不能亮只能看灯**。

驱动怎么写见 [DRIVERS.md](DRIVERS.md)。

## HTTP API

监听 `127.0.0.1:7788`，只绑本机。

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/emit` | 语义事件 `{"agent","event","session"?}` |
| GET | `/emit?agent=&event=` | 同上，给 shell hook 用，一行 `curl` 即可 |
| POST | `/report` | 直接上报状态 `{"id","state","ttl"}` |
| POST | `/mute` | `{"on": true}` |
| POST | `/selftest` | 触发一次自检 |
| GET | `/status` | 当前分层状态与所有 Agent |

```bash
curl -s --max-time 1 "http://127.0.0.1:7788/emit?agent=mybot&event=turn.start"
```

## 接入你的 Agent

不同 harness 的接入方式（hooks / MCP / 被动探测）和连接器开发规范，见：

**[CONNECTORS.md](CONNECTORS.md)**

## 硬件

任何「能被串口命令控制」的灯都能接，只要写一个驱动。本项目已实测两类：

| 类型 | 特点 | 驱动侧要点 |
|---|---|---|
| 三色灯，4 字节自定义帧 | 只写不读，每路一条指令 | 记忆上一状态，只发变化的通道 |
| 三色灯，Modbus RTU | 有应答，寄存器写 | 一帧写完全部寄存器，避免中间态闪烁 |

共同点：USB 转串口（CH340/CH341），9600 8N1，圆柱灯罩 360° 可视。
上电自检和蜂鸣都在 `open()` 里关掉，办公室环境全程无声。

驱动本身不进仓库，见 [DRIVERS.md](DRIVERS.md)。

## License

MIT
