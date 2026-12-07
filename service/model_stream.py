"""Collect a streamed completion, releasing only its status until business checks finish."""

import json
from http.client import IncompleteRead
from time import monotonic
from contextvars import ContextVar
from urllib.error import HTTPError, URLError
from uuid import uuid4

from psycopg.types.json import Jsonb

active = ContextVar("customer_turn_model_observer", default=None)


class ModelTemporarilyUnavailable(Exception):
    pass


def observe(store, turn_id, request_key=None):
    def record(attempt, event, **data):
        with store.write() as cur:
            if event == "start":
                cur.execute(
                    "INSERT INTO turn_model_observation(attempt_id,turn_id,model) VALUES(%s,%s,%s)",
                    (attempt, turn_id, data["model"]),
                )
            elif event == "first_delta":
                cur.execute(
                    "UPDATE turn_model_observation SET first_delta_at=clock_timestamp() WHERE attempt_id=%s",
                    (attempt,),
                )
            else:
                cur.execute(
                    """UPDATE turn_model_observation SET finished_at=clock_timestamp(), outcome=%s,
                               request_id=%s,model=COALESCE(%s,model),usage=%s WHERE attempt_id=%s""",
                    (
                        event,
                        data.get("request_id"),
                        data.get("model"),
                        Jsonb(data["usage"]) if data.get("usage") is not None else None,
                        attempt,
                    ),
                )

            if request_key:
                from .buyer_progress import notify
                notify(cur,request_key)

    return record


def receive(response, on_first, metadata=None):
    metadata = {} if metadata is None else metadata
    message = {"role": "assistant"}
    content, calls = [], {}
    request_id = model = usage = finish = None
    seen_delta = ended = False
    deadline = monotonic() + 45
    for raw in response:
        if monotonic() >= deadline:
            raise ModelTemporarilyUnavailable(
                "Completion stream exceeded the turn's read budget"
            )
        line = raw.decode("utf8").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            ended = True
            break
        chunk = json.loads(data)
        if "error" in chunk:
            raise RuntimeError("Provider rejected the completion stream")
        request_id = chunk.get("id") or request_id
        model = chunk.get("model") or model
        usage = chunk.get("usage") or usage
        metadata.update(request_id=request_id, model=model, usage=usage)
        for choice in chunk.get("choices", []):
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            for part in delta.get("tool_calls") or []:
                call = calls.setdefault(
                    part["index"],
                    {"type": "function", "function": {"name": "", "arguments": ""}},
                )
                if part.get("id"):
                    call["id"] = part["id"]
                for key, value in (part.get("function") or {}).items():
                    if key in ("arguments", "name") and value:
                        call["function"][key] += value
            if not seen_delta and (content or calls):
                on_first()
                seen_delta = True
            finish = choice.get("finish_reason") or finish
    if not ended or not finish or not request_id:
        raise ModelTemporarilyUnavailable("Interrupted completion stream")
    if content:
        message["content"] = "".join(content)
    if calls:
        message["tool_calls"] = [calls[k] for k in sorted(calls)]
    return {
        "id": request_id,
        "model": model,
        "usage": usage,
        "choices": [{"message": message, "finish_reason": finish}],
    }


def observed_response(open_response, model, record):
    attempt = uuid4()
    record(attempt, "start", model=model)
    metadata = {}
    try:
        with open_response() as response:
            body = receive(response, lambda: record(attempt, "first_delta"), metadata)
    except (
        HTTPError,
        URLError,
        TimeoutError,
        ConnectionError,
        IncompleteRead,
        ModelTemporarilyUnavailable,
    ) as exc:
        transient = (
            exc.code in (408, 500, 502, 503, 504)
            if isinstance(exc, HTTPError)
            else isinstance(
                exc,
                (
                    TimeoutError,
                    ConnectionError,
                    IncompleteRead,
                    ModelTemporarilyUnavailable,
                ),
            )
            or isinstance(exc.reason, (TimeoutError, ConnectionError))
        )
        record(attempt, "interrupted" if transient else "rejected", **metadata)
        if transient:
            raise ModelTemporarilyUnavailable("Model connection interrupted") from exc
        raise
    except Exception:
        record(attempt, "invalid_response", **metadata)
        raise
    record(
        attempt,
        body["choices"][0]["finish_reason"],
        request_id=body["id"],
        model=body["model"],
        usage=body["usage"],
    )
    return body
