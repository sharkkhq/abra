#!/usr/bin/env python3
"""Transparent DeepSeek API reverse proxy for ground-truth wire-level harness telemetry.

Listens on 127.0.0.1:<port> and forwards to https://api.deepseek.com, supporting:
  - OpenAI Chat Completions (/v1/chat/completions, /chat/completions, /v1/models)
  - Anthropic Messages (/anthropic/v1/messages, /v1/messages)
  - OpenAI Responses API (/v1/responses, /responses) translated to DeepSeek Chat Completions
    so Responses-only harnesses like Codex CLI can be benchmarked on the exact same model.

NEVER logs Authorization or x-api-key headers.
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import socketserver
import ssl
import sys
import threading
import time
import uuid
import zlib

UPSTREAM_HOST = "api.deepseek.com"
UPSTREAM_PORT = 443
LOG_LOCK = threading.Lock()
LOG_PATH = os.environ.get("BENCH_PROXY_LOG", "/tmp/proxy_trace.jsonl")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")


def extract_request_metrics(path: str, body: bytes) -> dict:
    info = {
        "model": "",
        "stream": False,
        "system_prompt_bytes": 0,
        "tools_count": 0,
        "tools_schema_bytes": 0,
        "messages_count": 0,
        "is_anthropic": "/messages" in path,
        "is_responses": "/responses" in path,
    }
    if not body:
        return info
    try:
        obj = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return info
    if not isinstance(obj, dict):
        return info
    info["model"] = str(obj.get("model", ""))
    info["stream"] = bool(obj.get("stream", False))

    sys_bytes = 0
    if "system" in obj and obj["system"]:
        sys_val = obj["system"]
        sys_bytes += len(sys_val.encode("utf-8")) if isinstance(sys_val, str) else len(json.dumps(sys_val, ensure_ascii=False).encode("utf-8"))
    if "instructions" in obj and isinstance(obj["instructions"], str):
        sys_bytes += len(obj["instructions"].encode("utf-8"))
    msgs = obj.get("messages")
    if isinstance(msgs, list):
        info["messages_count"] = len(msgs)
        for m in msgs:
            if isinstance(m, dict) and m.get("role") in ("system", "developer"):
                c = m.get("content", "")
                sys_bytes += len(c.encode("utf-8")) if isinstance(c, str) else len(json.dumps(c, ensure_ascii=False).encode("utf-8"))
    inp = obj.get("input")
    if isinstance(inp, list):
        info["messages_count"] = len(inp)
        for item in inp:
            if isinstance(item, dict) and item.get("role") in ("system", "developer"):
                c = item.get("content", "")
                sys_bytes += len(c.encode("utf-8")) if isinstance(c, str) else len(json.dumps(c, ensure_ascii=False).encode("utf-8"))
    info["system_prompt_bytes"] = sys_bytes

    tools = obj.get("tools")
    if isinstance(tools, list):
        info["tools_count"] = len(tools)
        info["tools_schema_bytes"] = len(json.dumps(tools, ensure_ascii=False).encode("utf-8"))
    return info


def translate_responses_to_chat(resp_obj: dict) -> dict:
    """Convert OpenAI Responses API request into DeepSeek Chat Completions request."""
    messages = []
    instr = resp_obj.get("instructions")
    if isinstance(instr, str) and instr:
        messages.append({"role": "system", "content": instr})

    inp = resp_obj.get("input")
    if isinstance(inp, str):
        messages.append({"role": "user", "content": inp})
    elif isinstance(inp, list):
        pending_assistant_tcs: list[dict] = []

        def flush_pending_tcs():
            nonlocal pending_assistant_tcs
            if pending_assistant_tcs:
                messages.append({"role": "assistant", "content": "", "tool_calls": pending_assistant_tcs})
                pending_assistant_tcs = []

        for item in inp:
            if not isinstance(item, dict):
                continue
            itype = item.get("type", "")
            role = item.get("role", "")
            if itype == "function_call":
                cid = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:12]}")
                args = item.get("arguments", "{}")
                if not isinstance(args, str):
                    args = json.dumps(args, ensure_ascii=False)
                pending_assistant_tcs.append({
                    "id": cid,
                    "type": "function",
                    "function": {"name": str(item.get("name", "")), "arguments": args},
                })
                continue
            flush_pending_tcs()
            if itype == "function_call_output":
                cid = str(item.get("call_id", ""))
                out_v = item.get("output", "")
                if not isinstance(out_v, str):
                    out_v = json.dumps(out_v, ensure_ascii=False)
                messages.append({"role": "tool", "tool_call_id": cid, "content": out_v})
                continue
            if role in ("system", "developer", "user", "assistant"):
                mapped_role = "system" if role == "developer" else role
                content = item.get("content", "")
                if isinstance(content, list):
                    parts = []
                    for blk in content:
                        if isinstance(blk, dict) and blk.get("type") in ("input_text", "output_text", "text"):
                            parts.append(str(blk.get("text", "")))
                    text = "\n".join(parts)
                else:
                    text = str(content)
                messages.append({"role": mapped_role, "content": text})
        flush_pending_tcs()

    chat_req: dict = {
        "model": resp_obj.get("model", "deepseek-chat"),
        "messages": messages,
        "stream": False,
    }
    if "max_output_tokens" in resp_obj and resp_obj["max_output_tokens"]:
        chat_req["max_tokens"] = min(int(resp_obj["max_output_tokens"]), 8192)
    tools_in = resp_obj.get("tools")
    if isinstance(tools_in, list) and tools_in:
        chat_tools = []
        for t in tools_in:
            if not isinstance(t, dict):
                continue
            if t.get("type") == "function":
                name = t.get("name") or (t.get("function") or {}).get("name")
                desc = t.get("description") or (t.get("function") or {}).get("description", "")
                params = t.get("parameters") or (t.get("function") or {}).get("parameters") or {"type": "object", "properties": {}}
                if name:
                    chat_tools.append({
                        "type": "function",
                        "function": {"name": name, "description": desc, "parameters": params},
                    })
        if chat_tools:
            chat_req["tools"] = chat_tools
    return chat_req


def chat_resp_to_responses_events(model: str, chat_obj: dict) -> tuple[list[tuple[str, dict]], dict]:
    """Convert DeepSeek Chat Completions JSON response into Responses API SSE events & usage."""
    resp_id = f"resp_{uuid.uuid4().hex[:16]}"
    usage = chat_obj.get("usage") or {}
    ptok = int(usage.get("prompt_tokens", 0) or 0)
    ctok = int(usage.get("completion_tokens", 0) or 0)
    hit = usage.get("prompt_cache_hit_tokens")
    if hit is None and isinstance(usage.get("prompt_tokens_details"), dict):
        hit = usage["prompt_tokens_details"].get("cached_tokens", 0)
    hit = int(hit or 0)
    miss = int(usage.get("prompt_cache_miss_tokens") or max(0, ptok - hit))

    choices = chat_obj.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices else {}
    content = msg.get("content") or ""
    tcs = msg.get("tool_calls") or []

    output_items: list[dict] = []
    events: list[tuple[str, dict]] = []
    base_resp = {
        "id": resp_id,
        "object": "response",
        "status": "in_progress",
        "model": model,
        "output": [],
    }
    events.append(("response.created", {"type": "response.created", "response": base_resp}))
    events.append(("response.in_progress", {"type": "response.in_progress", "response": base_resp}))

    out_idx = 0
    if content:
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        item_added = {
            "id": msg_id,
            "type": "message",
            "status": "in_progress",
            "role": "assistant",
            "content": [],
        }
        events.append(("response.output_item.added", {"type": "response.output_item.added", "output_index": out_idx, "item": item_added}))
        events.append(("response.content_part.added", {"type": "response.content_part.added", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}}))
        events.append(("response.output_text.delta", {"type": "response.output_text.delta", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "delta": content}))
        events.append(("response.output_text.done", {"type": "response.output_text.done", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "text": content}))
        events.append(("response.content_part.done", {"type": "response.content_part.done", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "part": {"type": "output_text", "text": content, "annotations": []}}))
        done_item = {
            "id": msg_id,
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": content, "annotations": []}],
        }
        events.append(("response.output_item.done", {"type": "response.output_item.done", "output_index": out_idx, "item": done_item}))
        output_items.append(done_item)
        out_idx += 1

    tool_names = []
    for tc in tcs:
        fn = tc.get("function") or {}
        fc_id = f"fc_{uuid.uuid4().hex[:12]}"
        call_id = str(tc.get("id") or fc_id)
        name = str(fn.get("name", ""))
        args = str(fn.get("arguments", "{}"))
        tool_names.append(name)
        item_added = {
            "id": fc_id,
            "type": "function_call",
            "status": "in_progress",
            "call_id": call_id,
            "name": name,
            "arguments": "",
        }
        events.append(("response.output_item.added", {"type": "response.output_item.added", "output_index": out_idx, "item": item_added}))
        events.append(("response.function_call_arguments.delta", {"type": "response.function_call_arguments.delta", "item_id": fc_id, "output_index": out_idx, "delta": args}))
        events.append(("response.function_call_arguments.done", {"type": "response.function_call_arguments.done", "item_id": fc_id, "output_index": out_idx, "arguments": args}))
        done_item = {
            "id": fc_id,
            "type": "function_call",
            "status": "completed",
            "call_id": call_id,
            "name": name,
            "arguments": args,
        }
        events.append(("response.output_item.done", {"type": "response.output_item.done", "output_index": out_idx, "item": done_item}))
        output_items.append(done_item)
        out_idx += 1

    final_resp = {
        "id": resp_id,
        "object": "response",
        "status": "completed",
        "model": model,
        "output": output_items,
        "usage": {
            "input_tokens": ptok,
            "input_tokens_details": {"cached_tokens": hit},
            "output_tokens": ctok,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": ptok + ctok,
        },
    }
    events.append(("response.completed", {"type": "response.completed", "response": final_resp}))
    usage_out = {
        "prompt_tokens": ptok,
        "completion_tokens": ctok,
        "cache_hit_tokens": hit,
        "cache_miss_tokens": miss,
        "tool_calls": len(tcs),
        "tool_names": tool_names,
    }
    return events, usage_out


def parse_usage_and_tools(is_anthropic: bool, is_sse: bool, raw_resp: bytes) -> dict:
    out = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 0,
        "tool_calls": 0,
        "tool_names": [],
    }
    if not raw_resp:
        return out
    text = raw_resp.decode("utf-8", errors="replace")

    if not is_sse:
        try:
            obj = json.loads(text)
        except Exception:
            return out
        if not isinstance(obj, dict):
            return out
        usage = obj.get("usage")
        if isinstance(usage, dict):
            if is_anthropic:
                inp = int(usage.get("input_tokens", 0) or 0)
                cache_read = int(usage.get("cache_read_input_tokens", 0) or 0)
                cache_create = int(usage.get("cache_creation_input_tokens", 0) or 0)
                out["prompt_tokens"] = inp + cache_read + cache_create
                out["cache_hit_tokens"] = cache_read
                out["cache_miss_tokens"] = inp + cache_create
                out["completion_tokens"] = int(usage.get("output_tokens", 0) or 0)
            else:
                out["prompt_tokens"] = int(usage.get("prompt_tokens", 0) or 0)
                out["completion_tokens"] = int(usage.get("completion_tokens", 0) or 0)
                hit = usage.get("prompt_cache_hit_tokens")
                if hit is None and isinstance(usage.get("prompt_tokens_details"), dict):
                    hit = usage["prompt_tokens_details"].get("cached_tokens", 0)
                out["cache_hit_tokens"] = int(hit or 0)
                miss = usage.get("prompt_cache_miss_tokens")
                out["cache_miss_tokens"] = int(miss) if miss is not None else max(0, out["prompt_tokens"] - out["cache_hit_tokens"])
        if is_anthropic:
            for blk in obj.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") == "tool_use":
                    out["tool_calls"] += 1
                    out["tool_names"].append(str(blk.get("name", "")))
        else:
            choices = obj.get("choices") or []
            if choices and isinstance(choices[0], dict):
                tcs = (choices[0].get("message") or {}).get("tool_calls") or []
                out["tool_calls"] += len(tcs)
                for tc in tcs:
                    out["tool_names"].append(str(((tc.get("function") or {}).get("name", ""))))
        return out

    seen_tc_indices: set[int] = set()
    anth_in = anth_cache_read = anth_cache_create = anth_out = 0
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            ev = json.loads(payload)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        if is_anthropic:
            et = ev.get("type", "")
            if et == "message_start":
                u = (ev.get("message") or {}).get("usage") or {}
                anth_in = int(u.get("input_tokens", 0) or 0)
                anth_cache_read = int(u.get("cache_read_input_tokens", 0) or 0)
                anth_cache_create = int(u.get("cache_creation_input_tokens", 0) or 0)
            elif et == "message_delta":
                u = ev.get("usage") or {}
                if "output_tokens" in u:
                    anth_out = int(u.get("output_tokens", 0) or 0)
            elif et == "content_block_start":
                cb = ev.get("content_block") or {}
                if cb.get("type") == "tool_use":
                    out["tool_calls"] += 1
                    out["tool_names"].append(str(cb.get("name", "")))
        else:
            u = ev.get("usage")
            if isinstance(u, dict):
                out["prompt_tokens"] = int(u.get("prompt_tokens", 0) or 0)
                out["completion_tokens"] = int(u.get("completion_tokens", 0) or 0)
                hit = u.get("prompt_cache_hit_tokens")
                if hit is None and isinstance(u.get("prompt_tokens_details"), dict):
                    hit = u["prompt_tokens_details"].get("cached_tokens", 0)
                out["cache_hit_tokens"] = int(hit or 0)
                miss = u.get("prompt_cache_miss_tokens")
                out["cache_miss_tokens"] = int(miss) if miss is not None else max(0, out["prompt_tokens"] - out["cache_hit_tokens"])
            choices = ev.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                delta = choices[0].get("delta") or {}
                tcs = delta.get("tool_calls") if isinstance(delta, dict) else None
                if isinstance(tcs, list):
                    for tc in tcs:
                        if not isinstance(tc, dict):
                            continue
                        idx = int(tc.get("index", 0) or 0)
                        fn = tc.get("function") or {}
                        name = fn.get("name") if isinstance(fn, dict) else None
                        if idx not in seen_tc_indices:
                            seen_tc_indices.add(idx)
                            out["tool_calls"] += 1
                            if name:
                                out["tool_names"].append(str(name))
    if is_anthropic:
        out["prompt_tokens"] = anth_in + anth_cache_read + anth_cache_create
        out["cache_hit_tokens"] = anth_cache_read
        out["cache_miss_tokens"] = anth_in + anth_cache_create
        out["completion_tokens"] = anth_out
    return out


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            chunks = []
            while True:
                sz_line = self.rfile.readline()
                if not sz_line:
                    break
                sz = int(sz_line.split(b";")[0].strip(), 16)
                if sz == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(sz))
                self.rfile.readline()
            return b"".join(chunks)
        req_len = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(req_len) if req_len > 0 else b""

    def _handle_responses_adapter(self, t_start: float, body: bytes, req_meta: dict):
        """Bridge OpenAI Responses API (/v1/responses) <-> DeepSeek /v1/chat/completions."""
        try:
            resp_obj = json.loads(body.decode("utf-8"))
        except Exception as exc:
            err_b = json.dumps({"error": {"message": str(exc)}}).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_b)))
            self.end_headers()
            self.wfile.write(err_b)
            return

        chat_req = translate_responses_to_chat(resp_obj)
        chat_body = json.dumps(chat_req, ensure_ascii=False).encode("utf-8")
        fwd_headers = {
            "Host": UPSTREAM_HOST,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Length": str(len(chat_body)),
        }
        ctx = ssl.create_default_context()
        conn = http.client.HTTPSConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=180, context=ctx)
        status = 502
        usage_out = {"prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0, "cache_miss_tokens": 0, "tool_calls": 0, "tool_names": []}
        resp_bytes_len = 0
        ttft_ms = 0.0
        try:
            conn.request("POST", "/v1/chat/completions", body=chat_body, headers=fwd_headers)
            up = conn.getresponse()
            status = up.status
            up_data = up.read()
            ttft_ms = (time.monotonic() - t_start) * 1000.0
            if status >= 400:
                resp_bytes_len = len(up_data)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(up_data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(up_data)
            else:
                chat_obj = json.loads(up_data.decode("utf-8"))
                events, usage_out = chat_resp_to_responses_events(chat_req["model"], chat_obj)
                if resp_obj.get("stream", True):
                    sse_chunks = []
                    for ename, epayload in events:
                        sse_chunks.append(f"event: {ename}\ndata: {json.dumps(epayload, ensure_ascii=False)}\n\n".encode("utf-8"))
                    sse_bytes = b"".join(sse_chunks)
                    resp_bytes_len = len(sse_bytes)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(sse_bytes)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(sse_bytes)
                else:
                    final_json = json.dumps(events[-1][1]["response"], ensure_ascii=False).encode("utf-8")
                    resp_bytes_len = len(final_json)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(final_json)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(final_json)
                self.wfile.flush()
        except Exception as exc:
            err_b = json.dumps({"error": {"message": f"responses adapter error: {exc}"}}).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_b)))
            self.end_headers()
            self.wfile.write(err_b)
        finally:
            conn.close()

        wall_ms = (time.monotonic() - t_start) * 1000.0
        rec = {
            "ts_mono": t_start,
            "method": "POST",
            "path": "/v1/responses",
            "status": status,
            "req_bytes": len(body),
            "resp_bytes": resp_bytes_len,
            "ttft_ms": round(ttft_ms, 2),
            "wall_ms": round(wall_ms, 2),
            "is_sse": True,
            **req_meta,
            **usage_out,
        }
        with LOG_LOCK:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")

    def _handle(self, method: str):
        t_start = time.monotonic()
        body = self._read_body()
        path = self.path
        if path.startswith("/v1/messages"):
            upstream_path = "/anthropic" + path
        else:
            upstream_path = path

        req_meta = extract_request_metrics(upstream_path, body)

        if method == "POST" and ("/responses" in upstream_path):
            self._handle_responses_adapter(t_start, body, req_meta)
            return

        forward_body = body
        if method == "POST" and "/chat/completions" in upstream_path and body:
            try:
                obj = json.loads(body.decode("utf-8"))
                changed = False
                if isinstance(obj, dict) and obj.get("stream") is True and "stream_options" not in obj:
                    obj["stream_options"] = {"include_usage": True}
                    changed = True
                force_model = os.environ.get("BENCH_FORCE_MODEL", "").strip()
                if isinstance(obj, dict) and force_model and obj.get("model") != force_model:
                    obj["model"] = force_model
                    changed = True
                if changed:
                    forward_body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass

        fwd_headers = {}
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in ("host", "content-length", "transfer-encoding", "connection", "accept-encoding", "authorization", "x-api-key"):
                continue
            fwd_headers[k] = v
        fwd_headers["Host"] = UPSTREAM_HOST
        fwd_headers["Accept-Encoding"] = "identity"
        if DEEPSEEK_API_KEY:
            if req_meta["is_anthropic"]:
                fwd_headers["x-api-key"] = DEEPSEEK_API_KEY
            else:
                fwd_headers["Authorization"] = f"Bearer {DEEPSEEK_API_KEY}"
        if forward_body:
            fwd_headers["Content-Length"] = str(len(forward_body))

        ctx = ssl.create_default_context()
        conn = http.client.HTTPSConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=180, context=ctx)
        ttft_ms = 0.0
        raw_resp = bytearray()
        status = 502
        is_sse = False
        try:
            conn.request(method, upstream_path, body=forward_body if method != "GET" else None, headers=fwd_headers)
            resp = conn.getresponse()
            status = resp.status
            ctype = resp.getheader("Content-Type", "")
            is_sse = "text/event-stream" in ctype.lower()
            cenc = resp.getheader("Content-Encoding", "").lower()

            if is_sse:
                self.send_response(status)
                for k, v in resp.getheaders():
                    kl = k.lower()
                    if kl in ("transfer-encoding", "content-length", "connection", "content-encoding"):
                        continue
                    self.send_header(k, v)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    if ttft_ms == 0.0:
                        ttft_ms = (time.monotonic() - t_start) * 1000.0
                    raw_resp.extend(chunk)
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                data = resp.read()
                ttft_ms = (time.monotonic() - t_start) * 1000.0
                if cenc == "gzip":
                    try:
                        data = zlib.decompress(data, 16 + zlib.MAX_WBITS)
                    except Exception:
                        pass
                raw_resp.extend(data)
                self.send_response(status)
                for k, v in resp.getheaders():
                    kl = k.lower()
                    if kl in ("transfer-encoding", "content-length", "connection", "content-encoding"):
                        continue
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.wfile.flush()
        except Exception as exc:
            err_b = json.dumps({"error": {"message": f"proxy error: {exc}"}}).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_b)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(err_b)
        finally:
            conn.close()

        wall_ms = (time.monotonic() - t_start) * 1000.0
        usage = parse_usage_and_tools(req_meta["is_anthropic"], is_sse, bytes(raw_resp))
        rec = {
            "ts_mono": t_start,
            "method": method,
            "path": upstream_path,
            "status": status,
            "req_bytes": len(body),
            "resp_bytes": len(raw_resp),
            "ttft_ms": round(ttft_ms, 2),
            "wall_ms": round(wall_ms, 2),
            "is_sse": is_sse,
            **req_meta,
            **usage,
        }
        with LOG_LOCK:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")

    def do_POST(self):
        self._handle("POST")

    def do_GET(self):
        self._handle("GET")


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    srv = ThreadedHTTPServer(("127.0.0.1", port), ProxyHandler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
