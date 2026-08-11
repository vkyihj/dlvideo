#!/usr/bin/env python3
"""
dl.py - m3u8 + 直链 通用下载工具 (整合版)

功能:
  - 交互式: 必须输入链接 + Cookie 后才开始下载
  - 参数透传: m3u8 链接自带的 token/sign 自动附加到分片/密钥请求
  - TLS 伪装: 优先用 curl_cffi 模拟 Chrome 指纹 (解决 RemoteDisconnected)
  - 自动 Referer: 默认同源, 可手动指定播放页
  - Cookie 全局生效: m3u8 解析 / 密钥 / 每个分片都携带

可选环境变量 (交互输入留空时兜底):
  DL_COOKIE=xxx  DL_REFERER=https://xxx
"""

import os
import sys
import time
import m3u8
import subprocess
from urllib.parse import urljoin, urlparse
from threading import Thread, Lock
from queue import Queue

# ====== HTTP 客户端: 优先 curl_cffi (浏览器 TLS 指纹), 降级 requests ======
try:
    from curl_cffi import requests as http_client
    CURL_CFFI = True
    print("[*] 已启用 curl_cffi (浏览器 TLS 指纹伪装)")
except ImportError:
    import requests as http_client
    CURL_CFFI = False
    print("[!] 未安装 curl_cffi, 使用 requests (遇 RemoteDisconnected 请: pip install curl_cffi)")

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36',
    'Accept': '*/*',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Connection': 'keep-alive',
}

# 交互输入的全局会话信息
SESSION_COOKIE = ''
SESSION_REFERER = ''


def build_headers(url):
    """生成请求头: Cookie 用交互输入值, Referer 默认同源"""
    headers = dict(HEADERS)
    referer = SESSION_REFERER or os.environ.get('DL_REFERER', '').strip()
    if not referer:
        parsed = urlparse(url)
        referer = f"{parsed.scheme}://{parsed.netloc}/"
    headers['Referer'] = referer
    cookie = SESSION_COOKIE or os.environ.get('DL_COOKIE', '').strip()
    if cookie:
        headers['Cookie'] = cookie
    return headers


def http_get(url, retries=3, timeout=30, **kwargs):
    """带完整请求头的 GET, 失败自动重试 (curl_cffi 伪装 Chrome)"""
    headers = kwargs.pop('headers', None) or build_headers(url)
    last_err = None
    for attempt in range(retries):
        try:
            if CURL_CFFI:
                resp = http_client.get(url, headers=headers, timeout=timeout,
                                       impersonate="chrome", **kwargs)
            else:
                resp = http_client.get(url, headers=headers, timeout=timeout, **kwargs)
            resp.raise_for_status()
            return resp
        except Exception as e:
            last_err = e
            print(f"[!] 请求失败 ({attempt+1}/{retries}): {e}")
            time.sleep(2)
    raise last_err


def attach_query(url, query):
    """把 m3u8 链接的签名参数拼到分片/密钥 URL 上 (参数透传)"""
    if not query:
        return url
    sep = '&' if '?' in url else '?'
    return f"{url}{sep}{query}"


def is_m3u8_url(url):
    """判断链接是否是 m3u8"""
    if url.lower().endswith('.m3u8'):
        return True
    try:
        if CURL_CFFI:
            resp = http_client.head(url, headers=build_headers(url), timeout=5,
                                    allow_redirects=True, impersonate="chrome")
        else:
            resp = http_client.head(url, headers=build_headers(url), timeout=5,
                                    allow_redirects=True)
        ct = resp.headers.get('Content-Type', '')
        if 'mpegurl' in ct or 'm3u8' in ct:
            return True
    except Exception:
        try:
            resp = http_get(url, retries=1, timeout=5, stream=True)
            ct = resp.headers.get('Content-Type', '')
            if 'mpegurl' in ct or 'm3u8' in ct:
                return True
        except Exception:
            pass
    return False


def extract_filename_from_url(url):
    """从 URL 提取文件名"""
    parsed = urlparse(url)
    path = parsed.path
    filename = os.path.basename(path)
    if not filename or filename == '':
        filename = f"download_{int(time.time())}"
    filename = filename.split('?')[0].split('#')[0]
    if '.' not in filename:
        filename += '.mp4'
    return filename


# ====== 交互输入 ======

def input_url():
    """输入链接 (必填, 校验格式)"""
    while True:
        url = input("> ").strip()
        if not url:
            print("[!] 链接不能为空")
            continue
        if url.startswith(('http://', 'https://')):
            return url
        print("[!] 链接必须以 http:// 或 https:// 开头")


def input_cookie():
    """输入 Cookie (必填; 留空需确认跳过)"""
    default = os.environ.get('DL_COOKIE', '').strip()
    while True:
        if default:
            hint = " (直接回车使用默认值)"
        else:
            hint = " (必填; 确实没有可输入 none 跳过)"
        cookie = input(f"Cookie{hint}\n> ").strip()
        if cookie:
            return '' if cookie.lower() == 'none' else cookie
        if default:
            return default
        choice = input("[!] 未输入 Cookie, 确定不使用 Cookie 继续? (y/N): ").strip().lower()
        if choice in ('y', 'yes'):
            return ''


def input_referer():
    """输入 Referer (可选, 回车默认同源)"""
    default = os.environ.get('DL_REFERER', '').strip()
    if default:
        hint = f" (回车使用默认: {default})"
    else:
        hint = " (回车默认链接同源)"
    referer = input(f"Referer 防盗链来源页{hint}\n> ").strip()
    return referer or default


def mask_cookie(cookie):
    """Cookie 脱敏显示"""
    if not cookie:
        return '(无)'
    if len(cookie) <= 24:
        return cookie[:8] + '***'
    return cookie[:24] + '...'


# ====== 下载流程 ======

def download_direct(url, output_file):
    """下载直链文件, 带进度条"""
    print(f"[*] 检测到直链, 直接下载...")
    print(f"[*] 输出: {output_file}")

    try:
        if CURL_CFFI:
            resp = http_client.get(url, headers=build_headers(url), stream=True,
                                   timeout=30, impersonate="chrome")
        else:
            resp = http_client.get(url, headers=build_headers(url), stream=True, timeout=30)
        resp.raise_for_status()

        total_size = int(resp.headers.get('content-length', 0))
        if total_size:
            print(f"[*] 文件大小: {total_size / 1024 / 1024:.1f} MB")

        downloaded = 0
        chunk_size = 8192 * 1024  # 8MB chunks

        with open(output_file, 'wb') as f:
            for chunk in resp.iter_content(chunk_size=chunk_size):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size:
                        pct = int(downloaded / total_size * 100)
                        print(f"\r[↓] 下载中: {downloaded / 1024 / 1024:.1f}MB / {total_size / 1024 / 1024:.1f}MB [{pct}%]", end='', flush=True)
                    else:
                        print(f"\r[↓] 下载中: {downloaded / 1024 / 1024:.1f}MB", end='', flush=True)

        print()
        print(f"[✓] 下载完成: {output_file}")
        return True

    except Exception as e:
        print(f"[!] 下载失败: {e}")
        return False


def parse_m3u8_url(m3u8_url):
    """解析 m3u8, 并提取签名参数用于透传"""
    resp = http_get(m3u8_url)
    obj = m3u8.loads(resp.text, uri=m3u8_url)

    # 外层 m3u8 链接自带的签名参数 (token/sign/expires 等)
    extra_query = urlparse(m3u8_url).query

    if obj.is_variant:
        print(f"[*] 检测到多级码率, 共 {len(obj.playlists)} 个备选")
        best = sorted(obj.playlists, key=lambda p: p.stream_info.bandwidth, reverse=True)[0]
        print(f"[*] 选取最高码率: {best.stream_info.bandwidth}bps")
        best_url = urljoin(m3u8_url, best.uri)
        # 子 m3u8 若有自己的参数, 一并合并透传
        sub_query = urlparse(best_url).query
        if sub_query:
            extra_query = '&'.join([q for q in (extra_query, sub_query) if q])
        resp2 = http_get(best_url)
        obj = m3u8.loads(resp2.text, uri=best_url)

    base_url = obj.base_uri or (m3u8_url[:m3u8_url.rfind('/') + 1])
    segments = obj.segments
    key_info = None
    if obj.keys and obj.keys[0]:
        key = obj.keys[0]
        if key.method == 'AES-128':
            key_uri = key.uri if key.uri.startswith('http') else urljoin(base_url, key.uri)
            iv = key.iv if key.iv else None
            key_info = {'uri': key_uri, 'iv': iv}
    return segments, base_url, key_info, extra_query


def download_key(key_info, extra_query=''):
    if not key_info:
        return None
    resp = http_get(attach_query(key_info['uri'], extra_query), timeout=10)
    return resp.content


def download_segment(seg_url, seg_path, key_data, iv):
    if os.path.exists(seg_path) and os.path.getsize(seg_path) > 0:
        return
    resp = http_get(seg_url, timeout=30)
    data = resp.content
    if key_data and iv:
        from Crypto.Cipher import AES
        cipher = AES.new(key_data, AES.MODE_CBC, iv=iv)
        data = cipher.decrypt(data)
    os.makedirs(os.path.dirname(seg_path), exist_ok=True)
    with open(seg_path, 'wb') as f:
        f.write(data)


def download_ts_parallel(segments, base_url, key_data, iv, output_dir, threads=8, extra_query=''):
    q = Queue()
    for i, seg in enumerate(segments):
        q.put((i, seg))
    lock = Lock()
    total = len(segments)
    completed = [0]

    def worker():
        while not q.empty():
            try:
                idx, seg = q.get_nowait()
            except:
                break
            seg_uri = seg.uri if seg.uri.startswith('http') else urljoin(base_url, seg.uri)
            seg_uri = attach_query(seg_uri, extra_query)   # ← 参数透传
            seg_name = f"{idx:05d}.ts"
            seg_path = os.path.join(output_dir, seg_name)
            try:
                download_segment(seg_uri, seg_path, key_data, iv)
                with lock:
                    completed[0] += 1
                    pct = int(completed[0] / total * 100)
                    print(f"\r[↓] 下载中: {completed[0]}/{total} [{pct}%]", end='', flush=True)
            except Exception as e:
                print(f"\n[!] 分片 {idx} 失败: {e}")
            finally:
                q.task_done()

    thread_list = []
    for _ in range(min(threads, total)):
        t = Thread(target=worker)
        t.start()
        thread_list.append(t)
    for t in thread_list:
        t.join()
    print()


def merge_to_mp4(output_dir, output_file):
    output_dir = os.path.abspath(output_dir)
    output_file = os.path.abspath(output_file)
    ts_list = sorted([f for f in os.listdir(output_dir) if f.endswith('.ts')])
    if not ts_list:
        print("[!] 没有找到 ts 分片")
        return False
    print(f"[*] 找到 {len(ts_list)} 个 ts 分片, 准备合并...")
    total_size = 0
    for ts in ts_list:
        fpath = os.path.join(output_dir, ts)
        size = os.path.getsize(fpath)
        total_size += size
        if size == 0:
            print(f"[!] 空文件: {ts}")
            return False
    print(f"[*] 总分片大小: {total_size / 1024 / 1024:.1f} MB")
    merged_ts = os.path.join(output_dir, 'merged.ts')
    print(f"[*] 正在 cat 合并 ts 文件...")
    try:
        with open(merged_ts, 'wb') as out:
            for ts in ts_list:
                fpath = os.path.join(output_dir, ts)
                with open(fpath, 'rb') as f:
                    while True:
                        chunk = f.read(8192 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
        merged_size = os.path.getsize(merged_ts)
        print(f"[✓] cat 完成: {merged_size / 1024 / 1024:.1f} MB")
    except Exception as e:
        print(f"[!] cat 合并失败: {e}")
        return False
    print(f"[*] 正在 ffmpeg 转码为 mp4...")
    cmd = [
        'ffmpeg', '-y',
        '-fflags', '+genpts+igndts',
        '-i', merged_ts,
        '-c', 'copy',
        '-bsf:a', 'aac_adtstoasc',
        output_file
    ]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=3600)
        lines = result.stderr.strip().split('\n')
        info_lines = [l for l in lines if 'frame=' in l or 'video:' in l or 'audio:' in l or 'muxing' in l]
        for l in info_lines:
            print(f"    {l.strip()}")
        print(f"[✓] 合并完成: {output_file}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"[!] FFmpeg 失败, 错误输出:")
        error_lines = e.stderr.strip().split('\n')[-20:]
        for l in error_lines:
            print(f"    {l}")
        print(f"\n[*] 你可以手动完成合并:")
        print(f"    ffmpeg -fflags +genpts+igndts -i {merged_ts} -c copy -bsf:a aac_adtstoasc {output_file}")
        return False
    except subprocess.TimeoutExpired:
        print("[!] FFmpeg 超时")
        return False
    except FileNotFoundError:
        print("[!] 找不到 ffmpeg, 请先安装: pkg install ffmpeg -y")
        return False


def download_m3u8(m3u8_url, output_name):
    """m3u8完整下载流程"""
    work_dir = os.path.abspath(f"./dl_{int(time.time())}")
    os.makedirs(work_dir, exist_ok=True)

    print(f"[*] 工作目录: {work_dir}")
    print(f"[*] 解析: {m3u8_url}")

    try:
        segments, base_url, key_info, extra_query = parse_m3u8_url(m3u8_url)
    except Exception as e:
        print(f"[!] 解析 m3u8 失败: {e}")
        return False

    print(f"[*] 共 {len(segments)} 个 ts 分片")
    if extra_query:
        print(f"[*] 检测到链接带签名参数, 将自动透传到分片/密钥请求")

    key_data = None
    iv = None
    if key_info:
        print(f"[*] 检测到 AES-128 加密, 下载密钥...")
        try:
            key_data = download_key(key_info, extra_query)
            if key_info['iv']:
                iv_hex = key_info['iv'].replace('0x', '')
                iv = bytes.fromhex(iv_hex)
            else:
                iv = b'\x00' * 16
            print(f"[✓] 密钥已获取 ({len(key_data)} bytes)")
        except Exception as e:
            print(f"[!] 密钥下载失败: {e}")

    ts_dir = os.path.join(work_dir, 'ts')
    os.makedirs(ts_dir, exist_ok=True)
    print(f"[*] 分片保存到: {ts_dir}")
    print(f"[*] 开始下载分片...")
    download_ts_parallel(segments, base_url, key_data, iv, ts_dir, threads=8, extra_query=extra_query)
    print(f"[*] 合并为 MP4...")
    if merge_to_mp4(ts_dir, output_name):
        import shutil
        shutil.rmtree(work_dir, ignore_errors=True)
        print(f"[✓] 全部搞定: {output_name}")
        return True
    else:
        print(f"[!] 合并失败, 临时文件保留在: {work_dir}")
        return False


def main():
    global SESSION_COOKIE, SESSION_REFERER

    print("=" * 50)
    print("  dl.py - 通用下载工具 (m3u8 + 直链)")
    print("  交互版: 输入链接 + Cookie 后自动下载")
    print("=" * 50)

    print("\n[1/4] 请输入视频链接 (http/https):")
    url = input_url()

    print("\n[2/4] 请输入 Cookie (浏览器 F12 → Network → 请求头里复制):")
    SESSION_COOKIE = input_cookie()

    print("\n[3/4] 请输入 Referer 防盗链来源页 (可选):")
    SESSION_REFERER = input_referer()

    default_name = extract_filename_from_url(url)
    print(f"\n[4/4] 输出文件名 (回车默认: {default_name}):")
    output_name = input("> ").strip() or default_name
    if '.' not in output_name:
        output_name += '.mp4'

    print("\n" + "=" * 50)
    print("[*] 确认信息:")
    print(f"    链接   : {url}")
    print(f"    Cookie : {mask_cookie(SESSION_COOKIE)}")
    print(f"    Referer: {SESSION_REFERER or '(同源默认)'}")
    print(f"    输出   : {output_name}")
    print("=" * 50)

    confirm = input("\n开始下载? (回车开始 / n 退出): ").strip().lower()
    if confirm in ('n', 'no'):
        print("[*] 已取消")
        sys.exit(0)

    print()
    if is_m3u8_url(url):
        download_m3u8(url, output_name)
    else:
        download_direct(url, output_name)


if __name__ == '__main__':
    main()
