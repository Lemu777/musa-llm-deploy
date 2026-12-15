import asyncio
import importlib.util
import json
import pathlib

import pytest
from aiohttp import ClientSession, web

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "claude_proxy", HERE.parent / "scripts" / "remote" / "claude_proxy.py")
proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proxy)


# ---------------------------------------------------------------------------
# pure translation functions
# ---------------------------------------------------------------------------

def test_anthropic_to_openai_basics():
    body = {
        "model": "m", "max_tokens": 99, "temperature": 0.7, "top_p": 0.9,
        "system": "be brief", "stop_sequences": ["END"], "stream": True,
        "messages": [{"role": "user", "content": "hi"},
                     {"role": "assistant", "content": [{"type": "text", "text": "yo"}]}],
    }
    out, sys_text = None, None
    out = proxy.anthropic_to_openai(body)
    sys_text = out["messages"][0]
    assert sys_text == {"role": "system", "content": "be brief"}
    assert out["stop"] == ["END"] and out["stream"] is True
    assert out["temperature"] == 0.7 and out["max_tokens"] == 99
    assert out["messages"][1]["content"] == [{"type": "text", "text": "hi"}]
    assert out["messages"][2]["content"][0]["text"] == "yo"


def test_anthropic_to_openai_image_and_system_blocks():
    body = {
        "system": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "look"},
            {"type": "image", "source": {"type": "base64",
                                         "media_type": "image/png", "data": "AAA"}}]}],
    }
    out = proxy.anthropic_to_openai(body)
    assert out["messages"][0]["content"] == "a\nb"
    img = out["messages"][1]["content"][1]
    assert img["image_url"]["url"].startswith("data:image/png;base64,AAA")


def test_openai_to_anthropic():
    resp = {"id": "chatcmpl-9", "model": "m",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 6}}
    out = proxy.openai_to_anthropic(resp)
    assert out["content"] == [{"type": "text", "text": "answer"}]
    assert out["stop_reason"] == "max_tokens"
    assert out["usage"] == {"input_tokens": 5, "output_tokens": 6}
    assert out["id"].startswith("msg_")


def test_openai_to_anthropic_content_parts():
    resp = {"id": "x", "model": "m",
            "choices": [{"message": {"content": [{"type": "text", "text": "p1"},
                                                 {"type": "text", "text": "p2"}]},
                         "finish_reason": "stop"}],
            "usage": {}}
    out = proxy.openai_to_anthropic(resp)
    assert [b["text"] for b in out["content"]] == ["p1", "p2"]


def test_stream_translator_event_order():
    t = proxy.StreamTranslator("m")
    evs = []
    evs += t.feed({"choices": [{"delta": {"content": "po"}}],
                   "usage": {"prompt_tokens": 3}})
    evs += t.feed({"choices": [{"delta": {"content": "ng"}}]})
    evs += t.feed({"choices": [{"delta": {}, "finish_reason": "stop"}],
                   "usage": {"completion_tokens": 2}})
    evs += t.finish()
    names = [e["event"] for e in evs]
    assert names == ["message_start", "content_block_start",
                     "content_block_delta", "content_block_delta",
                     "content_block_stop", "message_delta", "message_stop"]
    text = "".join(e["data"]["delta"]["text"] for e in evs
                   if e["event"] == "content_block_delta")
    assert text == "pong"
    assert evs[-2]["data"]["delta"]["stop_reason"] == "end_turn"
    assert evs[-2]["data"]["usage"]["output_tokens"] == 2


def test_stream_translator_empty_completion():
    t = proxy.StreamTranslator("m")
    evs = t.finish()
    assert [e["event"] for e in evs] == ["message_start", "message_delta", "message_stop"]


# ---------------------------------------------------------------------------
# end-to-end against a fake upstream
# ---------------------------------------------------------------------------

async def _fake_chat(req):
    body = await req.json()
    proxy._last_seen_model = body.get("model")
    if body.get("stream"):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        for obj in ({"choices": [{"delta": {"content": "po"}}]},
                    {"choices": [{"delta": {"content": "ng"}}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 3, "completion_tokens": 2}}):
            await resp.write(f"data: {json.dumps(obj)}\n\n".encode())
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
        return resp
    return web.json_response({
        "id": "chatcmpl-1", "model": "m",
        "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


import socket


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", _free_port())
    await site.start()
    return runner, site._port


async def _setup(auth=False):
    proxy._last_seen_model = None
    up_app = web.Application()
    up_app.router.add_post("/v1/chat/completions", _fake_chat)
    up_runner, up_port = await _start(up_app)
    proxy.UPSTREAM = f"http://127.0.0.1:{up_port}"
    proxy.PROXY_KEY = "k" if auth else ""
    pr_runner, pr_port = await _start(proxy.build_app())
    return up_runner, pr_runner, pr_port


def _run(coro):
    return asyncio.run(coro)


def test_nonstream_messages_end_to_end():
    async def go():
        ups, prs, port = await _setup()
        try:
            async with ClientSession() as s:
                r = await s.post(f"http://127.0.0.1:{port}/v1/messages",
                                 json={"model": "m", "max_tokens": 10,
                                       "messages": [{"role": "user", "content": "hi"}]})
                out = await r.json()
                assert r.status == 200
                assert out["content"][0]["text"] == "pong"
                assert out["stop_reason"] == "end_turn"
                assert out["usage"]["output_tokens"] == 1
        finally:
            await ups.cleanup(); await prs.cleanup()
    _run(go())


def test_passthrough_chat_completions_end_to_end():
    async def go():
        ups, prs, port = await _setup()
        try:
            async with ClientSession() as s:
                r = await s.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                 json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
                out = await r.json()
                assert r.status == 200 and out["id"] == "chatcmpl-1"
                assert out["choices"][0]["message"]["content"] == "pong"
        finally:
            await ups.cleanup(); await prs.cleanup()
    _run(go())


def test_streaming_messages_end_to_end():
    async def go():
        ups, prs, port = await _setup()
        try:
            async with ClientSession() as s:
                r = await s.post(f"http://127.0.0.1:{port}/v1/messages",
                                 json={"model": "m", "max_tokens": 10, "stream": True,
                                       "messages": [{"role": "user", "content": "hi"}]})
                assert r.status == 200
                names, text = [], ""
                async for line in r.content:
                    line = line.strip()
                    if line.startswith(b"event:"):
                        names.append(line.decode().split(": ", 1)[1])
                    elif line.startswith(b"data:") and b"text_delta" in line:
                        text += json.loads(line[5:])["delta"]["text"]
                assert names[:3] == ["message_start", "content_block_start", "content_block_delta"]
                assert names[-2:] == ["message_delta", "message_stop"]
                assert text == "pong"
        finally:
            await ups.cleanup(); await prs.cleanup()
    _run(go())


def test_auth_gate():
    async def go():
        ups, prs, port = await _setup(auth=True)
        try:
            async with ClientSession() as s:
                r0 = await s.post(f"http://127.0.0.1:{port}/v1/messages", json={})
                assert r0.status == 401
                r1 = await s.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                  json={"model": "m", "messages": []})
                assert r1.status == 401
                r2 = await s.post(f"http://127.0.0.1:{port}/v1/messages",
                                  json={"model": "m", "max_tokens": 5,
                                        "messages": [{"role": "user", "content": "hi"}]},
                                  headers={"x-api-key": "k"})
                assert r2.status == 200
        finally:
            await ups.cleanup(); await prs.cleanup()
    _run(go())


def test_count_tokens():
    async def go():
        ups, prs, port = await _setup()
        try:
            async with ClientSession() as s:
                r = await s.post(f"http://127.0.0.1:{port}/v1/messages/count_tokens",
                                 json={"model": "m", "max_tokens": 1,
                                       "messages": [{"role": "user", "content": "hello world"}]})
                out = await r.json()
                assert r.status == 200 and out["input_tokens"] >= 1
        finally:
            await ups.cleanup(); await prs.cleanup()
    _run(go())


# ---------------------------------------------------------------------------
# model alias rewrite (UPSTREAM_MODEL)
# ---------------------------------------------------------------------------

def test_model_alias_pure_translation():
    old = proxy.UPSTREAM_MODEL
    proxy.UPSTREAM_MODEL = "qwen4u"
    try:
        out = proxy.anthropic_to_openai(
            {"model": "claude-3-5-sonnet", "max_tokens": 5,
             "messages": [{"role": "user", "content": "hi"}]})
        assert out["model"] == "qwen4u"
        proxy.UPSTREAM_MODEL = ""
        out2 = proxy.anthropic_to_openai(
            {"model": "keep", "max_tokens": 5,
             "messages": [{"role": "user", "content": "hi"}]})
        assert out2["model"] == "keep"
    finally:
        proxy.UPSTREAM_MODEL = old


def test_model_alias_passthrough_end_to_end():
    async def go():
        ups, prs, port = await _setup()
        old = proxy.UPSTREAM_MODEL
        proxy.UPSTREAM_MODEL = "qwen4u"
        try:
            async with ClientSession() as s:
                r = await s.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                 json={"model": "anything-at-all",
                                       "messages": [{"role": "user", "content": "hi"}]})
                assert r.status == 200
                assert proxy._last_seen_model == "qwen4u"
        finally:
            proxy.UPSTREAM_MODEL = old
            await ups.cleanup(); await prs.cleanup()
    _run(go())
