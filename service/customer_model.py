"""DeepSeek chat completions shared by the customer agent and the independent test buyer."""

import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

from pydantic import BaseModel

from . import model_stream


class ReplyReview(BaseModel):
    supported: bool
    correction: str


def structured(prompt, data, schema):
    messages = [
        {"role": "system", "content": prompt + " 只输出符合该 schema 的 JSON：" +
         json.dumps(schema.model_json_schema(), ensure_ascii=False)},
        {"role": "user", "content": json.dumps(data, ensure_ascii=False, default=str)},
    ]
    msg, receipt = complete(messages, temperature=0, json_object=True)
    return schema.model_validate_json(msg["content"]), receipt


def complete(messages, tools=(), *, temperature=0.1, json_object=False, required_tool=None):
    if os.environ.get("SERVICE_FLOW_MODEL", "deepseek") == "off":
        raise RuntimeError("Customer model is disabled")
    secret = os.getenv("DEEPSEEK_API_KEY")
    if not secret:
        path = Path(
            os.getenv("DEEPSEEK_KEY_FILE")
            or Path(__file__).resolve().parents[1] / ".local/deepseek-key.txt"
        )
        secret = path.read_text(encoding="utf-8-sig").strip()
    payload = dict(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
        messages=messages,
        temperature=temperature,
        max_tokens=1000,
        thinking={"type": "disabled"},
    )
    if tools:
        payload["tools"] = list(tools)
        if required_tool:
            payload["tool_choice"] = dict(type="function",function=dict(name=required_tool))
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    observer = model_stream.active.get()
    if observer:
        payload.update(stream=True, stream_options={"include_usage": True})
    req = Request(
        "https://api.deepseek.com/chat/completions",
        json.dumps(payload).encode(),
        {"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
    )
    if observer:
        body = model_stream.observed_response(lambda: urlopen(req, timeout=45), payload["model"], observer)
    else:
        with urlopen(req, timeout=45) as response:
            body = json.load(response)
    choice = body["choices"][0]
    if choice["finish_reason"] == "length":
        raise RuntimeError("Incomplete customer-model response")
    msg = choice["message"]
    msg = {
        k: msg[k] for k in ("role", "content", "tool_calls") if msg.get(k) is not None
    }
    return msg, dict(
        request_id=body["id"], model=body["model"], usage=body.get("usage", {})
    )
