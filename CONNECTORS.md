# 连接器开发指南

本文写给三类人（或 Agent）：

1. 想让自己的 Agent / harness 点亮 alight 的开发者；
2. 被要求「给 alight 写一个连接器」的 AI Agent —— 读完这份文档你应该能独立完成；
3. 想给本项目提交新连接器的贡献者。

核心只有一句话：**连接器把某个 harness 的生命周期事件，翻译成 alight 的标准事件。**
灯语、颜色、闪烁都由 alight 决定，连接器**不要**关心灯怎么亮。

> 下文中的 `alight` 都指代启动入口：完整写法是 `python alight.py`，
> 也可以把它包成 `alight.cmd` 放进 `PATH`（见 2.1）。

---

## 1. 事件契约

这是唯一需要遵守的接口。你只需要上报「发生了什么」，不需要上报状态码或颜色。

| 标准事件 | 含义 | alight 的动作 |
|---|---|---|
| `session.start` | 会话开始 | 绿常亮 + 绿眨 3 下 |
| `turn.start` | 新一轮任务开始 | 绿常亮 + 绿眨 3 下 |
| `tool.before` | 开始调用工具 | 绿常亮 |
| `thinking` / `generating` | 模型在生成（无工具调用） | 绿常亮 |
| `permission` | 等待用户授权 / 确认 | 黄常亮 + 黄眨 3 下 |
| `question` | 等待用户回答问题 | 黄常亮 + 黄眨 3 下 |
| `resume` | 阻塞解除，继续执行 | 绿常亮 |
| `turn.end` | 本轮结束（成功） | 熄灭 + 绿闪 5 下 |
| `session.end` | 会话关闭 | 熄灭 |
| `blocked` | 会话阻塞，需要人介入 | 红闪 3 下，之后常亮 |
| `resolved` | 阻塞解除 | 红灯熄灭（不影响其它层） |
| `error` / `fail` / `warning` | 非阻塞错误 | **不上灯**（忽略） |

### 红灯的规则

只有一条：**阻塞异常出现时闪红灯，然后保持红灯亮；异常解除时关掉红灯。**
`fatal` / `crash` 是 `blocked` 的别名，行为完全相同，不用区分档位。

| 情况 | 上报什么 |
|---|---|
| 工具调用失败，Agent 自己重试并继续 | `error`（忽略，灯不变） |
| 测试失败，Agent 继续修复 | `error`（忽略） |
| 权限被拒、认证失效、Agent 停下来等人 | **`blocked`** |
| 连续重试耗尽、Agent 放弃 | **`blocked`** |
| 阻塞解除，继续干活 | **`resume`**（回绿） |
| 阻塞解除，本轮也结束了 | **`resolved`**（熄灯） |

判断不了是否阻塞时，**宁可报 `error`（不上灯），也不要报 `blocked`（假红）**。

### 多 Agent 不冲突

阻塞标记**按 Agent 独立记录**，红灯层是一个聚合结果：

- A 阻塞、B 在跑 → 绿 + 红同时亮；
- A 解除、B 仍阻塞 → 红灯**保持**；
- 全部解除 → 红灯才灭；
- 任何解除动作都不影响绿、黄两层。

每条事件自动刷新该 Agent 的 TTL（默认 90 秒）。超时会被判为 `stuck`（黄常亮），不会一直停在绿色。

### 契约的三条性质

- **幂等**：同一个事件重复上报没有副作用。
- **无序**：不需要保证顺序，也不要求成对出现。丢了 `turn.end` 也只是多亮一会儿，超时后自动回落。
- **可丢**：网络或进程问题导致某条没送到，不影响正确性，下一次事件或 TTL 会纠正。

所以连接器可以「发完即忘」，不需要重试、不需要队列、不需要确认。

---

## 2. 三种上报通道

| 通道 | 命令 | 启动开销 | 适用 |
|---|---|---|---|
| CLI | `alight emit <agent> <event> [session]` | ~150ms | 低频事件、手动测试 |
| HTTP `/emit` | `curl --max-time 1 ...` | ~25ms | **hooks 首选** |
| HTTP `/report` | 直接设置 `state` | ~25ms | 需要精确控制 TTL / 状态时 |

通道二选一即可，三种最终都写进同一个注册表。

### CLI

```bash
alight emit claude turn.start
alight emit claude permission s1
```

> 需要把 `alight.py` 所在目录加入 `PATH`，或写成完整路径。Windows 上建议创建一个 `alight.cmd`：
> ```bat
> @echo off
> python "F:\agent-alight\alight.py" %*
> ```

### HTTP

```bash
curl -s --max-time 1 -X POST http://127.0.0.1:7788/emit \
  -H "Content-Type: application/json" \
  -d "{\"agent\":\"claude\",\"event\":\"permission\",\"session\":\"s1\"}"
```

响应：

```json
{"ok": true, "state": "waiting"}
```

### `/report`（更底层）

```json
{"id": "claude#s1", "state": "working", "ttl": 90, "name": "claude"}
```

`state ∈ {idle, working, waiting, error}`。`/emit` 就是把它包了一层事件映射，优先用 `/emit`。

---

## 3. 最小连接器

一个合法的连接器只需要「在某件事发生时，发一个事件」。

### Shell

```bash
alight emit myagent turn.start || true
```

### Python（不依赖 alight.py）

```python
import json, socket

def emit(agent, event, session=""):
    try:
        s = socket.create_connection(("127.0.0.1", 7788), timeout=1)
        body = json.dumps({"agent": agent, "event": event, "session": session})
        s.sendall((
            "POST /emit HTTP/1.0\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n{body}"
        ).encode())
        s.close()
    except OSError:
        pass          # 灯没开时静默失败，绝不影响主流程
```

### Node

```js
const http = require("http");
function emit(agent, event, session = "") {
  const body = JSON.stringify({ agent, event, session });
  const req = http.request(
    { host: "127.0.0.1", port: 7788, path: "/emit", method: "POST",
      headers: { "Content-Type": "application/json" },
      timeout: 1000 },
    () => {}
  );
  req.on("error", () => {});
  req.on("timeout", () => req.destroy());
  req.end(body);
}
```

---

## 4. 找到你那个 harness 的接入点

不同工具差异很大。按下面的顺序找，**能走 hooks 就不要走被动探测**。

### 4.1 探测清单

| 步骤 | 做什么 | 怎么确认 |
|---|---|---|
| 1 | 查有没有 hooks | 配置文件里搜 `hook`、`notify`、`on_`、`event` |
| 2 | 查有没有插件 / MCP | 搜 `mcp`、`plugin`、`extension`、`command` |
| 3 | 查有没有 CLI 事件参数 | `<tool> --help` 搜 `notify`、`hook` |
| 4 | 都没有 → 被动探测 | 见 4.4 |

### 4.2 常见配置位置

| Harness | 配置 | 接入点 |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | `hooks`：`SessionStart` / `PreToolUse` / `Notification` / `Stop` / `SessionEnd` |
| TRAE | `%userprofile%/.trae-cn/hooks.json` | `hooks`：`UserPromptSubmit` / `PreToolUse` / `Notification` / `Stop`（注意是 `hooks.json`，不是 `settings.json`） |
| Codex CLI | `~/.codex/config.toml` | `notify = [...]`（仅整轮完成） |
| Gemini CLI | `~/.gemini/settings.json` | `hooks`（BeforeTool / AfterTool 等） |
| Cline / Roo Code | 扩展设置 | MCP server |
| Continue | `~/.continue/config.yaml` | MCP server / 自定义命令 |
| 自建 Agent | — | 直接调 HTTP |

> 以上以你安装的版本为准，先用 4.1 的方法确认，不要照抄。

### 4.3 hooks 的写法

以 Claude Code 为例（`~/.claude/settings.json`）：

```json
{
  "hooks": {
    "PreToolUse": [
      { "hooks": [ { "type": "command", "command": "alight emit claude tool.before" } ] }
    ],
    "Notification": [
      { "matcher": "permission_prompt",
        "hooks": [ { "type": "command", "command": "alight emit claude permission" } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command", "command": "alight emit claude turn.end" } ] }
    ]
  }
}
```

要点：

- hook 里**只做一件事**：发事件。不要在里面做判断、读大文件、解析整个 payload。
- 加 `|| true` / `; exit 0`，保证 hook 永远返回成功。
- Windows 上用 `alight.cmd`，避免路径和空格问题。

TRAE 的实测配置（`%userprofile%/.trae-cn/hooks.json`，全局生效）：

```json
{
  "version": 1,
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command",
        "command": "curl.exe -s -o NUL -m 1 \"http://127.0.0.1:7788/emit?agent=TRAE&event=turn.start\"" } ] }
    ],
    "PreToolUse": [
      { "hooks": [ { "type": "command",
        "command": "curl.exe -s -o NUL -m 1 \"http://127.0.0.1:7788/emit?agent=TRAE&event=tool.before\"" } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command",
        "command": "curl.exe -s -o NUL -m 1 \"http://127.0.0.1:7788/emit?agent=TRAE&event=turn.end\"" } ] }
    ],
    "Notification": [
      { "matcher": "permission_prompt|ask_user_question|browser_interaction|document_review",
        "hooks": [ { "type": "command",
          "command": "curl.exe -s -o NUL -m 1 \"http://127.0.0.1:7788/emit?agent=TRAE&event=permission\"" } ] },
      { "matcher": "idle_prompt",
        "hooks": [ { "type": "command",
          "command": "curl.exe -s -o NUL -m 1 \"http://127.0.0.1:7788/emit?agent=TRAE&event=turn.end\"" } ] }
    ]
  }
}
```

几条踩过的坑：

- TRAE 的 hook 在 Windows 上跑在 PowerShell 里，POST 的 JSON body 转义极易出错（会被拆成 `{agent:TRAE}`），所以用 GET 接口。
- `Notification` 只匹配 `permission_prompt` 会漏掉一半的「等你」场景：智能体提问等回答是 `ask_user_question`，浏览器交互是 `browser_interaction`，文档审阅是 `document_review`。这几个都要一起匹配，否则你让用户确认时灯仍然是绿的。
- `-o NUL` 必须加：`UserPromptSubmit` 的 stdout 会被当成附加上下文塞给模型，不屏蔽会污染对话。
- 「设置 > Hooks」里的**运行方式**要选「本地自动运行」，沙箱会拦掉到 `127.0.0.1` 的请求。
- 配置改完要重启 TRAE，hook 是在会话启动时加载的。
- `PreToolUse` 每次工具调用都会触发，约 200ms 开销。嫌慢可以删掉这一段，代价是「用户点了允许之后黄灯要等整轮结束才灭」。

### 4.4 被动探测（没有 hooks 时）

只能判断「在跑 / 没跑」，**判不出「等你确认」**。所以这类连接器只能点亮绿和红。

| 信号 | 判定 | 采样 |
|---|---|---|
| 进程树 CPU 持续 >15%（30s 窗口） | working | 5s |
| 出现 git / node / python / ripgrep 子进程 | working | 5s |
| 窗口标题变化（含「生成中」「Working」） | working | 2s |
| 日志文件 mtime 变化 | working | 5s |
| 以上都静止 >2min | idle | — |

建议实现成独立的 watcher 进程，用 `session = 进程名` 区分不同实例。

---

## 5. 会话隔离

**一个 harness 可能同时开多个会话。** 如果 id 都用 `claude`，一个会话结束就会把另一个刷成空闲。

规则：`id = <agent>#<session>`。

```bash
alight emit claude turn.start s1
alight emit claude turn.start s2
alight emit claude turn.end   s1      # s2 不受影响
```

- `agent` 用于显示名和分组；
- `session` 只要在同一 harness 内唯一即可（PID、终端编号、hook 提供的 session_id 都行）；
- 不传 session 时退化为单实例，适合只会开一个窗口的工具。

---

## 6. 容错规范（必须遵守）

连接器跑在 Agent 的关键路径上，写错会拖慢甚至卡死对方的工具调用。

| 要求 | 做法 |
|---|---|
| 超时 | 连接和写各 1 秒，`curl` 用 `--max-time 1` |
| 静默失败 | 灯不在、端口不通、超时 —— 一律吞掉，返回成功 |
| 不重试 | 事件可丢，重试只会放大延迟 |
| 不等响应 | 发完就关，不解析回复 |
| 不解析大 payload | hook 的 stdin 可能是几 MB 的 JSON，别整体读 |
| 不加日志 | 不要往 stdout 打印，某些 harness 会把 stdout 当协议内容 |

参考实现（Python，见第 3 节）已经满足以上全部要求。

---

## 7. 测试与验收

### 单元自测

不启动 GUI 也能测：

```bash
# 终端 A：启动灯
python alight.py

# 终端 B：发事件
alight emit test turn.start
alight emit test permission
alight emit test turn.end
alight status
```

### 验收清单

| # | 场景 | 期望 |
|---|---|---|
| 1 | 正常上报 | 3 秒内灯变化 |
| 2 | 灯没启动 | 连接器不报错、不卡住、主流程继续 |
| 3 | 同一事件连发 10 次 | 灯不乱闪（幂等） |
| 4 | 两个会话并行 | 一个结束，另一个仍亮 |
| 5 | 只发 `turn.start` 不发结束 | 90 秒后转黄（stuck），不假装在跑 |
| 6 | hook 延迟 | 单次调用 < 50ms（curl）/ < 200ms（CLI） |
| 7 | 发 `error`（非阻塞） | 灯**不变**，不出现红色 |
| 8 | 两个会话都发 `blocked`，解除一个 | 红灯保持，直到全部解除 |

---

## 8. 提交你的连接器

目录约定：

```
adapters/
  claude-code/
    README.md        安装步骤、截图
    install.ps1      幂等安装脚本
    hooks.json       配置片段
  codex/
  ...
```

要求：

- 一个连接器一个目录，自带 README（装什么、改哪个文件、怎么卸载）；
- 安装脚本必须**幂等**且**不覆盖用户已有配置**（读写前备份）；
- 卸载脚本能还原；
- 在 PR 描述里贴第 7 节的验收结果。

---

## 9. 一页速查

```
事件：session.start / turn.start / tool.before / thinking
      permission / question
      turn.end / session.end
      blocked / fatal / crash        ← 红闪 3 下，然后常亮
      resolved / resume              ← 红灯熄灭
      error / fail / warning          ← 忽略，不上灯

通道：alight emit <agent> <event> [session]
      POST http://127.0.0.1:7788/emit
      {"agent":"x","event":"turn.start","session":"s1"}

id  ：<agent>#<session>      不传 session 则单实例
TTL ：90s，超时转黄（stuck）
硬约束：1s 超时 · 失败静默 · 不重试 · 不求响应 · 报不出阻塞就别报红
```

---

MIT License · 见 [README](README.md)
