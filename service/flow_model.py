"""A single short field proposal for ambiguous buyer wording; deterministic reads never call the model."""
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field


class Proposal(BaseModel):
    value: str = Field(max_length=80)
    quote: str = Field(max_length=200)


def propose(field, choices, text, context):
    if os.getenv("SERVICE_FLOW_MODEL", "deepseek") == "off":
        return {"status": "off"}
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        path = Path(os.getenv("DEEPSEEK_KEY_FILE") or Path(__file__).resolve().parents[1] / ".local/deepseek-key.txt")
        if not path.is_file():
            return {"status": "unconfigured"}
        key = path.read_text(encoding="utf-8-sig").strip()
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    payload = {"model": model, "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 110,
               "response_format": {"type":"json_object"}, "messages": [
                   {"role":"system", "content":"提取电商买家本轮明确肯定的字段。value 从选项选；quote 摘录能证明该值的连续原话。未知、否定或只知道线材一端时 value 为空。只返回 JSON，形如 {\"value\":\"\",\"quote\":\"\"}。"},
                   {"role":"user", "content":json.dumps(dict(field=field, choices=choices, context=context, text=text), ensure_ascii=False)}]}
    request = Request("https://api.deepseek.com/chat/completions", json.dumps(payload).encode(),
                      {"Authorization": "Bearer " + key, "Content-Type":"application/json"})
    receipt = {"model": model, "field": field}
    try:
        with urlopen(request, timeout=12) as response:
            body = json.load(response)
        receipt.update(usage=body.get("usage", {}), request_id=body.get("id"))
        item = Proposal.model_validate_json(body["choices"][0]["message"]["content"])
    except HTTPError as exc:
        return dict(receipt, status="unavailable", error=f"HTTP {exc.code}")
    except (OSError, ValueError, KeyError, IndexError):
        return dict(receipt, status="unavailable")
    valid = item.value in choices and bool(item.quote) and item.quote in text
    return dict(receipt, **item.model_dump(), status="proposed" if valid else "unresolved")
