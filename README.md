# 天小天 · 消防语音助手

基于阿里云百炼 **qwen-audio-3.1-realtime-flash** 的全双工消防语音助手。角色名「天小天」，提供消防安全知识、隐患排查、器材使用、逃生自救和消防演练建议。端到端音频进、音频出，支持随时打断、智能轮次检测和实时字幕。

## 架构

```
浏览器（麦克风 16kHz PCM / 播放 24kHz PCM）
        │  WebSocket /ws
        ▼
FastAPI 代理（注入 API Key）
        │  wss://.../api-ws/v1/realtime?model=qwen-audio-3.1-realtime-flash
        ▼
阿里云百炼 Realtime API
```

API Key 只保存在服务端，不会下发给浏览器。

## 环境要求

- [uv](https://docs.astral.sh/uv/)（依赖和 Python 版本都由它锁定）
- Python **3.15**（已在 `.python-version` 中固定，`uv sync` 会自动下载）
- Chrome / Edge 等支持 Web Audio、AudioWorklet 的现代浏览器
- 麦克风权限（页面需通过 `localhost` 或 HTTPS 访问）

## 快速开始

```bash
# 1. 配置 API Key
cp .env.example .env
#    编辑 .env，填入 DASHSCOPE_API_KEY

# 2. 安装并锁定依赖（自动创建 .venv）
uv sync

# 3. 启动
uv run uvicorn app:app --host 127.0.0.1 --port 8000
#    或
uv run python app.py
```

打开 <http://localhost:8000>，点击麦克风按钮即可开始对话。

> 依赖版本统一记录在 `uv.lock` 中，任何人执行 `uv sync` 都会得到完全一致的依赖树。升级依赖用 `uv lock --upgrade`。

## 配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DASHSCOPE_API_KEY` | 无（必填） | 百炼 API Key |
| `QWEN_MODEL` | `qwen-audio-3.1-realtime-flash` | 模型名 |
| `QWEN_VOICE` | `longanfengyue_v3.1` | 默认音色（女声，天气预报播报风格） |
| `DASHSCOPE_WS_URL` | `wss://dashscope.aliyuncs.com/api-ws/v1/realtime` | WebSocket 地址 |
| `PORT` | `8000` | 服务端口 |

推荐把 `DASHSCOPE_WS_URL` 换成业务空间专属域名，延迟更低：

```
wss://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime
```

注意 URL 中只能出现一次 `?model=`，模型名由服务端追加。

## 功能

- **全双工对话**：说话过程中即可被打断，打断时立即停止播放
- **实时字幕**：用户语音转写 + 助手回复字幕
- **轮次检测**：`smart_turn_v2`（默认，抗噪）/ `smart_turn` / `server_vad`
- **实时天气工具**：Function Call 查询城市当前实况与户外火险参考（Open-Meteo，无需额外 Key）
- **会话设置**：音色、语速（0.5×–2.0×）、系统指令，保存在浏览器本地
- **麦克风电平**：实时音量指示，方便确认设备是否工作
- **音频参数**：输入 PCM 16kHz / 16bit / 单声道，输出 PCM 24kHz / 16bit / 单声道

## 目录结构

```
.
├── app.py                 # FastAPI 服务 + WebSocket 代理
├── public/
│   ├── index.html         # 页面
│   ├── app.js             # 麦克风采集、播放、事件处理
│   ├── pcm-worklet.js     # AudioWorklet 采集
│   └── style.css
├── pyproject.toml         # 依赖声明
├── uv.lock                # 依赖锁定（勿手改）
└── .python-version        # Python 3.15
```

## 常见问题

**连接后提示 `1007 Model not found`**
检查 `DASHSCOPE_WS_URL` 末尾是否已带 `?model=`。这里只填到 `/api-ws/v1/realtime`，模型名由服务端拼接。

**401 / invalid api key**
确认 Key 与地域匹配（北京地域的 Key 调北京地址），并确认环境变量已写入 `.env` 后重启服务。

**提示音色不存在**
不同模型支持的音色不同。3.1 系列默认 `longanfengyue_v3.1`（女声，天气预报播报风格），备选：`wenhuaiqing_v3.1`、`xuyanchu_v3.1`、`longjing_v3.1`。可在设置面板更换或修改 `QWEN_VOICE`。

**没有声音**
确认系统输出设备正常、浏览器未静音；首次点击按钮后可查看页面是否处于「聆听中」。播放使用独立的 24kHz AudioContext，需要用户手势后才能启动。

**听不到用户字幕**
输入转写事件为 `conversation.item.input_audio_transcription.*`，若模型未返回该事件，界面仍会正常播放语音回复。
