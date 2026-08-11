# M3U8 / 直链 通用下载工具（交互版）

交互式命令行下载工具：运行后**必须输入链接 + Cookie** 才会开始下载，自动识别 M3U8 分片流与文件直链，内置完整的防盗链处理方案。

## ✨ 功能特性

- **交互式流程**：运行后依次输入 链接 → Cookie → Referer（可选）→ 输出文件名，确认后自动下载
- **自动识别链接类型**：按 `.m3u8` 扩展名或响应 `Content-Type` 自动区分 m3u8 流 / 文件直链
- **Cookie 全局生效**：交互输入的 Cookie 注入到 m3u8 解析、密钥、**每一个分片**、直链的所有请求
- **Referer 防盗链**：默认自动使用链接同源地址，也可手动指定播放页
- **签名参数透传**：m3u8 链接自带的 `token/sign/expires` 参数自动附加到分片与密钥请求，解决"分片 403"
- **TLS 指纹伪装**：优先使用 `curl_cffi` 模拟 Chrome 指纹，解决服务器主动断连（`RemoteDisconnected`）；未安装时自动降级 `requests`
- **完整 m3u8 流程**：多级码率自动选最高、AES-128 解密、多线程并发下载分片、ffmpeg 无损合并为 MP4
- **失败重试**：请求失败自动重试 3 次

## 📦 安装

```bash
# Python 依赖
pip install m3u8 requests pycryptodome curl_cffi

# Termux 需要 ffmpeg 用于合并
pkg install ffmpeg -y
```

> `curl_cffi` 装不上也能运行（自动降级 requests），但会失去 TLS 指纹伪装能力。

## 🚀 使用

```bash
python dlm3u8.py
```

按提示依次输入：

```
[1/4] 请输入视频链接 (http/https):        # 嗅探出的 .m3u8 链接或文件直链
[2/4] 请输入 Cookie:                      # F12 复制; 无则输入 none 跳过
[3/4] 请输入 Referer (可选):              # 回车默认链接同源
[4/4] 输出文件名:                         # 回车自动从链接提取
```

确认信息无误后回车开始下载，m3u8 自动完成 分片下载 → 解密 → 合并。

## ⚙️ 实现要点

| 要点 | 实现方式 |
|---|---|
| m3u8 解析 | 不用 `m3u8.load()`（它不带请求头、易 403），改为 `requests/curl_cffi` 拉取内容后用 `m3u8.loads()` 解析 |
| 请求头统一 | `build_headers()` 生成 UA / Cookie / Referer，注入所有请求 |
| 签名透传 | `attach_query()` 把 m3u8 URL 的 query 参数拼接到分片与密钥 URL |
| TLS 伪装 | `curl_cffi` 的 `impersonate="chrome"` 伪造浏览器指纹，`ImportError` 时降级 requests |
| 并发下载 | `Queue` + 多线程下载分片，锁保护进度显示 |
| 合并 | `cat` 拼接 TS 分片 → `ffmpeg -c copy` 无损转 MP4 |

## ❓ 常见问题

- **HTTP 403 / RemoteDisconnected**：优先安装 `curl_cffi`；确认链接未过期（带 token 的链接有时效）；重新嗅探获取新链接。
- **分片 403**：脚本已自动透传签名参数；仍失败则补充 Cookie（F12 → Network → m3u8 请求头里复制）。
- **32 位设备（armv7l）装不了 curl_cffi**：脚本自动降级 requests，功能不受影响；仍被断连可改用 `httpx[http2]`。

