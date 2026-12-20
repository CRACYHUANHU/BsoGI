# AI 视觉兜底（多供应商）

流程/步骤识别失败时，可把当前整屏截图 + 步骤上下文发给视觉大模型，要求它只返回一个 JSON 动作；只有 `action=click` 会被执行并抓新帧确认，其余照旧 defer。默认行为不变：未启用/未配置/超时/输出非法都返回 None，不抛异常、不阻断流程。

> 仓库里 `configs/app.yaml` 默认 `ai.enabled: false`（不发起任何网络调用）；确认本地/云端服务可用后把总开关改成 `true`，并把要用的 provider `enabled: true`。

相关文件：
- `bso_gi/vision/ai_assist.py`：配置读取、providers 后端、提示词、JSON 校验、多供应商轮询。
- `bso_gi/flow/engine.py`：步骤 recognize/action/expect 重试用尽后的 AI 兜底钩子（等待/确认/失败帧）。
- `configs/app.yaml` 的 `ai:` 段：供应商列表（**不放真实 key**）。
- `configs/ai_keys.example.yaml`：密钥文件示例；复制为 `configs/ai_keys.yaml`（已加入 `.gitignore`）。

## 1. 配置

```yaml
ai:
  enabled: true            # 总开关
  timeout: 12              # 缺省单 provider 超时
  providers:               # 按顺序尝试；enabled 且 key 有值（本地地址可免 key）
    - name: ollama_local
      type: ollama                 # openai_compatible | ollama | anthropic | gemini
      base_url: http://127.0.0.1:11434
      api_key_env: ""              # 本地 Ollama 可不填 key
      model: qwen3-vl:8b
      timeout: 30
      enabled: true
    - name: qwen_openai
      type: openai_compatible      # 通义/智谱/豆包/Kimi/OpenAI/LM Studio/vLLM 等多数兼容端点
      base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
      api_key_env: DASHSCOPE_API_KEY   # 或者用 ai_keys.yaml 里的 qwen_openai
      model: qwen2.5-vl-72b-instruct
      timeout: 12
      enabled: true
    - name: anthropic
      type: anthropic
      base_url: https://api.anthropic.com
      api_key_env: ANTHROPIC_API_KEY
      model: claude-3-5-sonnet-latest
      timeout: 12
      enabled: false
    - name: gemini
      type: gemini
      base_url: https://generativelanguage.googleapis.com
      api_key_env: GEMINI_API_KEY
      model: gemini-2.0-flash
      timeout: 12
      enabled: false
```

兼容旧的单 provider 写法（仍可用，本地/无 key 不强制）：

```yaml
ai:
  enabled: true
  endpoint: http://127.0.0.1:11434
  model: qwen3-vl:8b
  timeout: 30
```

### API key 来源（优先级）
1. `configs/ai_keys.yaml`（已 gitignore）里按 provider `name` 查 key（也支持 `name_api_key`）；格式支持 `providers: {name: key}` 或顶层扁平 `name: key`；
2. `api_key_env: 环境变量名` 指向的系统环境变量；
3. provider 里的 `api_key` 字段（仅建议测试/临时内存对象使用，**不要写进 `configs/app.yaml`**，该文件被 git 跟踪）。

示例密钥文件：

```yaml
providers:
  qwen_openai: "sk-..."
  anthropic: "sk-ant-..."
  gemini: "AIza..."
```

`ai_keys.example.yaml` 已提供空白模板；复制为 `configs/ai_keys.yaml` 后填写。`configs/ai_keys.yaml` 已加入 `.gitignore`，不会入库。本地地址（localhost/127.0.0.1）允许不填 key（Ollama/LM Studio 等）。

## 2. 鉴权与请求格式

| type | 端点 | 鉴权 | 图片消息 |
|---|---|---|---|
| `openai_compatible` / `ollama` | `{base_url}/v1/chat/completions`（若 base 已带 `/v1` 不重复） | `Authorization: Bearer <key>`（无 key 不发） | `messages[].content[].image_url.url = data:image/png;base64,...` |
| `anthropic` | `{base_url}/v1/messages` | `x-api-key: <key>` + `anthropic-version: 2023-06-01` | `content` 里 `{type:"image", source:{type:"base64", media_type:"image/png", data:...}}` |
| `gemini` | `{base_url}/v1beta/models/{model}:generateContent` | `x-goog-api-key: <key>` | `contents[].parts[] = [{text:...},{inline_data:{mime_type:"image/png", data:...}}]` |

覆盖服务：OpenAI、通义千问（DashScope 兼容模式）、智谱 GLM-4V、豆包（火山方舟）、Kimi（Moonshot）、Ollama、LM Studio、vLLM 等。模型名按各服务实际支持视觉的模型填写。

## 3. 调用与兜底策略

1. 流程步骤 recognize 超时、action 失败、expect 重试用尽时，若 `ai.enabled` 且有可用 provider：抓当前帧 → 请求 AI。
2. 按 `providers` 顺序逐个尝试（跳过 `enabled: false`、缺 key 的远程、base_url/model 不全的项）；每个 provider 使用自己的 `timeout`（秒）。
3. 拿到**合法 JSON**（action 为 click/key/wait/none 且在允许列表、click 坐标在 1920×1080 范围）就返回；全失败/超时/非法 JSON 返回 None，继续下一个 provider；全部失败流程照旧 defer。
4. 只有 `action=click` 会执行点击；点击后抓新帧用步骤 expect（或画面像素差/目标重现）确认：
   - 成功日志：`[AI兜底] 步骤 X 由 AI 定位点击 (x,y) 成功（...）`；
   - 失败日志：`[AI兜底] 步骤 X ... → 照旧 defer`，失败帧带 `-ai` 标记保存到 `logs/frames/`；
   - 每次调用日志包含 `provider=... type=... model=... 成功/失败(耗时s)`。
5. `key/wait/none` 只记录日志，不执行（最小闭环；后续可按需扩展）。

## 4. 提示词约束

- 只输出一个 JSON 对象，不允许 Markdown/解释；
- 屏幕坐标固定 **1920×1080 客户区**，左上角 (0,0)，click 的 x/y 为目标中心；
- 动作只能是 `click` / `key` / `wait` / `none`；不确定、目标不存在、画面正常必须 `action: "none"`，不猜坐标；
- 只根据截图可见内容，不编造按钮。

## 5. 测试

```powershell
python tests/test_ai_assist.py
```

覆盖：JSON 解析容错（fence/前后废话/字符串数字/坏 JSON/越界/非法 action/缺 key/none）、默认关闭与旧写法兼容、OpenAI/Anthropic/Gemini 请求 URL/鉴权头/图片字段、多 provider 顺序与失败切换（超时→非法 JSON→成功）、env/ai_keys.yaml key 来源、本地免 key、远程缺 key 跳过、全失败返回 None、日志含 provider/model/耗时、flow 引擎兜底闭环（click 确认成功 / none / 不可用 defer）。
