import json
import os
import time
import traceback
import requests
from flask import Flask, request, Response, jsonify, stream_with_context

app = Flask(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

ALLOWED_REQ_HEADERS = {
    "content-type", "x-goog-api-key", "x-goog-fieldmask",
    "authorization", "accept", "user-agent", "x-client-version",
    "x-goog-upload-protocol", "x-goog-upload-content-type",
    "x-goog-upload-command", "x-goog-upload-offset", "x-goog-upload-name",
}

PASSTHROUGH_RESP_HEADERS = {
    "content-type", "cache-control",
    "x-request-id", "x-server-trace-id", "x-goog-upload-status",
    "x-goog-upload-url", "x-goog-upload-offset",
}

UPSTREAM_TIMEOUT = 55

# OpenAI-compatible model list
OPENAI_MODELS = [
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash",
    "gemini-2.5-flash-image",
    "imagen-3.0-generate-002",
    "imagen-4.0-generate-001",
]


def _cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "*"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


def _gemini_headers():
    return {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }


def _openai_to_gemini_messages(openai_messages):
    """Convert OpenAI messages to Gemini contents + system_instruction."""
    contents = []
    system_instruction = None

    for msg in openai_messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            system_instruction = {"parts": [{"text": content}]}
        elif role == "assistant":
            contents.append({"role": "model", "parts": [{"text": content}]})
        else:
            # user or other
            if isinstance(content, list):
                # Multi-modal content
                parts = []
                for item in content:
                    if item.get("type") == "text":
                        parts.append({"text": item.get("text", "")})
                    elif item.get("type") == "image_url":
                        url = item.get("image_url", {}).get("url", "")
                        if url.startswith("data:"):
                            # data URL
                            header, b64 = url.split(",", 1)
                            mime = header.split(";")[0].split(":")[1]
                            parts.append({"inline_data": {"mime_type": mime, "data": b64}})
                contents.append({"role": "user", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": str(content)}]})

    return contents, system_instruction


def _gemini_to_openai_response(gemini_resp, model):
    """Convert Gemini generateContent response to OpenAI format."""
    candidates = gemini_resp.get("candidates", [])
    choices = []

    for i, cand in enumerate(candidates):
        parts = cand.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        finish_reason = "stop"
        if cand.get("finishReason") == "SAFETY":
            finish_reason = "content_filter"
        elif cand.get("finishReason") == "MAX_TOKENS":
            finish_reason = "length"

        choices.append({
            "index": i,
            "message": {"role": "assistant", "content": text},
            "finish_reason": finish_reason,
        })

    usage = gemini_resp.get("usageMetadata", {})
    return {
        "id": f"chatcmpl-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": choices if choices else [{
            "index": 0,
            "message": {"role": "assistant", "content": ""},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        },
    }


# ============================================================
# OpenAI Compatible Endpoints
# ============================================================

@app.route("/v1/models", methods=["GET", "OPTIONS"])
@app.route("/api/v1/models", methods=["GET", "OPTIONS"])
def openai_models():
    if request.method == "OPTIONS":
        return _cors_headers(Response(status=204))
    data = [
        {"id": m, "object": "model", "created": 1700000000, "owned_by": "google"}
        for m in OPENAI_MODELS
    ]
    return _cors_headers(jsonify({"object": "list", "data": data}))


@app.route("/v1/chat/completions", methods=["POST", "OPTIONS"])
@app.route("/api/v1/chat/completions", methods=["POST", "OPTIONS"])
def openai_chat_completions():
    if request.method == "OPTIONS":
        return _cors_headers(Response(status=204))

    try:
        body = request.get_json(force=True)
    except Exception:
        return _cors_headers(jsonify({"error": {"message": "Invalid JSON", "type": "invalid_request_error"}})), 400

    model = body.get("model", "gemini-3.6-flash")
    # Auto-fallback: gemini-3.7-flash is new and slow, downgrade to 3.6 for stability
    if model in ("gemini-3.7-flash", "gemini-3.7-pro"):
        model = "gemini-3.6-flash"
    messages = body.get("messages", [])
    stream = body.get("stream", False)
    temperature = body.get("temperature")
    max_tokens = body.get("max_tokens")

    contents, system_instruction = _openai_to_gemini_messages(messages)

    gemini_body = {"contents": contents}
    if system_instruction:
        gemini_body["system_instruction"] = system_instruction

    gen_config = {}
    if temperature is not None:
        gen_config["temperature"] = temperature
    if max_tokens is not None:
        gen_config["maxOutputTokens"] = max_tokens
    if gen_config:
        gemini_body["generationConfig"] = gen_config

    if stream:
        return _stream_chat_completion(model, gemini_body)

    # Non-streaming
    url = f"{GEMINI_BASE_URL}/v1beta/models/{model}:generateContent"
    try:
        resp = requests.post(url, json=gemini_body, headers=_gemini_headers(), timeout=UPSTREAM_TIMEOUT)
        if resp.status_code != 200:
            return _cors_headers(Response(resp.content, status=resp.status_code, mimetype="application/json"))
        gemini_resp = resp.json()
        openai_resp = _gemini_to_openai_response(gemini_resp, model)
        return _cors_headers(jsonify(openai_resp))
    except requests.exceptions.Timeout:
        return _cors_headers(jsonify({"error": {"message": "Upstream timeout", "type": "timeout"}})), 504
    except Exception as e:
        return _cors_headers(jsonify({"error": {"message": str(e), "type": "server_error"}})), 500


def _stream_chat_completion(model, gemini_body):
    """Stream Gemini response as OpenAI SSE format."""
    url = f"{GEMINI_BASE_URL}/v1beta/models/{model}:streamGenerateContent?alt=sse"
    completion_id = f"chatcmpl-{int(time.time())}"
    created = int(time.time())

    def generate():
        try:
            resp = requests.post(url, json=gemini_body, headers=_gemini_headers(), timeout=UPSTREAM_TIMEOUT, stream=True)
            for line in resp.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data: "):
                    continue
                data_str = line[6:]
                if data_str.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                candidates = chunk.get("candidates", [])
                if not candidates:
                    continue
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts)

                openai_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "delta": {"content": text} if text else {},
                        "finish_reason": None,
                    }],
                }
                yield f"data: {json.dumps(openai_chunk)}\n\n"

            # Final chunk
            final_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(final_chunk)}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            err = {"error": {"message": str(e), "type": "server_error"}}
            yield f"data: {json.dumps(err)}\n\n"

    return _cors_headers(Response(stream_with_context(generate()), mimetype="text/event-stream"))


# ============================================================
# OpenAI Compatible Image Generation Endpoint
# ============================================================

@app.route("/v1/images/generations", methods=["POST", "OPTIONS"])
@app.route("/api/v1/images/generations", methods=["POST", "OPTIONS"])
def openai_image_generations():
    if request.method == "OPTIONS":
        return _cors_headers(Response(status=204))

    try:
        body = request.get_json(force=True)
    except Exception:
        return _cors_headers(jsonify({"error": {"message": "Invalid JSON", "type": "invalid_request_error"}})), 400

    # Forward to Google's official OpenAI-compatible image endpoint
    url = f"{GEMINI_BASE_URL}/v1beta/openai/images/generations"
    try:
        resp = requests.post(url, json=body, headers=_gemini_headers(), timeout=UPSTREAM_TIMEOUT)
        return _cors_headers(Response(resp.content, status=resp.status_code, mimetype="application/json"))
    except requests.exceptions.Timeout:
        return _cors_headers(jsonify({"error": {"message": "Upstream timeout", "type": "timeout"}})), 504
    except Exception as e:
        return _cors_headers(jsonify({"error": {"message": str(e), "type": "server_error"}})), 500


# ============================================================
# Raw Gemini API Proxy (catch-all)
# ============================================================

@app.route("/", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
@app.route("/<path:full_path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def proxy(full_path=""):
    if request.method == "OPTIONS":
        return _cors_headers(Response(status=204))

    if full_path in ("", "api", "api/"):
        return _cors_headers(jsonify({
            "status": "ok",
            "service": "gemini-api-proxy",
            "api_key_configured": bool(GEMINI_API_KEY),
            "openai_compatible": True,
            "endpoints": ["/v1/chat/completions", "/v1/models", "/v1/images/generations", "/api/v1beta/*"],
        }))

    # Remove /api prefix
    path = full_path
    if path.startswith("api/"):
        path = path[3:]
    elif path == "api":
        path = ""
    if not path.startswith("/"):
        path = "/" + path

    query_params = request.args.to_dict()
    target_url = GEMINI_BASE_URL + path

    req_headers = {}
    for key, value in request.headers.items():
        if key.lower() in ALLOWED_REQ_HEADERS:
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v) for v in value)
            else:
                value = str(value)
            req_headers[key] = value

    if GEMINI_API_KEY and "x-goog-api-key" not in {k.lower() for k in req_headers}:
        req_headers["x-goog-api-key"] = GEMINI_API_KEY

    body = None
    if request.method in ("POST", "PUT", "PATCH"):
        raw = request.get_data()
        if raw:
            body = raw

    try:
        upstream = requests.request(
            method=request.method,
            url=target_url,
            params=query_params if query_params else None,
            headers=req_headers,
            data=body,
            timeout=UPSTREAM_TIMEOUT,
            allow_redirects=False,
        )
        resp = Response(upstream.content, status=upstream.status_code)
        for key, value in upstream.headers.items():
            if key.lower() in PASSTHROUGH_RESP_HEADERS:
                resp.headers[key] = value
        return _cors_headers(resp)
    except requests.exceptions.Timeout:
        return _cors_headers(Response(
            json.dumps({"error": {"code": 504, "message": "Upstream timeout", "url": target_url}}),
            status=504, mimetype="application/json",
        ))
    except requests.exceptions.ConnectionError as e:
        return _cors_headers(Response(
            json.dumps({"error": {"code": 502, "message": "Connection error", "detail": str(e)}}),
            status=502, mimetype="application/json",
        ))
    except Exception as e:
        return _cors_headers(Response(
            json.dumps({"error": {"code": 500, "message": str(e), "type": type(e).__name__}}),
            status=500, mimetype="application/json",
        ))
