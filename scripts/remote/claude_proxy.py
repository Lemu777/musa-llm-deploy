#!/usr/bin/env python3
"""claude_proxy.py — Anthropic /v1/messages compatibility layer for llama-server.

Translates Anthropic Messages API requests into OpenAI chat-completions calls
against llama-server, and translates responses (including SSE streaming) back
into Anthropic event format. Lets Claude-ecosystem clients (Anthropic SDK,
Claude Code) talk to a llama.cpp server unchanged.

Env:
  UPSTREAM   upstream OpenAI-compatible base URL (default http://127.0.0.1:8081)
  PORT       listen port (default 8082)
  PROXY_KEY  if set, require clients to send this value in x-api-key or
             Authorization: Bearer (optional auth front door)

Pure stdlib + aiohttp. Run: python3 claude_proxy.py
"""

import asyncio
import json
import os
import time

from aiohttp import ClientSession, ClientTimeout, web

UPSTREAM = os.environ.get("UPSTREAM", "http://127.0.0.1:8081").rstrip("/")
PORT = int(os.environ.get("PORT", "8082"))
PROXY_KEY = os.environ.get("PROXY_KEY", "")
UPSTREAM_MODEL = os.environ.get("UPSTREAM_MODEL", "")
# When set (e.g. "qwen4u"), EVERY request's model field is rewritten to it.
# Clients send arbitrary names ("claude-3-5-sonnet", "qwen", "default") while
# the engine registers exactly one model — without the alias every call 404s.

STOP_REASON = {"stop": "end_turn", "length": "max_tokens", "content_filter": "end_turn"}


# ---------------------------------------------------------------------------
# Pure translation functions (unit-testable without IO).
# ---------------------------------------------------------------------------

def _text_blocks(content):
    """Anthropic content (str or block list) -> list of text/image dicts."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content


def anthropic_to_openai(body):
    """Anthropic /v1/messages body -> (openai_body, system_text)."""
    msgs = []
    system = body.get("system")
    if system:
        if isinstance(system, list):
            system = "\n".join(b.get("text", "") for b in system if b.get("type") == "text")
        msgs.append({"role": "system", "content": system})

    for m in body.get("messages", []):
        parts = []
        for b in _text_blocks(m.get("content", "")):
            if b.get("type") == "text":
                parts.append({"type": "text", "text": b.get("text", "")})
            elif b.get("type") == "image":
                src = b.get("source", {})
                if src.get("type") == "base64":
                    parts.append({
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{src.get('media_type', 'image/jpeg')};base64,{src.get('data', '')}"
                        },
                    })
        msgs.append({"role": m.get("role", "user"), "content": parts})

    out = {
        "model": UPSTREAM_MODEL or body.get("model", "default"),
        "messages": msgs,
        "max_tokens": body.get("max_tokens", 4096),
    }
    for k in ("temperature", "top_p"):
        if body.get(k) is not None:
            out[k] = body[k]
    if body.get("stop_sequences"):
        out["stop"] = body["stop_sequences"]
    if body.get("stream"):
        out["stream"] = True
    return out


def openai_to_anthropic(resp):
    """Non-streaming OpenAI chat response -> Anthropic Messages response."""
    choice = resp["choices"][0]
    msg = choice.get("message", {})
    text = msg.get("content") or ""
    content = []
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})
    elif isinstance(text, list):  # some backends emit content parts
        for p in text:
            if p.get("type") == "text":
                content.append({"type": "text", "text": p["text"]})
    usage = resp.get("usage", {}) or {}
    return {
        "id": "msg_" + str(resp.get("id", "")).replace("chatcmpl-", "") or "msg_0",
        "type": "message",
        "role": "assistant",
        "model": resp.get("model", "unknown"),
        "content": content,
        "stop_reason": STOP_REASON.get(choice.get("finish_reason"), "end_turn"),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


class StreamTranslator:
    """Accumulates OpenAI SSE deltas, emits Anthropic SSE events.

    Usage: for each upstream `data: {...}` payload (parsed dict), call
    feed(obj) -> list of Anthropic event dicts (event-name, data) pairs.
    Call finish() after the upstream stream ends.
    """

    def __init__(self, model):
        self.model = model
        self.started = False
        self.block_open = False
        self.block_idx = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.stop_reason = "end_turn"

    def _header(self):
        return {
            "event": "message_start",
            "data": {
                "type": "message_start",
                "message": {
                    "id": "msg_" + str(int(time.time() * 1000)),
                    "type": "message",
                    "role": "assistant",
                    "model": self.model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": self.input_tokens, "output_tokens": 0},
                },
            },
        }

    def feed(self, obj):
        out = []
        if not self.started:
            self.started = True
            u = obj.get("usage") or {}
            self.input_tokens = u.get("prompt_tokens", 0) or 0
            out.append(self._header())
        choice = (obj.get("choices") or [{}])[0]
        delta = choice.get("delta") or {}
        text = delta.get("content")
        if text:
            if not self.block_open:
                self.block_open = True
                out.append({
                    "event": "content_block_start",
                    "data": {
                        "type": "content_block_start",
                        "index": self.block_idx,
                        "content_block": {"type": "text", "text": ""},
                    },
                })
            out.append({
                "event": "content_block_delta",
                "data": {
                    "type": "content_block_delta",
                    "index": self.block_idx,
                    "delta": {"type": "text_delta", "text": text},
                },
            })
        reason = choice.get("finish_reason")
        if reason:
            self.stop_reason = STOP_REASON.get(reason, "end_turn")
        u = obj.get("usage") or {}
        if u.get("completion_tokens"):
            self.output_tokens = u["completion_tokens"]
        if u.get("prompt_tokens"):
            self.input_tokens = u["prompt_tokens"]
        return out

    def finish(self):
        out = []
        if not self.started:
            out.append(self._header())
        if self.block_open:
            out.append({
                "event": "content_block_stop",
                "data": {"type": "content_block_stop", "index": self.block_idx},
            })
        out.append({
            "event": "message_delta",
            "data": {
                "type": "message_delta",
                "delta": {"stop_reason": self.stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": self.output_tokens},
            },
        })
        out.append({"event": "message_stop", "data": {"type": "message_stop"}})
        return out


# ---------------------------------------------------------------------------
# HTTP plumbing.
# ---------------------------------------------------------------------------

def _authorized(request):
    if not PROXY_KEY:
        return True
    key = request.headers.get("x-api-key", "")
    if not key:
        auth = request.headers.get("authorization", "")
        key = auth[7:] if auth.lower().startswith("bearer ") else ""
    return key == PROXY_KEY


async def _sse_lines(chunk_iter):
    """Async-yield parsed `data:` payloads from an upstream SSE byte stream."""
    buf = b""
    async for chunk in chunk_iter:
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                payload = line[5:].strip()
                if payload and payload != b"[DONE]":
                    try:
                        yield json.loads(payload)
                    except json.JSONDecodeError:
                        pass


async def _post_upstream(session, path, body):
    return await session.post(UPSTREAM + path, json=body,
                              timeout=ClientTimeout(total=None, sock_read=600))


async def messages_handler(request):
    if not _authorized(request):
        return web.json_response({"error": {"type": "authentication_error",
                                            "message": "invalid x-api-key"}}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": {"type": "invalid_request_error",
                                            "message": "body must be JSON"}}, status=400)

    openai_body = anthropic_to_openai(body)
    streaming = bool(body.get("stream"))

    async with ClientSession() as session:
        try:
            upstream = await _post_upstream(session, "/v1/chat/completions", openai_body)
        except OSError as e:
            return web.json_response({"error": {"type": "api_error",
                                                "message": f"upstream unreachable: {e}"}}, status=502)
        if upstream.status != 200:
            detail = await upstream.text()
            return web.json_response({"error": {"type": "api_error",
                                                "message": detail[:2000]}}, status=upstream.status)

        if not streaming:
            resp = await upstream.json()
            return web.json_response(openai_to_anthropic(resp))

        # Streaming: translate upstream SSE to Anthropic SSE.
        response = web.StreamResponse(
            status=200,
            headers={"Content-Type": "text/event-stream",
                     "Cache-Control": "no-cache", "Connection": "keep-alive"},
        )
        await response.prepare(request)
        translator = StreamTranslator(body.get("model", "unknown"))
        try:
            async for obj in _sse_lines(upstream.content.iter_any()):
                for ev in translator.feed(obj):
                    await response.write(
                        f"event: {ev['event']}\ndata: {json.dumps(ev['data'])}\n\n".encode())
            for ev in translator.finish():
                await response.write(
                    f"event: {ev['event']}\ndata: {json.dumps(ev['data'])}\n\n".encode())
        except (ConnectionResetError, asyncio.CancelledError):
            pass  # client hangup mid-stream is normal
        await response.write_eof()
        return response


async def passthrough_handler(request):
    """Raw reverse-proxy for the remaining /v1/* paths (chat/completions,
    models, tokenize...). Lets a single public port serve both API dialects
    in platform tunnel mode."""
    if not _authorized(request):
        return web.json_response({"error": {"type": "authentication_error",
                                            "message": "invalid x-api-key"}}, status=401)
    tail = request.match_info["tail"]
    body = await request.read()
    if UPSTREAM_MODEL and request.method == "POST":
        try:
            j = json.loads(body or b"{}")
            if isinstance(j, dict) and "model" in j:
                j["model"] = UPSTREAM_MODEL
                body = json.dumps(j).encode()
        except Exception:
            pass  # non-JSON or opaque bodies pass through untouched
    async with ClientSession() as session:
        try:
            upstream = await session.request(
                request.method, f"{UPSTREAM}/v1/{tail}",
                data=body,
                params=dict(request.query),
                headers={"Content-Type": request.headers.get(
                    "Content-Type", "application/json")},
                timeout=ClientTimeout(total=None, sock_read=600))
        except OSError as e:
            return web.json_response({"error": {"type": "api_error",
                                                "message": f"upstream unreachable: {e}"}}, status=502)
        response = web.StreamResponse(
            status=upstream.status,
            headers={"Content-Type": upstream.headers.get(
                "Content-Type", "application/json")})
        await response.prepare(request)
        try:
            async for chunk in upstream.content.iter_any():
                await response.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        await response.write_eof()
        return response


async def count_tokens_handler(request):
    """Rough token estimate — good enough for budget checks by SDK clients."""
    body = await request.json()
    openai_body = anthropic_to_openai(body)
    n = 0
    for m in openai_body["messages"]:
        c = m["content"]
        text = c if isinstance(c, str) else " ".join(
            p.get("text", "") for p in c if p.get("type") == "text")
        n += len(text)
    return web.json_response({"input_tokens": max(1, n // 3)})


async def health_handler(_):
    ok = False
    try:
        async with ClientSession() as session:
            async with session.get(UPSTREAM + "/health",
                                   timeout=ClientTimeout(total=5)) as r:
                ok = r.status == 200
    except (OSError, asyncio.TimeoutError):
        pass
    return web.json_response({"ok": ok, "upstream": UPSTREAM})


def build_app():
    app = web.Application(client_max_size=64 * 1024 * 1024)
    # path-tolerant aliases: clients disagree on the prefix (SDK/Claude Code
    # append /v1/messages; some desktop shells append /messages; a base_url
    # ending in /v1 yields /v1/v1/messages). Accept every variant.
    for p in ("/v1/messages", "/messages", "/v1/v1/messages"):
        app.router.add_post(p, messages_handler)
    for p in ("/v1/messages/count_tokens", "/messages/count_tokens",
              "/v1/v1/messages/count_tokens"):
        app.router.add_post(p, count_tokens_handler)
    app.router.add_get("/health", health_handler)
    app.router.add_route("*", "/v1/{tail:.*}", passthrough_handler)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)
