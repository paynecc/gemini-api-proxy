# Gemini API Vercel 代理（Python）

通过 Vercel Serverless Functions 部署 Python 代理，实现国内无障碍调用 Google Gemini API。

## 项目结构

```
Gemini API/
├── api/
│   └── index.py          # 代理主函数（Flask + requests）
├── requirements.txt      # Python 依赖（flask, requests）
├── vercel.json           # Vercel 路由配置
├── .env.example          # 环境变量示例
└── README.md             # 本文件
```

## 工作原理

```
客户端(国内) → Vercel 边缘节点 → Google Gemini API
```

所有发往 `https://你的域名.vercel.app/api/*` 的请求被透明转发到 `https://generativelanguage.googleapis.com/*`。

## 已部署实例

- **生产地址**: https://gemini-api-proxy-theta-black.vercel.app
- **Vercel 项目**: paynecc/gemini-api-proxy

## 认证方式（重要）

Google 从 2026 年 6 月起全面切换为 **AQ. 格式的身份验证密钥**，此类密钥**必须通过 `x-goog-api-key` 请求头传递**，不支持 `?key=` 查询参数方式。

本代理已自动将环境变量中的 `GEMINI_API_KEY` 注入到 `x-goog-api-key` 请求头中，客户端无需额外处理。

## 可用模型

| 模型名 | 说明 | Vercel Hobby 兼容性 |
|--------|------|---------------------|
| `gemini-3.7-flash` | 最新最强 Flash 模型 | ⚠️ 响应慢，可能超时 |
| `gemini-3.6-flash` | 上一代 Flash，平衡速度与能力 | ✅ 正常 |
| `gemini-3.5-flash` | 旧版 Flash，高吞吐基础性能 | ✅ 正常 |
| `gemini-3.5-flash-lite` | 轻量高效，成本敏感 | ✅ 正常 |
| `gemini-3.1-flash-lite` | 轻量模型 | ✅ 正常 |

> **注意**: `gemini-2.5-flash` 已对新用户停用。

## API 接口

### 1. 列出模型（GET）

```bash
curl "https://gemini-api-proxy-theta-black.vercel.app/api/v1beta/models"
```

### 2. 文本生成 - 旧版 generateContent（POST）

```bash
curl -X POST "https://gemini-api-proxy-theta-black.vercel.app/api/v1beta/models/gemini-3.6-flash:generateContent" \
  -H "Content-Type: application/json" \
  -d '{"contents": [{"parts": [{"text": "你好"}]}]}'
```

### 3. 文本生成 - 新版 Interactions API（POST，推荐）

```bash
curl -X POST "https://gemini-api-proxy-theta-black.vercel.app/api/v1beta/interactions" \
  -H "Content-Type: application/json" \
  -d '{"model": "gemini-3.6-flash", "input": "你好，请用中文自我介绍"}'
```

### 4. 流式生成（SSE）

```bash
curl -X POST "https://gemini-api-proxy-theta-black.vercel.app/api/v1beta/models/gemini-3.6-flash:streamGenerateContent?alt=sse" \
  -H "Content-Type: application/json" \
  -d '{"contents": [{"parts": [{"text": "写一首诗"}]}]}'
```

### 5. Python 调用示例

```python
import urllib.request, json

BASE = "https://gemini-api-proxy-theta-black.vercel.app/api"

# 旧版 generateContent
data = json.dumps({"contents": [{"parts": [{"text": "你好"}]}]}).encode()
req = urllib.request.Request(
    f"{BASE}/v1beta/models/gemini-3.6-flash:generateContent",
    data=data, headers={"Content-Type": "application/json"}, method="POST"
)
with urllib.request.urlopen(req, timeout=15) as resp:
    print(json.loads(resp.read()))

# 新版 Interactions API
data = json.dumps({"model": "gemini-3.6-flash", "input": "你好"}).encode()
req = urllib.request.Request(
    f"{BASE}/v1beta/interactions",
    data=data, headers={"Content-Type": "application/json"}, method="POST"
)
with urllib.request.urlopen(req, timeout=15) as resp:
    print(json.loads(resp.read()))
```

## 部署步骤（从零开始）

### 1. 安装 Vercel CLI

```bash
npm install -g vercel
vercel login
```

### 2. 部署

```bash
cd "E:\个人文件\Gemini API"
vercel deploy --prod --yes
```

### 3. 配置 API Key

```bash
# 删除旧 key（如有）
echo y | vercel env rm GEMINI_API_KEY production
# 添加新 key
echo "你的AQ.开头的Key" | vercel env add GEMINI_API_KEY production
# 重新部署使环境变量生效
vercel deploy --prod --yes --force
```

### 4. 验证

```bash
curl "https://你的域名.vercel.app/"
# 应返回: {"api_key_configured":true,"service":"gemini-api-proxy","status":"ok"}
```

## Vercel Hobby 计划限制

- **函数执行超时**: 10 秒（`gemini-3.7-flash` 可能超时，建议用 3.6/3.5）
- **月带宽**: 100GB
- **月函数调用**: 1000 次
- 如需更长超时，升级 Pro 计划（60秒+）

## 安全建议

- API Key 通过 Vercel 环境变量注入，不硬编码在代码中
- 代理已开启 CORS，前端可直接调用
- 如需限制访问来源，可在代码中添加 Referer / Origin 校验

## 本地调试

```bash
cd "E:\个人文件\Gemini API"
pip install flask requests
python -c "from api.index import app; app.run(port=3000, debug=True)"
# 访问 http://localhost:3000/api/v1beta/models
```
