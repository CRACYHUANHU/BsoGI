"""视觉大模型兜底（多供应商：OpenAI 兼容 / Anthropic / Gemini / Ollama）。

配置（configs/app.yaml 的 ai 段，不在这里写真实 key）::

    ai:
      enabled: true            # 总开关
      timeout: 12
      providers:
        - name: qwen_openai
          type: openai_compatible   # openai_compatible | ollama | anthropic | gemini
          base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1"
          api_key_env: DASHSCOPE_API_KEY     # 或 api_key_file 对应 name
          model: qwen2.5-vl-72b-instruct
          timeout: 12
          enabled: true

也兼容旧的单 provider 写法 ``{enabled, endpoint, model, timeout}``。
API key 来源：provider.api_key（测试/内存）→ api_key_env 环境变量 → ``configs/ai_keys.yaml``
（已 gitignore；示例 ``configs/ai_keys.example.yaml``）。
调用策略：按 providers 顺序试，跳过未启用/缺 key（本地地址可免 key）的项；拿到合法 JSON 就返回，
全失败/超时/解析失败返回 None 不抛；每个 provider 独立 timeout；日志带 provider/model/耗时。
"""
from __future__ import annotations

import base64
import inspect
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

try:
    from ..paths import CONFIG_DIR, BUNDLE_CONFIG_DIR
except Exception:  # pragma: no cover
    CONFIG_DIR = os.path.join(os.getcwd(), "configs")
    BUNDLE_CONFIG_DIR = CONFIG_DIR

log = logging.getLogger(__name__)

SCREEN_W = 1920
SCREEN_H = 1080
VALID_ACTIONS = ("click", "key", "wait", "none")
PROVIDER_TYPES = ("openai_compatible", "ollama", "anthropic", "gemini")

SYSTEM_PROMPT = """你是游戏自动化助手的视觉兜底模块。你只能看到用户提供的当前游戏截图和步骤上下文，需要判断当前画面应该执行什么动作。
硬性要求：
1. 只输出一个 JSON 对象，不要输出 Markdown、代码块、解释或任何多余文字。
2. 屏幕坐标固定按 1920x1080 客户区计算，左上角为 (0,0)，x 向右 0..1919，y 向下 0..1079；click 时 x/y 是目标中心点。
3. 动作只能是 click / key / wait / none：
   - click: 画面里有明确可点击目标，输出 {"action":"click","x":整数,"y":整数,"confidence":0~1,"reason":"简短中文原因"}
   - key: 需要按键，输出 {"action":"key","key":"escape","confidence":0~1,"reason":"..."}
   - wait: 画面在加载/动画中，稍后应再看，输出 {"action":"wait","confidence":0~1,"reason":"..."}
   - none: 不确定、目标不存在、画面正常无需动作，输出 {"action":"none","confidence":0~1,"reason":"..."}
4. 不能确定位置或目标时，必须输出 action=none，不要猜坐标。
5. 不要编造画面里没有的按钮；只根据截图可见内容判断。"""


@dataclass
class AiProvider:
    name: str
    type: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    model: str = ""
    timeout: float = 12.0
    enabled: bool = True
    require_key: bool = True

    @classmethod
    def from_mapping(cls, name: str, data: Mapping[str, Any], default_timeout: float = 12.0,
                     *, require_key: bool = True) -> "AiProvider":
        data = dict(data or {})
        ptype = str(data.get("type") or "openai_compatible").strip().lower()
        if ptype == "openai":
            ptype = "openai_compatible"
        base = str(data.get("base_url") or data.get("endpoint") or "").strip()
        try:
            timeout = float(data.get("timeout", default_timeout))
        except (TypeError, ValueError):
            timeout = float(default_timeout or 12.0)
        if timeout <= 0:
            timeout = 12.0
        return cls(
            name=str(name or data.get("name") or "provider").strip(),
            type=ptype,
            base_url=base,
            api_key=str(data.get("api_key") or "").strip(),
            api_key_env=str(data.get("api_key_env") or "").strip(),
            model=str(data.get("model") or "").strip(),
            timeout=timeout,
            enabled=bool(data.get("enabled", True)),
            require_key=require_key,
        )

    def is_local(self) -> bool:
        try:
            host = (urllib.parse.urlparse(self.base_url).hostname or "").lower()
        except Exception:  # noqa: BLE001
            return False
        return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal")


@dataclass
class AiConfig:
    enabled: bool = False
    endpoint: str = ""          # 旧单 provider 写法兼容
    model: str = ""
    timeout: float = 12.0
    providers: list[AiProvider] = field(default_factory=list)
    keys_path: str = ""

    @classmethod
    def from_mapping(cls, data: Optional[Mapping[str, Any]]) -> "AiConfig":
        if not isinstance(data, Mapping):
            return cls()
        enabled = bool(data.get("enabled", False))
        try:
            timeout = float(data.get("timeout", 12.0))
        except (TypeError, ValueError):
            timeout = 12.0
        if timeout <= 0:
            timeout = 12.0
        raw_providers = data.get("providers")
        providers: list[AiProvider] = []
        if isinstance(raw_providers, list):
            for i, item in enumerate(raw_providers):
                if not isinstance(item, Mapping):
                    continue
                nm = str(item.get("name") or f"provider{i + 1}")
                providers.append(AiProvider.from_mapping(nm, item, timeout))
        elif isinstance(raw_providers, Mapping):
            for nm, item in raw_providers.items():
                if isinstance(item, Mapping):
                    providers.append(AiProvider.from_mapping(str(nm), item, timeout))
        endpoint = str(data.get("endpoint") or "").strip()
        model = str(data.get("model") or "").strip()
        if not providers and (endpoint or model):
            # 旧单 endpoint/model 写法：require_key=False 保持向后兼容
            legacy = AiProvider(
                name=str(data.get("name") or "default"),
                type=str(data.get("type") or "openai_compatible").strip().lower(),
                base_url=endpoint,
                api_key=str(data.get("api_key") or "").strip(),
                api_key_env=str(data.get("api_key_env") or "").strip(),
                model=model,
                timeout=timeout,
                enabled=True,
                require_key=False,
            )
            providers = [legacy]
        keys_path = str(data.get("keys_file") or data.get("keys_path") or "").strip()
        return cls(enabled=enabled, endpoint=endpoint, model=model, timeout=timeout,
                   providers=providers, keys_path=keys_path)

    def resolved_providers(self) -> list[AiProvider]:
        if self.providers:
            return list(self.providers)
        if self.endpoint or self.model:
            return [AiProvider(name="default", type="openai_compatible",
                               base_url=self.endpoint, model=self.model,
                               timeout=self.timeout, enabled=self.enabled,
                               require_key=False)]
        return []

    def load_keys(self) -> dict[str, str]:
        """读 configs/ai_keys.yaml（支持 providers: {name: key}、扁平 name: key）。"""
        paths = []
        if self.keys_path:
            paths.append(self.keys_path)
        else:
            paths.extend([
                os.path.join(CONFIG_DIR, "ai_keys.yaml"),
                os.path.join(BUNDLE_CONFIG_DIR, "ai_keys.yaml"),
            ])
        for path in paths:
            if not path or not os.path.isfile(path):
                continue
            try:
                import yaml  # type: ignore
                with open(path, encoding="utf-8") as f:
                    raw = yaml.safe_load(f.read())
                return _parse_keys_data(raw)
            except Exception:  # noqa: BLE001
                return {}
        return {}

    def resolve_key(self, provider: AiProvider, keys: Optional[Mapping[str, str]] = None) -> str:
        if provider.api_key:
            return provider.api_key.strip()
        if provider.api_key_env:
            val = os.environ.get(provider.api_key_env, "")
            if val and val.strip():
                return val.strip()
        keys = keys if keys is not None else self.load_keys()
        for k in (provider.name, f"{provider.name}_api_key"):
            v = keys.get(k)
            if v:
                return str(v).strip()
        return ""

    @staticmethod
    def provider_usable(provider: AiProvider, key: str) -> bool:
        if not provider.enabled:
            return False
        if not provider.base_url.strip() or not provider.model.strip():
            return False
        if provider.type not in PROVIDER_TYPES:
            return False
        if key:
            return True
        if not provider.require_key:
            return True
        # 本地服务（Ollama/LM Studio/vLLM）可不填 key；远程云服务必须 key
        return provider.is_local()

    def entries(self) -> list[tuple[AiProvider, str]]:
        keys = self.load_keys()
        out: list[tuple[AiProvider, str]] = []
        for p in self.resolved_providers():
            key = self.resolve_key(p, keys)
            if self.provider_usable(p, key):
                out.append((p, key))
        return out

    def available(self) -> bool:
        return bool(self.enabled and self.entries())


def _parse_keys_data(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return out
    container = raw.get("providers")
    if container is None:
        container = raw.get("keys") or raw.get("api_keys")
    if isinstance(container, Mapping):
        for k, v in container.items():
            if isinstance(v, Mapping):
                v = v.get("api_key") or v.get("key") or ""
            if v:
                out[str(k)] = str(v).strip()
    elif isinstance(container, list):
        for item in container:
            if isinstance(item, Mapping) and item.get("name"):
                v = item.get("api_key") or item.get("key") or ""
                if v:
                    out[str(item["name"])] = str(v).strip()
    else:
        for k, v in raw.items():
            if k in ("providers", "keys", "api_keys"):
                continue
            if isinstance(v, str) and v.strip():
                out[str(k)] = v.strip()
    return out


def _read_yaml_ai_section(path: str) -> Optional[Mapping[str, Any]]:
    try:
        import yaml  # type: ignore
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f.read()) or {}
        if isinstance(data, Mapping) and isinstance(data.get("ai"), Mapping):
            return data["ai"]
    except Exception:  # noqa: BLE001
        return None
    return None


def load_ai_config(config: Any = None) -> AiConfig:
    """读取 AI 配置：优先传入的 ctx.config（AppConfig 的 _extras['ai'] 或 dict），否则读 app.yaml。"""
    try:
        if isinstance(config, Mapping):
            ai = config.get("ai")
            if isinstance(ai, Mapping):
                return AiConfig.from_mapping(ai)
        elif config is not None:
            extras = getattr(config, "_extras", None)
            if isinstance(extras, Mapping) and isinstance(extras.get("ai"), Mapping):
                return AiConfig.from_mapping(extras.get("ai"))
    except Exception:  # noqa: BLE001
        pass
    for path in (os.path.join(CONFIG_DIR, "app.yaml"),
                 os.path.join(BUNDLE_CONFIG_DIR, "app.yaml")):
        if os.path.isfile(path):
            sec = _read_yaml_ai_section(path)
            if sec is not None:
                return AiConfig.from_mapping(sec)
    return AiConfig()


def encode_frame_base64(frame_or_image: Any) -> Optional[str]:
    """Frame / BGR ndarray → PNG base64 字符串；失败返回 None。"""
    img = getattr(frame_or_image, "image", frame_or_image)
    if img is None:
        return None
    try:
        import cv2  # type: ignore
        import numpy as np
        arr = np.asarray(img)
        if arr is None or arr.size == 0:
            return None
        ok, buf = cv2.imencode(".png", arr)
        if not ok:
            return None
        return base64.b64encode(buf.tobytes()).decode("ascii")
    except Exception:  # noqa: BLE001
        return None


def build_user_text(*, step: str = "", goal: str = "",
                    allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> str:
    allowed = [str(a) for a in allowed_actions if str(a) in VALID_ACTIONS] or list(VALID_ACTIONS)
    return (
        f"当前步骤：{step or '未知'}\n"
        f"目标描述：{goal or '根据画面判断下一步操作'}\n"
        f"允许的动作类型：{', '.join(allowed)}\n"
        f"屏幕按 {SCREEN_W}x{SCREEN_H} 客户区坐标；只输出一个 JSON 对象。"
    )


def build_messages(image_b64: str, *, step: str = "", goal: str = "",
                   allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> list[dict[str, Any]]:
    """构造 OpenAI 兼容 vision chat messages（system + user 文本 + image_url）。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "text", "text": build_user_text(step=step, goal=goal,
                                                     allowed_actions=allowed_actions)},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
        ]},
    ]


def _extract_json_object(text: Any) -> Optional[dict[str, Any]]:
    """从模型文本里提取第一个可解析的 JSON 对象（容忍 ```json 代码块/前后废话）。"""
    if isinstance(text, Mapping):
        return dict(text)
    if text is None:
        return None
    if not isinstance(text, str):
        try:
            text = str(text)
        except Exception:  # noqa: BLE001
            return None
    s = text.strip()
    if not s:
        return None
    s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    decoder = json.JSONDecoder()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:  # noqa: BLE001
        pass
    for m in re.finditer(r"\{", s):
        try:
            obj, _end = decoder.raw_decode(s, m.start())
            if isinstance(obj, dict):
                return obj
        except Exception:  # noqa: BLE001
            continue
    return None


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except Exception:  # noqa: BLE001
            return None
    return None


def parse_ai_response(text: Any, *, allowed_actions: tuple[str, ...] = VALID_ACTIONS
                      ) -> Optional[dict[str, Any]]:
    """解析并校验模型返回的 JSON；不合法返回 None。"""
    obj = _extract_json_object(text)
    if obj is None:
        return None
    action = str(obj.get("action") or "").strip().lower()
    allowed = {str(a).lower() for a in allowed_actions}
    if action not in VALID_ACTIONS or action not in allowed:
        return None
    try:
        confidence = float(obj.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    reason = str(obj.get("reason") or "").strip()[:300]
    out: dict[str, Any] = {"action": action, "confidence": round(confidence, 3), "reason": reason}
    if action == "click":
        x = _as_number(obj.get("x"))
        y = _as_number(obj.get("y"))
        if x is None or y is None:
            return None
        xi, yi = int(round(x)), int(round(y))
        if xi < 0 or yi < 0 or xi >= SCREEN_W or yi >= SCREEN_H:
            return None
        out["x"] = xi
        out["y"] = yi
    elif action == "key":
        key = obj.get("key")
        if key is None or str(key).strip() == "":
            return None
        out["key"] = key if isinstance(key, (int, str)) else str(key)
    return out


# ── HTTP 发送 ───────────────────────────────────────────────────────────────
def _http_post_json(url: str, payload: Mapping[str, Any], timeout: float,
                    headers: Mapping[str, str]) -> str:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers=dict(headers))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    return data.decode("utf-8", errors="replace")


def _call_post(fn: Callable[..., Any], url: str, payload: Mapping[str, Any],
               timeout: float, headers: Mapping[str, str]) -> Any:
    """兼容测试注入的 3 参 post_fn(url,payload,timeout) 与 4 参（带 headers）。"""
    try:
        sig = inspect.signature(fn)
        params = [p for p in sig.parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        has_varargs = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values())
        if len(params) >= 4 or has_varargs:
            return fn(url, payload, timeout, headers)
    except (TypeError, ValueError):
        pass
    return fn(url, payload, timeout)


def _openai_content_text(content: Any) -> Optional[str]:
    if content is None:
        return None
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, Mapping):
                parts.append(str(p.get("text") or p.get("content") or ""))
            else:
                parts.append(str(p))
        return "".join(parts)
    return str(content)


class LocalOpenAIBackend:
    """OpenAI 兼容 /v1/chat/completions 客户端（覆盖 Ollama/LM Studio/vLLM/通义/智谱/豆包/Kimi/OpenAI）。"""

    name = "openai_compatible"

    def __init__(self, endpoint: str, model: str, timeout: float = 12.0,
                 post_fn: Optional[Callable[..., Any]] = None, api_key: str = ""):
        self.endpoint = str(endpoint or "").strip()
        self.model = str(model or "").strip()
        self.timeout = float(timeout if timeout and timeout > 0 else 12.0)
        self.api_key = str(api_key or "").strip()
        self._post_fn = post_fn
        self.last_error = ""

    def chat_url(self) -> str:
        base = self.endpoint.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    def headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def payload(self, image_b64: str, *, step: str = "", goal: str = "",
                allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": build_messages(image_b64, step=step, goal=goal,
                                       allowed_actions=allowed_actions),
            "temperature": 0,
            "max_tokens": 256,
            "stream": False,
        }

    def complete(self, image_b64: str, *, step: str = "", goal: str = "",
                 allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> Optional[str]:
        self.last_error = ""
        try:
            url = self.chat_url()
            payload = self.payload(image_b64, step=step, goal=goal,
                                   allowed_actions=allowed_actions)
            if self._post_fn is not None:
                raw = _call_post(self._post_fn, url, payload, self.timeout, self.headers())
            else:
                raw = _http_post_json(url, payload, self.timeout, self.headers())
            if isinstance(raw, Mapping):
                data = raw
            else:
                data = json.loads(raw)
            choices = data.get("choices") if isinstance(data, Mapping) else None
            if not choices:
                self.last_error = "响应缺少 choices"
                return None
            msg = (choices[0] or {}).get("message") or {}
            content = _openai_content_text(msg.get("content"))
            if content is None:
                self.last_error = "响应缺少 message.content"
                return None
            return content
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            return None


class AnthropicBackend:
    """Anthropic Messages API：x-api-key + anthropic-version；图片 base64 source。"""

    name = "anthropic"

    def __init__(self, base_url: str, model: str, api_key: str, timeout: float = 12.0,
                 post_fn: Optional[Callable[..., Any]] = None):
        self.base_url = str(base_url or "").strip()
        self.model = str(model or "").strip()
        self.api_key = str(api_key or "").strip()
        self.timeout = float(timeout if timeout and timeout > 0 else 12.0)
        self._post_fn = post_fn
        self.last_error = ""

    def messages_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/v1/messages"):
            return base
        if base.endswith("/v1"):
            return base + "/messages"
        return base + "/v1/messages"

    def headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }

    def payload(self, image_b64: str, *, step: str = "", goal: str = "",
                allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": 256,
            "temperature": 0,
            "system": SYSTEM_PROMPT,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image", "source": {
                        "type": "base64", "media_type": "image/png", "data": image_b64}},
                    {"type": "text", "text": build_user_text(
                        step=step, goal=goal, allowed_actions=allowed_actions)},
                ],
            }],
        }

    def complete(self, image_b64: str, *, step: str = "", goal: str = "",
                 allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> Optional[str]:
        self.last_error = ""
        try:
            url = self.messages_url()
            payload = self.payload(image_b64, step=step, goal=goal,
                                   allowed_actions=allowed_actions)
            if self._post_fn is not None:
                raw = _call_post(self._post_fn, url, payload, self.timeout, self.headers())
            else:
                raw = _http_post_json(url, payload, self.timeout, self.headers())
            data = raw if isinstance(raw, Mapping) else json.loads(raw)
            content = data.get("content") if isinstance(data, Mapping) else None
            if not isinstance(content, list):
                self.last_error = "响应缺少 content"
                return None
            parts = []
            for p in content:
                if isinstance(p, Mapping) and p.get("type") in ("text", None):
                    parts.append(str(p.get("text") or ""))
            text = "".join(parts)
            return text if text else None
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            return None


class GeminiBackend:
    """Gemini generateContent：x-goog-api-key；body parts 用 inline_data。"""

    name = "gemini"

    def __init__(self, base_url: str, model: str, api_key: str, timeout: float = 12.0,
                 post_fn: Optional[Callable[..., Any]] = None):
        self.base_url = str(base_url or "").strip()
        self.model = str(model or "").strip()
        self.api_key = str(api_key or "").strip()
        self.timeout = float(timeout if timeout and timeout > 0 else 12.0)
        self._post_fn = post_fn
        self.last_error = ""

    def generate_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith(":generateContent"):
            return base
        if base.endswith("/v1beta") or base.endswith("/v1"):
            return base + f"/models/{self.model}:generateContent"
        return base + f"/v1beta/models/{self.model}:generateContent"

    def headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["x-goog-api-key"] = self.api_key
        return h

    def payload(self, image_b64: str, *, step: str = "", goal: str = "",
                allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> dict[str, Any]:
        return {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{
                "role": "user",
                "parts": [
                    {"text": build_user_text(step=step, goal=goal,
                                             allowed_actions=allowed_actions)},
                    {"inline_data": {"mime_type": "image/png", "data": image_b64}},
                ],
            }],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 256},
        }

    def complete(self, image_b64: str, *, step: str = "", goal: str = "",
                 allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> Optional[str]:
        self.last_error = ""
        try:
            url = self.generate_url()
            payload = self.payload(image_b64, step=step, goal=goal,
                                   allowed_actions=allowed_actions)
            if self._post_fn is not None:
                raw = _call_post(self._post_fn, url, payload, self.timeout, self.headers())
            else:
                raw = _http_post_json(url, payload, self.timeout, self.headers())
            data = raw if isinstance(raw, Mapping) else json.loads(raw)
            cands = data.get("candidates") if isinstance(data, Mapping) else None
            if not cands:
                self.last_error = "响应缺少 candidates"
                return None
            parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, Mapping))
            return text if text else None
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            return None


def make_backend(provider: AiProvider, api_key: str) -> Any:
    ptype = provider.type.lower()
    if ptype in ("openai_compatible", "ollama"):
        return LocalOpenAIBackend(provider.base_url, provider.model, provider.timeout,
                                  api_key=api_key)
    if ptype == "anthropic":
        return AnthropicBackend(provider.base_url, provider.model, api_key, provider.timeout)
    if ptype == "gemini":
        return GeminiBackend(provider.base_url, provider.model, api_key, provider.timeout)
    raise ValueError(f"不支持的 provider 类型: {provider.type}")


class AiVisionAssist:
    """视觉大模型兜底入口：截图+上下文 → 动作 JSON（不可用/失败返回 None）。"""

    def __init__(self, config: Optional[AiConfig | Mapping[str, Any]] = None, *,
                 backend: Any = None, config_source: Any = None,
                 backend_factory: Optional[Callable[[AiProvider, str], Any]] = None):
        if config is None:
            self.config = load_ai_config(config_source)
        elif isinstance(config, AiConfig):
            self.config = config
        else:
            self.config = AiConfig.from_mapping(config if isinstance(config, Mapping) else {})
        self.backend = backend
        self._injected = backend is not None
        self._backend_factory = backend_factory or make_backend
        self.attempts: list[tuple[AiProvider, str, Any]] = []
        self.last_error = ""
        self.last_provider = ""
        if not self._injected and self.config.enabled:
            for provider, key in self.config.entries():
                try:
                    b = self._backend_factory(provider, key)
                except Exception as e:  # noqa: BLE001
                    log.warning("[AI兜底] provider=%s type=%s 初始化失败: %s",
                                provider.name, provider.type, e)
                    continue
                self.attempts.append((provider, key, b))
        if not self._injected and not self.attempts:
            self.last_error = "AI 未启用或未配置可用 provider/key"

    @property
    def available(self) -> bool:
        if not self.config.enabled:
            return False
        if self._injected:
            return self.backend is not None
        return bool(self.attempts)

    def _log(self, level: int, msg: str, *args: Any) -> None:
        log.log(level, msg, *args)

    def assist(self, frame_or_image: Any, *, step: str = "", goal: str = "",
               allowed_actions: tuple[str, ...] = VALID_ACTIONS) -> Optional[dict[str, Any]]:
        """问 AI 要一个动作；禁用/未配置/超时/解析失败均返回 None，不抛异常。"""
        self.last_error = ""
        self.last_provider = ""
        if not self.config.enabled:
            return None
        if not self.available:
            self.last_error = self.last_error or "AI 未配置 endpoint/model 或缺少后端"
            return None
        image_b64 = encode_frame_base64(frame_or_image)
        if not image_b64:
            self.last_error = "当前帧无法编码为 PNG"
            return None

        def try_one(pname: str, ptype: str, pmodel: str, backend: Any) -> Optional[dict[str, Any]]:
            t0 = time.perf_counter()
            try:
                raw = backend.complete(image_b64, step=step, goal=goal,
                                       allowed_actions=allowed_actions)
            except Exception as e:  # noqa: BLE001
                elapsed = time.perf_counter() - t0
                self.last_error = f"{pname}: {type(e).__name__}: {e}"
                self._log(logging.WARNING,
                          "[AI兜底] provider=%s type=%s model=%s 调用失败(%.2fs): %s",
                          pname, ptype, pmodel, elapsed, self.last_error)
                return None
            elapsed = time.perf_counter() - t0
            if raw is None:
                why = getattr(backend, "last_error", "") or "无响应/超时"
                self.last_error = f"{pname}: {why}"
                self._log(logging.WARNING,
                          "[AI兜底] provider=%s type=%s model=%s 失败(%.2fs): %s",
                          pname, ptype, pmodel, elapsed, why)
                return None
            parsed = parse_ai_response(raw, allowed_actions=allowed_actions)
            if parsed is None:
                self.last_error = f"{pname}: 输出无法解析/校验失败: {str(raw)[:160]}"
                self._log(logging.WARNING,
                          "[AI兜底] provider=%s type=%s model=%s 输出非法(%.2fs): %s",
                          pname, ptype, pmodel, elapsed, str(raw)[:120])
                return None
            self.last_provider = pname
            self._log(logging.INFO,
                      "[AI兜底] provider=%s type=%s model=%s 成功(%.2fs) action=%s",
                      pname, ptype, pmodel, elapsed, parsed.get("action"))
            return parsed

        if self._injected:
            pname = "injected"
            ptype = "injected"
            pmodel = getattr(self.backend, "model", "") or self.config.model or ""
            return try_one(pname, ptype, pmodel, self.backend)

        for provider, _key, backend in self.attempts:
            parsed = try_one(provider.name, provider.type, provider.model, backend)
            if parsed is not None:
                return parsed
        return None


def get_assist(config_source: Any = None) -> AiVisionAssist:
    """按 app.yaml / ctx.config 的 ai 段构造兜底对象（默认关闭）。"""
    return AiVisionAssist(load_ai_config(config_source))


__all__ = [
    "AiConfig",
    "AiProvider",
    "AiVisionAssist",
    "AnthropicBackend",
    "GeminiBackend",
    "LocalOpenAIBackend",
    "PROVIDER_TYPES",
    "SCREEN_H",
    "SCREEN_W",
    "VALID_ACTIONS",
    "build_messages",
    "build_user_text",
    "encode_frame_base64",
    "get_assist",
    "load_ai_config",
    "make_backend",
    "parse_ai_response",
]
