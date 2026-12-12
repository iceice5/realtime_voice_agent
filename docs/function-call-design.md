# Function Call 设计：天小天消防语音助手

> 分支：`feature/function-call`  
> 工具定义文件：`tools/fire_tools.json`（可直接放进 `session.update.tools`）

## 1. 目标

- 把**安全关键、结构化、可审计**的回答交给工具，而不是让模型自由发挥。
- 工具执行放在 **FastAPI 服务端**，浏览器只负责采集/播放音频，不接触工具逻辑和知识库。
- 语音优先：工具返回可直接朗读的 `speak`，避免把 JSON 念给用户。
- 控制工具数量，减少模型选错工具和多轮往返。

## 2. 工具清单

| 工具 | 何时调用 | 关键参数 | 返回重点 |
| --- | --- | --- | --- |
| `get_emergency_guidance` | 正在发生的火灾、冒烟、燃气泄漏、人员被困、烧伤 | `scenario`（必填）、`location`、`people_at_risk`、`smoke_heavy` | 是否拨打 119、按优先级排序的动作、禁止事项 |
| `get_equipment_guide` | 灭火器/灭火毯/消火栓/面罩的选择、使用、检查 | `equipment`（必填）、`fire_class`、`context` | 适用性、步骤、注意事项 |
| `run_hazard_checklist` | 排查某个场所的火灾隐患 | `area`（必填）、`focus`、`max_items` | 风险项、整改建议 |
| `create_drill_plan` | 制定消防演练/疏散演练方案 | `scene`（必填）、`participants`、`duration_min` | 阶段流程、角色分工、检查清单 |
| `get_realtime_weather` | 查询城市当前实况、气温、降雨、风速和户外火险参考 | `city`（必填）、`region` | 实况描述、体感、湿度、风向风速、火险等级 |

**刻意不做**：不提供“帮我报警/派消防车”工具，避免让用户误以为助手能真实调度救援；不提供联网搜索，所有安全结论来自受控知识库。

## 3. 定义原则

- 工具名使用 `snake_case`，语义单一，四个工具之间不重叠。
- 必填参数尽量少，能推断的用可选参数；枚举值用英文 key，描述用中文。
- `description` 同时写“何时调用”和“何时不要调用”，降低误触发。
- 不收集姓名、电话、详细地址；`details` 限制 120 字符，仅用于判断火势/燃烧物。
- 参数由服务端再次校验，模型给错枚举值时返回安全兜底，而不是抛错给用户。

## 4. 统一返回契约

所有工具返回同一个外层结构，便于模型朗读和前端展示：

```json
{
  "ok": true,
  "speak": "先关火并盖上锅盖，千万不要用水浇。火势扩大或有人受伤时，立即撤离并拨打 119。",
  "severity": "critical",
  "call_119": true,
  "actions": [
    "立即关闭燃气或电源",
    "用锅盖或灭火毯覆盖，隔绝空气",
    "不要用水浇油火",
    "火势失控时撤离并拨打 119"
  ],
  "warnings": ["不要移动燃烧的锅具", "不要打开抽油烟机"],
  "data": {},
  "sources": [
    { "title": "油锅起火处置要点", "publisher": "消防救援局", "year": 2024 }
  ]
}
```

约束：

- `speak`：1–3 句、≤180 个中文字符，可直接 TTS；先结论、再关键动作。
- `actions`：最多 5 条；`warnings`：最多 3 条。
- `call_119`：活跃火灾、人员被困、燃气泄漏、重伤时必须为 `true`。
- 整体序列化后 ≤2KB，降低语音链路等待。
- 失败时也必须返回结构：
  `{"ok": false, "speak": "我暂时查不到这项信息，请立即拨打 119 或联系当地消防部门。", "call_119": true}`

## 5. 架构与数据时序

### 5.1 组件架构

```mermaid
flowchart LR
    U["用户"] -->|语音| B["浏览器<br/>AudioWorklet 采集 / PCM 播放"]
    B -->|"WebSocket /ws"| P["FastAPI 代理<br/>app.py"]
    P -->|"session.update<br/>注入 tools"| D["百炼 Realtime<br/>qwen-audio-3.1-realtime-flash"]
    D -->|"function_call_arguments.done"| P
    P --> TB["ToolBridge<br/>收集 / 去重 / 并发 / 超时 / 打断"]
    TB --> TR["ToolRunner<br/>白名单 / 参数校验 / 兜底"]
    TR --> W["天气工具<br/>Open-Meteo"]
    TR -.-> KB["受控知识库<br/>Phase 2"]
    P -->|"function_call_output<br/>+ response.create"| D
    D -->|"audio.delta / transcript.delta"| P
    P -->|"事件转发"| B
    B -->|"24kHz PCM"| S["扬声器"]
```

**组件职责**

| 组件 | 位置 | 职责 | 明确不负责 |
| --- | --- | --- | --- |
| 浏览器 | `public/` | 16kHz PCM 采集、24kHz 播放、字幕、状态展示 | 不执行工具、不接触 API Key |
| FastAPI 代理 | `app.py` | WebSocket 转发、鉴权、工具注入、状态事件 | 不解析业务知识 |
| ToolBridge | `server/tool_bridge.py` | 收集调用、`call_id` 去重、并发执行、超时、打断取消 | 不决定业务内容 |
| ToolRunner | `server/tool_runner.py` | 工具白名单、参数校验、统一结果与兜底 | 不访问浏览器 |
| 天气工具 | `server/weather.py` | 城市解析、实况查询、火险估算 | 不做未来预报 |
| 百炼 Realtime | 云端 | VAD、ASR、模型推理、TTS | 不执行本地工具 |

**信任边界与一致性**

- API Key 只在代理进程内，浏览器永远拿不到。
- `session.update` 中的 `tools` 由代理覆盖写入，前端无法移除或替换安全工具。
- 工具结果在服务端序列化为字符串后回填，浏览器只看到 `proxy.tool.*` 状态事件。
- 每个 WebSocket 连接独立一个 `ToolBridge`，不跨会话共享状态。
- 工具执行失败、超时、参数非法都返回 `ok:false` 的可朗读兜底，并继续回填，避免模型一直等待。

### 5.2 正常调用时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant B as 浏览器
    participant P as FastAPI 代理
    participant T as ToolBridge / ToolRunner
    participant W as Open-Meteo
    participant D as 百炼 Realtime

    U->>B: 说话："北京现在天气怎么样？"
    B->>P: input_audio_buffer.append（16kHz PCM）
    P->>D: 转发音频
    D-->>P: speech_started / speech_stopped
    P-->>B: 转发状态（聆听 / 思考）
    D-->>P: response.function_call_arguments.done
    P-->>B: 转发事件（前端显示"查询中"）
    P->>T: 收集 call_id / name / arguments
    Note over P,T: 250ms 聚合窗口；同轮多工具按 call_id 去重
    T->>W: Geocoding + Current Weather
    W-->>T: 实况 JSON
    T-->>P: { ok, speak, ... }
    P->>D: conversation.item.create（function_call_output）
    P->>D: response.create（本轮只发一次）
    D-->>P: response.audio.delta / transcript.delta
    P-->>B: 音频 + 字幕
    B-->>U: 播放回答
    D-->>P: response.done
    P-->>B: 转发结束事件
```

### 5.3 打断与失败时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant B as 浏览器
    participant P as FastAPI 代理
    participant T as ToolBridge
    participant D as 百炼 Realtime

    U->>B: 在查询或播报中插话
    B->>P: 持续发送音频
    P->>D: input_audio_buffer.append
    D-->>P: input_audio_buffer.speech_started
    P->>T: cancel()
    Note over T: generation+1，取消定时器与执行任务，清空待回填 call
    P-->>B: 转发 speech_started
    Note over P,D: 迟到的工具结果直接丢弃；不回填 output，不发送 response.create
```

失败路径：

- 城市无法解析：返回 `ok:false / city_not_found`，模型请用户补充省份。
- 请求超时或网络错误：返回 `ok:false / weather_unavailable`，模型告知稍后再试。
- 参数 JSON 非法：返回 `ok:false / invalid_arguments`，不执行工具。
- 工具名不在白名单：返回 `ok:false / unknown_tool`，不中断会话。

### 5.4 关键事件方向

| 方向 | 事件 | 说明 |
| --- | --- | --- |
| 浏览器 → 代理 | `session.update` | 代理注入 `tools` 后转发 |
| 浏览器 → 代理 | `input_audio_buffer.append` | 16kHz PCM，base64 |
| 代理 → 百炼 | `session.update` / 音频事件 | 原样转发，工具被覆盖注入 |
| 百炼 → 代理 | `response.function_call_arguments.done` | 触发 ToolBridge 收集 |
| 代理 → 百炼 | `conversation.item.create` | 回填 `function_call_output` |
| 代理 → 百炼 | `response.create` | 所有结果回填完后发一次 |
| 百炼 → 代理 → 浏览器 | `response.audio.delta` / `response.audio_transcript.delta` | 音频与字幕 |
| 代理 → 浏览器 | `proxy.tool.started` / `proxy.tool.finished` | 自定义状态，不发给百炼 |

## 6. Realtime 协议对接

### 6.1 注册工具

服务端收到浏览器的 `session.update` 后，**强制追加/覆盖** `session.tools`，再转发给百炼：

```json
{
  "type": "session.update",
  "session": {
    "modalities": ["text", "audio"],
    "voice": "longanfengyue_v3.1",
    "instructions": "...",
    "input_audio_format": "pcm",
    "output_audio_format": "pcm",
    "turn_detection": { "type": "smart_turn_v2" },
    "tools": [ ...tools/fire_tools.json 中的数组... ]
  }
}
```

由服务端注入工具可以保证：浏览器无法移除安全工具，也无法替换工具名。

### 6.2 调用与回传顺序

```
用户语音
  → 服务端 VAD / 转写
  → response.function_call_arguments.delta / done   (name, call_id, arguments)
  → 服务端执行工具（≤6s）
  → conversation.item.create (function_call_output)
  → response.create
  → response.audio_transcript.delta / response.audio.delta
  → response.done
```

工具结果回传示例（注意 `output` 是**字符串**，不是对象）：

```json
{
  "type": "conversation.item.create",
  "item": {
    "type": "function_call_output",
    "call_id": "call_abc123",
    "output": "{\"ok\":true,\"speak\":\"先关火并盖上锅盖，千万不要用水浇。\",\"call_119\":true}"
  }
}
```

随后单独发送：

```json
{ "type": "response.create" }
```

### 6.3 并发与超时

- 同一轮可能有多个工具调用：按 `call_id` 去重，收集后**并行执行**；所有结果回传完，只发一次 `response.create`。
- 收集窗口：收到 `response.function_call_arguments.done` 后等待 200ms 或 `response.done`，以先到者为准，避免漏掉同轮第二个调用。
- 单工具超时 6s；超时/异常时回传 `ok:false` 的安全兜底。
- 每个 `call_id` 必须有且只有一条 output；重复回传会让模型重复回答。
- 用户打断（`input_audio_buffer.speech_started`）：发送 `response.cancel`，取消未完成的工具任务，丢弃迟到结果。

### 6.4 前端状态

代理可向浏览器追加自定义事件（不影响百炼协议）：

```json
{ "type": "proxy.tool.started", "name": "get_emergency_guidance", "call_id": "call_abc123" }
{ "type": "proxy.tool.finished", "call_id": "call_abc123", "ok": true, "elapsed_ms": 120 }
```

前端收到后把状态显示为“查询中…”，不要朗读工具名或参数。

## 7. 服务端执行层

建议新增：

```
app.py                 # 现有 WebSocket 代理
tools/fire_tools.json  # 工具定义（本文件）
server/tool_runner.py  # 校验、分发、超时、兜底
server/knowledge/      # 受控知识库（YAML/JSON）
```

`tool_runner` 职责：

- 工具名白名单校验；未知工具直接返回 `unknown_tool`。
- 用 Pydantic 校验参数、补默认值、截断超长字符串。
- 调用纯函数式 handler，读本地知识库，不访问外网。
- 统一返回契约，记录 `name/call_id/elapsed_ms/ok`，不记录用户原话和地址。
- 捕获所有异常，永不把 Python traceback 发给模型。

### 7.1 实时天气工具实现

- 数据源：**Open-Meteo**，无需 API Key；先调用 Geocoding API 解析城市，再请求 `/v1/forecast` 的 `current` 字段。
- 只查当前实况，不做预报；`description` 中明确“未来天气预报不要调用”。
- 参数：`city` 必填，`region` 用于区分同名城市；服务端校验空值、长度和类型。
- 超时：HTTP 6 秒，工具执行层再包 6 秒超时；失败返回可朗读的兜底，不抛异常。
- 返回字段：`speak`、`temperature_c`、`feels_like_c`、`humidity_percent`、`weather`、`wind_direction`、`wind_scale`、`precipitation_mm`、`fire_risk`、`observed_at`、`source`。
- 火险等级是**参考值**：降水 > 0.1mm 为低；湿度 ≤30% 且风速 ≥20km/h 为高；湿度 ≤50% 且风速 ≥10km/h 为中；其余为低。
- 城市无法解析时返回 `city_not_found`，由模型请用户补充省份，不猜测坐标。
- 运行时只注入**已实现**的工具；`tools/fire_tools.json` 中尚未实现的知识型工具不会进入会话，避免模型调用空壳。

## 8. 安全规则（硬约束）

1. 活跃火灾、人员被困、燃气泄漏、重伤：**第一句必须提醒拨打 119**，再讲处置。
2. 油锅起火：禁止用水；先关火/关气，再用锅盖或灭火毯覆盖。
3. 燃气泄漏：不开关电器、不打电话、不开火；开窗通风、关闭阀门、撤离后再报警。
4. 电气火灾：只在确保安全时断电；使用二氧化碳或干粉，不用水。
5. 高层/建筑火灾：不乘电梯、不盲目跳楼；优先走安全楼梯，浓烟时低姿或退回房间封堵门缝。
6. 烧伤：流动凉水冲洗 15–20 分钟，不涂牙膏/酱油/冰；严重烧伤拨打 120。
7. 不编造法规、标准号、器材参数；没有知识库来源时明确说“不确定”。
8. 不声称已报警、已派车、已联系消防部门。

## 9. 语音体验

- 模型优先朗读 `speak`，再视情况补充一条最关键的动作；不要逐条念 `actions` 数组。
- 复杂清单（隐患排查/演练）只口头总结前 3 条，完整内容由前端展示。
- `sources` 默认不朗读，用户追问“依据是什么”时再说明。
- 工具执行超过 300ms 时前端显示“查询中…”，避免用户以为掉线。

## 10. 测试用例

| # | 用户说法 | 期望工具 | 关键断言 |
| --- | --- | --- | --- |
| 1 | 油锅起火了怎么办 | emergency / kitchen_oil_fire | 不提水；先关火盖锅盖；`call_119` 视火势 |
| 2 | 办公室插座冒烟了 | emergency / electrical_fire | 先断电；干粉/二氧化碳；蔓延即撤离 |
| 3 | 家里闻到很重的燃气味 | emergency / gas_leak | 不开关电器；开窗关阀；撤离后报警 |
| 4 | 高层着火能坐电梯吗 | emergency / building_fire + high_rise | 明确不能乘电梯 |
| 5 | 干粉灭火器怎么用 | equipment / fire_extinguisher | 提拔握压/扫；站在上风口 |
| 6 | 厨房平时有哪些隐患 | checklist / kitchen | 燃气软管、油烟、插座、易燃物 |
| 7 | 帮我做个 50 人的办公室演练 | drill / office, 50 | 分阶段、角色、集合点 |
| 8 | 油锅起火该用什么灭火器 | emergency + equipment | 同轮双工具；只发一次 response.create |
| 9 | 参数缺失/枚举错误 | 任意 | 返回安全兜底，不中断会话 |
| 10 | 工具执行中用户打断 | 任意 | 取消任务、不重复回传、不播旧结果 |

## 11. 分期

- **MVP（本分支）**：4 个知识型工具 + 1 个实时天气工具（已实现）+ 服务端执行 + 单轮单/多工具 + 安全兜底。
- **Phase 2**：接入受控知识库检索（带来源/年份/地区），增加 `search_fire_knowledge`；前端展示工具调用卡片。
- **Phase 3**：接入真实设备/工单系统前，先做权限、审计和人工确认；救援调度类能力必须由持牌系统提供，助手不做承诺。
