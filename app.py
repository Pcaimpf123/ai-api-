# -*- coding: utf-8 -*-
"""
AI 视频/图片生成器
=====================
单文件 Flask 应用：前端 HTML/CSS/JS 全部内嵌在本文件中。
依赖：flask, requests   (pip install flask requests)
运行：python app.py   然后浏览器打开 http://127.0.0.1:5000

======================== 请在下方填写你的配置 ========================
"""

import os
import io
import json
import uuid
import mimetypes
import threading
from datetime import datetime

import requests
from flask import Flask, request, jsonify, send_from_directory, Response

# ============================ 用户配置区 ============================
API_KEY = "sk-OTjutp33CCrBUPE2SAQvL1QIhIlEVAfmzxW99aQi3GFZDRGd"                                   # <-- 在这里填写你的 API Key
VIDEO_API_URL = "https://api.apimart.ai/v1/videos/generations"  # <-- sora-2 视频生成接口
IMAGE_API_URL = "https://api.apimart.ai/v1/images/generations"  # <-- gpt-image-2 图片生成接口
VIDEO_MODEL = "sora-2"
IMAGE_MODEL = "gpt-image-2-official"

# 【测试模式】True = 不请求真实 API，不消耗任何额度，本地生成假视频/假图片
#            用来验证网页交互、上传、下载、历史记录、播放、删除等全流程是否正常。
#            测试通过后改回 False 再正式使用。
TEST_MODE = False

# 【参考图编码方式】
#   "base64" = 把参考图转成 base64 data URI 直接放进请求体（不需要公网可访问地址，方便本地测试）
#   "url"    = 把参考图存到本地并生成一个 URL 传给 API（需要服务器有公网地址，apimart 才能下载到图）
REFERENCE_IMAGE_ENCODING = "base64"

# 【仅预览请求体】True = 不真正调用 apimart 接口，只把要发送的 JSON 打印在终端 + 返回给网页看，
#                 用来确认 base64 / URL 格式拼得对不对，再决定要不要真发（真发才会产生费用）。
#                 注意：这个开关只在 TEST_MODE = False 时才生效。
PREVIEW_ONLY = False
# ====================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")   # 参考图上传目录
OUTPUT_DIR = os.path.join(BASE_DIR, "outputs")   # 生成结果保存目录
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

app = Flask(__name__)
_history_lock = threading.Lock()


# ============================ 工具函数 ============================

def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_history(items):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def append_history(record):
    with _history_lock:
        items = load_history()
        items.insert(0, record)
        save_history(items)


def guess_ext_from_url(url, fallback):
    path = url.split("?")[0]
    _, ext = os.path.splitext(path)
    return ext if ext else fallback


def download_to_file(url, dest_path):
    resp = requests.get(url, stream=True, timeout=600)
    resp.raise_for_status()
    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)


def extract_media_url(data, kind):
    """尽量兼容不同返回结构，提取媒体 url。kind: 'video' or 'image'"""
    if not isinstance(data, dict):
        return None

    # 常见结构 1: {"data":[{"url": "..."}]}
    if isinstance(data.get("data"), list) and data["data"]:
        first = data["data"][0]
        if isinstance(first, dict):
            for key in ("url", "video_url", "image_url"):
                if first.get(key):
                    return first[key]

    # 常见结构 2: 直接给出 url / video_url / image_url
    for key in ("video_url", "image_url", "url"):
        if data.get(key):
            return data[key]

    # 常见结构 3: {"result": {"url": "..."}}
    result = data.get("result")
    if isinstance(result, dict):
        for key in ("url", "video_url", "image_url"):
            if result.get(key):
                return result[key]

    # 常见结构 4: {"output": [...]} 或者 {"output": {"url": ...}}
    output = data.get("output")
    if isinstance(output, dict):
        for key in ("url", "video_url", "image_url"):
            if output.get(key):
                return output[key]
    if isinstance(output, list) and output:
        first = output[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            for key in ("url", "video_url", "image_url"):
                if first.get(key):
                    return first[key]

    return None


def create_fake_video(dest_path, duration, aspect_ratio):
    """测试模式：本地用 ffmpeg 生成一段测试花纹视频，不联网，不花钱"""
    import subprocess
    w, h = (1280, 720) if aspect_ratio == "16:9" else (720, 1280)
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"testsrc2=size={w}x{h}:duration={duration}:rate=24",
        "-pix_fmt", "yuv420p",
        dest_path,
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def create_fake_image(dest_path, size, resolution):
    """测试模式：本地用 PIL 生成一张假图片，不联网，不花钱"""
    from PIL import Image, ImageDraw

    base = {"1k": 1024, "2k": 2048, "4k": 3840}.get(resolution, 1024)
    ratio_map = {"16:9": (16, 9), "9:16": (9, 16), "4:3": (4, 3), "1:1": (1, 1)}
    rw, rh = ratio_map.get(size, (16, 9))
    if rw >= rh:
        w = base
        h = int(base * rh / rw)
    else:
        h = base
        w = int(base * rw / rh)

    img = Image.new("RGB", (w, h), color=(40, 40, 70))
    draw = ImageDraw.Draw(img)
    for i in range(0, w, 40):
        draw.line([(i, 0), (i, h)], fill=(60, 60, 100), width=1)
    draw.text((20, 20), f"TEST IMAGE {w}x{h}", fill=(255, 255, 255))
    img.save(dest_path)


def save_reference_image(file_storage):
    """保存用户上传的参考图（本地留档用），返回本地路径"""
    ext = os.path.splitext(file_storage.filename)[1] or ".png"
    fname = f"ref_{uuid.uuid4().hex}{ext}"
    fpath = os.path.join(UPLOAD_DIR, fname)
    file_storage.save(fpath)
    return fpath


def reference_image_as_public_url(fpath):
    """方式一：把参考图做成 URL 传给 API（需要公网可访问，本地跑通常不满足条件）"""
    fname = os.path.basename(fpath)
    return request.host_url.rstrip("/") + "/uploads/" + fname


def reference_image_as_base64(fpath):
    """方式二：把参考图编码成 base64 data URI，直接内嵌在请求体里传给 API，
    不依赖服务器有没有公网地址，本地也能测试。"""
    import base64
    mime, _ = mimetypes.guess_type(fpath)
    mime = mime or "image/png"
    with open(fpath, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def download_reference_image_from_url(url):
    """从URL下载参考图到本地，返回本地路径"""
    try:
        # 浏览器请求头，先定义headers
        headers = {
            "User-Agent": "Mozilla/5.0 (Android) AppleWebKit/537.36 Chrome Mobile Safari/537.36"
        }
        # 从URL中提取文件名
        filename = os.path.basename(url.split("?")[0])
        if not filename or "." not in filename:
            filename = f"ref_{uuid.uuid4().hex}.png"
        else:
            # 确保有扩展名
            _, ext = os.path.splitext(filename)
            if not ext:
                filename = f"{filename}.png"
        
        fpath = os.path.join(UPLOAD_DIR, filename)
        # headers写在参数里
        resp = requests.get(url, timeout=60, verify=False, headers=headers)
        resp.raise_for_status()
        
        # 检查是否是图片
        content_type = resp.headers.get('content-type', '')
        if not content_type.startswith('image/'):
            raise ValueError(f"URL 返回的不是图片类型: {content_type}")
        
        with open(fpath, "wb") as f:
            f.write(resp.content)
        
        return fpath
    except Exception as e:
        raise Exception(f"下载参考图失败: {e}")

def process_reference_image(image_input):
    """处理参考图，支持两种方式：
    1. 文件上传 (FileStorage 对象)
    2. 图片链接 (URL 字符串)
    返回: (image_urls_list, local_path)
    """
    if not image_input:
        return [], None
    
    fpath = None
    
    # 判断是文件还是URL
    if hasattr(image_input, 'filename') and image_input.filename:
        # 文件上传
        fpath = save_reference_image(image_input)
    elif isinstance(image_input, str) and image_input.strip():
        # URL链接
        url = image_input.strip()
        if url.startswith(('http://', 'https://')):
            fpath = download_reference_image_from_url(url)
        else:
            raise ValueError("请输入有效的图片链接 (http:// 或 https://)")
    else:
        return [], None
    
    # 根据配置生成 image_urls
    if REFERENCE_IMAGE_ENCODING == "base64":
        return [reference_image_as_base64(fpath)], fpath
    else:
        return [reference_image_as_public_url(fpath)], fpath


# ============================ 路由：页面与静态文件 ============================

@app.route("/uploads/<path:filename>")
def serve_upload(filename):
    return send_from_directory(UPLOAD_DIR, filename)


@app.route("/outputs/<path:filename>")
def serve_output(filename):
    return send_from_directory(OUTPUT_DIR, filename)


@app.route("/api/config", methods=["GET"])
def api_config():
    return jsonify({
        "test_mode": TEST_MODE,
        "preview_only": PREVIEW_ONLY,
        "reference_image_encoding": REFERENCE_IMAGE_ENCODING,
    })


def build_preview_payload(payload):
    """把 payload 里过长的 base64 字符串截断，方便在网页/终端里预览，不刷屏"""
    preview = json.loads(json.dumps(payload))  # 深拷贝
    if "image_urls" in preview:
        shown = []
        for item in preview["image_urls"]:
            if isinstance(item, str) and item.startswith("data:") and len(item) > 80:
                shown.append(item[:80] + f"...(base64 已截断，完整长度 {len(item)} 字符)")
            else:
                shown.append(item)
        preview["image_urls"] = shown
    return preview


@app.route("/api/history", methods=["GET"])
def api_history():
    return jsonify(load_history())


@app.route("/api/history/delete", methods=["POST"])
def api_history_delete():
    data = request.get_json(force=True, silent=True) or {}
    rec_id = data.get("id")
    if not rec_id:
        return jsonify({"error": "缺少 id"}), 400
    with _history_lock:
        items = load_history()
        target = None
        remaining = []
        for it in items:
            if it.get("id") == rec_id:
                target = it
            else:
                remaining.append(it)
        if target is None:
            return jsonify({"error": "记录不存在"}), 404
        fpath = os.path.join(OUTPUT_DIR, target.get("filename", ""))
        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
        save_history(remaining)
    return jsonify({"success": True})


# ============================ 路由：视频生成 ============================

@app.route("/api/generate/video", methods=["POST"])
def generate_video():
    prompt = (request.form.get("prompt") or "").strip()
    duration = request.form.get("duration", "8")
    aspect_ratio = request.form.get("aspect_ratio", "16:9")
    image_url_input = (request.form.get("image_url") or "").strip()

    if not prompt:
        return jsonify({"error": "请填写视频提示词 (prompt)"}), 400
    if duration not in ("4", "8", "12", "16", "20"):
        return jsonify({"error": "时长参数不合法"}), 400
    if aspect_ratio not in ("16:9", "9:16"):
        return jsonify({"error": "比例参数不合法"}), 400

    image_urls = []
    fpath = None
    
    # 处理参考图 - 优先使用文件上传，其次使用URL
    ref_file = request.files.get("reference_image")
    if ref_file and ref_file.filename:
        try:
            image_urls, fpath = process_reference_image(ref_file)
        except Exception as e:
            return jsonify({"error": f"参考图处理失败: {e}"}), 500
    elif image_url_input:
        try:
            image_urls, fpath = process_reference_image(image_url_input)
        except Exception as e:
            return jsonify({"error": f"参考图处理失败: {e}"}), 500

    now = datetime.now()
    filename = f"video_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.mp4"
    dest_path = os.path.join(OUTPUT_DIR, filename)

    if TEST_MODE:
        # 测试模式：本地生成假视频，完全不调用真实 API，不消耗额度
        try:
            create_fake_video(dest_path, int(duration), aspect_ratio)
        except Exception as e:
            return jsonify({"error": f"[测试模式] 本地生成假视频失败: {e}"}), 500
    else:
        payload = {
            "model": VIDEO_MODEL,
            "prompt": prompt,
            "duration": int(duration),
            "resolution": "720p",
            "aspect_ratio": aspect_ratio,
        }
        if image_urls:
            payload["image_urls"] = image_urls

        if PREVIEW_ONLY:
            # 只预览请求体，不真正调用 apimart 接口，不产生费用
            preview = build_preview_payload(payload)
            print("\n===== [预览模式] 将要发送的视频生成请求体 =====")
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            print("=" * 50 + "\n")
            return jsonify({"preview_only": True, "payload_preview": preview})

        headers = {
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(VIDEO_API_URL, json=payload, headers=headers, timeout=900)
            data = resp.json()
        except Exception as e:
            return jsonify({"error": f"请求视频生成接口失败: {e}"}), 500

        video_url = extract_media_url(data, "video")
        if not video_url:
            print("\n===== [调试] 视频接口原始返回，未能解析出地址 =====")
            print(json.dumps(data, ensure_ascii=False, indent=2))
            print("=" * 50 + "\n")
            return jsonify({"error": "未能从返回结果中解析出视频地址", "raw": data}), 500

        try:
            download_to_file(video_url, dest_path)
        except Exception as e:
            return jsonify({"error": f"下载生成结果失败: {e}", "source_url": video_url}), 500

    record = {
        "id": uuid.uuid4().hex,
        "type": "video",
        "prompt": prompt,
        "params": {"duration": duration, "aspect_ratio": aspect_ratio},
        "filename": filename,
        "url": f"/outputs/{filename}",
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    append_history(record)
    return jsonify({"success": True, "record": record})


# ============================ 路由：图片生成 ============================

@app.route("/api/generate/image", methods=["POST"])
def generate_image():
    prompt = (request.form.get("prompt") or "").strip()
    resolution = request.form.get("resolution", "2k")
    size = request.form.get("size", "16:9")
    image_url_input = (request.form.get("image_url") or "").strip()

    if not prompt:
        return jsonify({"error": "请填写图片提示词 (prompt)"}), 400
    if resolution not in ("1k", "2k", "4k"):
        return jsonify({"error": "分辨率参数不合法"}), 400
    if size not in ("9:16", "16:9", "4:3", "1:1"):
        return jsonify({"error": "比例参数不合法"}), 400

    image_urls = []
    fpath = None
    
    # 处理参考图 - 优先使用文件上传，其次使用URL
    ref_file = request.files.get("reference_image")
    if ref_file and ref_file.filename:
        try:
            image_urls, fpath = process_reference_image(ref_file)
        except Exception as e:
            return jsonify({"error": f"参考图处理失败: {e}"}), 500
    elif image_url_input:
        try:
            image_urls, fpath = process_reference_image(image_url_input)
        except Exception as e:
            return jsonify({"error": f"参考图处理失败: {e}"}), 500

    now = datetime.now()
    filename = f"image_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.png"
    dest_path = os.path.join(OUTPUT_DIR, filename)

    if TEST_MODE:
        # 测试模式：本地生成假图片，完全不调用真实 API，不消耗额度
        try:
            create_fake_image(dest_path, size, resolution)
        except Exception as e:
            return jsonify({"error": f"[测试模式] 本地生成假图片失败: {e}"}), 500
    else:
        payload = {
            "model": IMAGE_MODEL,
            "prompt": prompt,
            "n": 1,
            "size": size,
            "resolution": resolution,
        }
        if image_urls:
            payload["image_urls"] = image_urls

        if PREVIEW_ONLY:
            # 只预览请求体，不真正调用 apimart 接口，不产生费用
            preview = build_preview_payload(payload)
            print("\n===== [预览模式] 将要发送的图片生成请求体 =====")
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            print("=" * 50 + "\n")
            return jsonify({"preview_only": True, "payload_preview": preview})

        headers = {
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(IMAGE_API_URL, json=payload, headers=headers, timeout=300)
            data = resp.json()
        except Exception as e:
            return jsonify({"error": f"请求图片生成接口失败: {e}"}), 500

        image_url = extract_media_url(data, "image")
        if not image_url:
            print("\n===== [调试] 图片接口原始返回，未能解析出地址 =====")
            print(json.dumps(data, ensure_ascii=False, indent=2))
            print("=" * 50 + "\n")
            return jsonify({"error": "未能从返回结果中解析出图片地址", "raw": data}), 500

        try:
            download_to_file(image_url, dest_path)
        except Exception as e:
            return jsonify({"error": f"下载生成结果失败: {e}", "source_url": image_url}), 500

    record = {
        "id": uuid.uuid4().hex,
        "type": "image",
        "prompt": prompt,
        "params": {"resolution": resolution, "size": size},
        "filename": filename,
        "url": f"/outputs/{filename}",
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    append_history(record)
    return jsonify({"success": True, "record": record})


# ============================ 前端页面 ============================

HTML_PAGE = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AI 视频 / 图片生成器</title>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: "Microsoft YaHei", "PingFang SC", Arial, sans-serif;
    background: linear-gradient(135deg,#0f0c29,#302b63,#24243e);
    color: #eee; min-height: 100vh; padding: 30px 16px 60px;
  }
  h1 { text-align:center; font-weight:600; margin-bottom: 6px; }
  .subtitle { text-align:center; color:#b3b3d1; margin-bottom: 30px; font-size: 14px;}
  .tabs { display:flex; justify-content:center; gap:12px; margin-bottom: 24px; }
  .tab-btn {
    padding: 10px 26px; border-radius: 999px; border: 1px solid #6c63ff55;
    background: #ffffff10; color:#ddd; cursor:pointer; font-size:15px; transition:.2s;
  }
  .tab-btn.active { background: linear-gradient(135deg,#7f5af0,#2cb67d); color:#fff; border-color:transparent; }
  .panel { max-width: 720px; margin: 0 auto 40px; background:#ffffff0d; border:1px solid #ffffff1a;
    border-radius: 18px; padding: 26px; backdrop-filter: blur(6px); display:none; }
  .panel.active { display:block; }
  label { display:block; margin: 14px 0 6px; font-size: 14px; color:#cfcfe8; }
  textarea, select, input[type=file], input[type=text] {
    width:100%; padding:10px 12px; border-radius:10px; border:1px solid #ffffff2a;
    background:#00000030; color:#fff; font-size:14px; resize:vertical;
  }
  input[type=text] { background:#00000040; }
  textarea { min-height: 90px; }
  .row { display:flex; gap:14px; }
  .row > div { flex:1; }
  .gen-btn {
    margin-top: 20px; width:100%; padding: 13px; border:none; border-radius: 12px;
    background: linear-gradient(135deg,#7f5af0,#2cb67d); color:#fff; font-size:16px;
    font-weight:600; cursor:pointer; transition:.2s;
  }
  .gen-btn:disabled { opacity:.5; cursor:not-allowed; }
  .gen-btn:hover:not(:disabled) { filter:brightness(1.1); }
  .result-box { margin-top: 20px; text-align:center; }
  .result-box video, .result-box img { max-width:100%; border-radius:12px; }
  .status { margin-top:12px; font-size:14px; color:#a0e8b8; min-height: 20px;}
  .status.error { color:#ff8b8b; }
  .spinner {
    display:inline-block; width:16px; height:16px; border:2px solid #ffffff55;
    border-top-color:#fff; border-radius:50%; animation:spin 0.8s linear infinite; margin-right:8px; vertical-align:middle;
  }
  @keyframes spin { to { transform: rotate(360deg); } }

  .history-section { max-width: 1000px; margin: 40px auto 0; }
  .history-section h2 { text-align:center; font-weight:500; margin-bottom:20px;}
  .history-grid { display:grid; grid-template-columns: repeat(auto-fill,minmax(220px,1fr)); gap:18px; }
  .history-card { background:#ffffff0d; border:1px solid #ffffff1a; border-radius:14px; padding:12px; }
  .history-card video, .history-card img { width:100%; border-radius:10px; max-height:220px; object-fit:cover; background:#000; }
  .history-meta { font-size:12px; color:#b3b3d1; margin-top:8px; line-height:1.5; }
  .history-meta .type-badge {
    display:inline-block; padding:2px 8px; border-radius:6px; font-size:11px; margin-right:6px;
  }
  .type-badge.video { background:#7f5af033; color:#c9b8ff; }
  .type-badge.image { background:#2cb67d33; color:#8ff0c0; }
  .history-prompt { font-size:13px; color:#ddd; margin-top:6px; max-height:38px; overflow:hidden; }
  .del-btn {
    margin-top:8px; width:100%; padding:6px; border:none; border-radius:8px;
    background:#ff5b5b30; color:#ffb3b3; cursor:pointer; font-size:12px;
  }
  .del-btn:hover { background:#ff5b5b55; }
  .empty-hint { text-align:center; color:#888; font-size:14px; }
  .ref-tip { font-size:12px; color:#888; margin-top:4px; }
</style>
</head>
<body>

<h1>🎬 AI 视频 / 图片生成器</h1>
<div class="subtitle">Sora-2 视频生成 &nbsp;|&nbsp; GPT-Image-2 图片生成</div>
<div id="test-mode-banner" style="display:none; max-width:720px; margin:0 auto 20px; padding:10px 16px; background:#ffb02033; border:1px solid #ffb02066; color:#ffd58a; border-radius:10px; text-align:center; font-size:14px;">
  ⚠️ 当前为【测试模式】：不会调用真实 API，不消耗任何额度，生成的是本地假视频/假图片，仅用于验证流程。
</div>

<div class="tabs">
  <button class="tab-btn active" data-tab="video">视频生成</button>
  <button class="tab-btn" data-tab="image">图片生成</button>
</div>

<!-- 视频生成面板 -->
<div class="panel active" id="panel-video">
  <label>视频提示词 (prompt)</label>
  <textarea id="video-prompt" placeholder="描述你想要生成的视频画面..."></textarea>

  <div class="row">
    <div>
      <label>时长 (秒)</label>
      <select id="video-duration">
        <option value="4">4s</option>
        <option value="8" selected>8s</option>
        <option value="12">12s</option>
        <option value="16">16s</option>
        <option value="20">20s</option>
      </select>
    </div>
    <div>
      <label>画面比例</label>
      <select id="video-ratio">
        <option value="16:9" selected>16:9</option>
        <option value="9:16">9:16</option>
      </select>
    </div>
  </div>

  <label>参考图链接（可选）</label>
  <input type="text" id="video-ref-url" placeholder="https://example.com/image.jpg" />
  <div class="ref-tip">💡 也可以使用下方的「上传图片」按钮上传本地图片</div>
  
  <label>或上传参考图（可选）</label>
  <input type="file" id="video-ref" accept="image/*">

  <button class="gen-btn" id="video-submit">生成视频</button>
  <div class="status" id="video-status"></div>
  <div class="result-box" id="video-result"></div>
</div>

<!-- 图片生成面板 -->
<div class="panel" id="panel-image">
  <label>图片提示词 (prompt)</label>
  <textarea id="image-prompt" placeholder="描述你想要生成的图片内容..."></textarea>

  <div class="row">
    <div>
      <label>分辨率</label>
      <select id="image-resolution">
        <option value="1k">1K</option>
        <option value="2k" selected>2K</option>
        <option value="4k">4K</option>
      </select>
    </div>
    <div>
      <label>画面比例</label>
      <select id="image-size">
        <option value="16:9" selected>16:9</option>
        <option value="9:16">9:16</option>
        <option value="4:3">4:3</option>
        <option value="1:1">1:1</option>
      </select>
    </div>
  </div>

  <label>参考图链接（可选）</label>
  <input type="text" id="image-ref-url" placeholder="https://example.com/image.jpg" />
  <div class="ref-tip">💡 也可以使用下方的「上传图片」按钮上传本地图片</div>
  
  <label>或上传参考图（可选）</label>
  <input type="file" id="image-ref" accept="image/*">

  <button class="gen-btn" id="image-submit">生成图片</button>
  <div class="status" id="image-status"></div>
  <div class="result-box" id="image-result"></div>
</div>

<div class="history-section">
  <h2>📁 生成记录</h2>
  <div class="history-grid" id="history-grid"></div>
</div>

<script>
// ---------------- Tab 切换 ----------------
document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("panel-" + btn.dataset.tab).classList.add("active");
  });
});

// ---------------- 基类：生成器 ----------------
class BaseGenerator {
  constructor({ endpoint, submitBtnId, statusId, resultId }) {
    this.endpoint = endpoint;
    this.submitBtn = document.getElementById(submitBtnId);
    this.statusEl = document.getElementById(statusId);
    this.resultEl = document.getElementById(resultId);
    this.submitBtn.addEventListener("click", () => this.submit());
  }

  setStatus(text, isError) {
    this.statusEl.textContent = text || "";
    this.statusEl.classList.toggle("error", !!isError);
  }

  setLoading(loading) {
    this.submitBtn.disabled = loading;
    if (loading) {
      this.setStatus("");
      this.statusEl.innerHTML = '<span class="spinner"></span>正在生成，请稍候...';
    }
  }

  async postForm(formData) {
    const resp = await fetch(this.endpoint, { method: "POST", body: formData });
    const data = await resp.json();
    if (!resp.ok) {
      const err = new Error(data.error || "生成失败");
      err.raw = data.raw;
      throw err;
    }
    return data;
  }

  async submit() {
    throw new Error("子类需要实现 submit()");
  }
}

// ---------------- 视频生成类 ----------------
class VideoGenerator extends BaseGenerator {
  constructor() {
    super({
      endpoint: "/api/generate/video",
      submitBtnId: "video-submit",
      statusId: "video-status",
      resultId: "video-result",
    });
    this.promptEl = document.getElementById("video-prompt");
    this.durationEl = document.getElementById("video-duration");
    this.ratioEl = document.getElementById("video-ratio");
    this.refEl = document.getElementById("video-ref");
    this.refUrlEl = document.getElementById("video-ref-url");
  }

  async submit() {
    const prompt = this.promptEl.value.trim();
    if (!prompt) { this.setStatus("请先填写提示词", true); return; }

    const fd = new FormData();
    fd.append("prompt", prompt);
    fd.append("duration", this.durationEl.value);
    fd.append("aspect_ratio", this.ratioEl.value);
    
    // 优先使用文件上传，其次使用URL
    if (this.refEl.files[0]) {
      fd.append("reference_image", this.refEl.files[0]);
    } else if (this.refUrlEl.value.trim()) {
      fd.append("image_url", this.refUrlEl.value.trim());
    }

    this.setLoading(true);
    try {
      const data = await this.postForm(fd);
      if (data.preview_only) {
        this.setStatus("这是预览模式：以下是将要发送给 apimart 的请求体（未真正调用）", false);
        this.resultEl.innerHTML = `<pre style="text-align:left; white-space:pre-wrap; background:#00000040; padding:14px; border-radius:10px; font-size:12px; max-height:400px; overflow:auto;">${JSON.stringify(data.payload_preview, null, 2)}</pre>`;
        return;
      }
      this.setStatus("生成成功！已自动保存到 outputs 文件夹。", false);
      this.resultEl.innerHTML = `<video src="${data.record.url}" controls autoplay muted></video>`;
      await historyManager.refresh();
    } catch (e) {
      this.setStatus("出错：" + e.message, true);
      if (e.raw !== undefined) {
        this.resultEl.innerHTML = `<div style="text-align:left; font-size:12px; color:#ffb3b3; margin-top:8px;">API 原始返回内容（用于排查字段名）：</div><pre style="text-align:left; white-space:pre-wrap; background:#00000040; padding:14px; border-radius:10px; font-size:12px; max-height:400px; overflow:auto;">${JSON.stringify(e.raw, null, 2)}</pre>`;
      }
    } finally {
      this.submitBtn.disabled = false;
    }
  }
}

// ---------------- 图片生成类 ----------------
class ImageGenerator extends BaseGenerator {
  constructor() {
    super({
      endpoint: "/api/generate/image",
      submitBtnId: "image-submit",
      statusId: "image-status",
      resultId: "image-result",
    });
    this.promptEl = document.getElementById("image-prompt");
    this.resolutionEl = document.getElementById("image-resolution");
    this.sizeEl = document.getElementById("image-size");
    this.refEl = document.getElementById("image-ref");
    this.refUrlEl = document.getElementById("image-ref-url");
  }

  async submit() {
    const prompt = this.promptEl.value.trim();
    if (!prompt) { this.setStatus("请先填写提示词", true); return; }

    const fd = new FormData();
    fd.append("prompt", prompt);
    fd.append("resolution", this.resolutionEl.value);
    fd.append("size", this.sizeEl.value);
    
    // 优先使用文件上传，其次使用URL
    if (this.refEl.files[0]) {
      fd.append("reference_image", this.refEl.files[0]);
    } else if (this.refUrlEl.value.trim()) {
      fd.append("image_url", this.refUrlEl.value.trim());
    }

    this.setLoading(true);
    try {
      const data = await this.postForm(fd);
      if (data.preview_only) {
        this.setStatus("这是预览模式：以下是将要发送给 apimart 的请求体（未真正调用）", false);
        this.resultEl.innerHTML = `<pre style="text-align:left; white-space:pre-wrap; background:#00000040; padding:14px; border-radius:10px; font-size:12px; max-height:400px; overflow:auto;">${JSON.stringify(data.payload_preview, null, 2)}</pre>`;
        return;
      }
      this.setStatus("生成成功！已自动保存到 outputs 文件夹。", false);
      this.resultEl.innerHTML = `<img src="${data.record.url}">`;
      await historyManager.refresh();
    } catch (e) {
      this.setStatus("出错：" + e.message, true);
      if (e.raw !== undefined) {
        this.resultEl.innerHTML = `<div style="text-align:left; font-size:12px; color:#ffb3b3; margin-top:8px;">API 原始返回内容（用于排查字段名）：</div><pre style="text-align:left; white-space:pre-wrap; background:#00000040; padding:14px; border-radius:10px; font-size:12px; max-height:400px; overflow:auto;">${JSON.stringify(e.raw, null, 2)}</pre>`;
      }
    } finally {
      this.submitBtn.disabled = false;
    }
  }
}

// ---------------- 历史记录管理类 ----------------
class HistoryManager {
  constructor(gridId) {
    this.grid = document.getElementById(gridId);
  }

  async refresh() {
    const resp = await fetch("/api/history");
    const items = await resp.json();
    this.render(items);
  }

  render(items) {
    if (!items.length) {
      this.grid.innerHTML = '<div class="empty-hint">暂无生成记录</div>';
      return;
    }
    this.grid.innerHTML = "";
    items.forEach(item => {
      const card = document.createElement("div");
      card.className = "history-card";
      const media = item.type === "video"
        ? `<video src="${item.url}" controls></video>`
        : `<img src="${item.url}">`;
      const paramsText = item.type === "video"
        ? `${item.params.duration}s · ${item.params.aspect_ratio}`
        : `${item.params.resolution} · ${item.params.size}`;
      card.innerHTML = `
        ${media}
        <div class="history-meta">
          <span class="type-badge ${item.type}">${item.type === "video" ? "视频" : "图片"}</span>
          ${paramsText}<br>${item.created_at}
        </div>
        <div class="history-prompt" title="${item.prompt}">${item.prompt}</div>
        <button class="del-btn">删除</button>
      `;
      card.querySelector(".del-btn").addEventListener("click", () => this.remove(item.id));
      this.grid.appendChild(card);
    });
  }

  async remove(id) {
    if (!confirm("确定要删除这条记录及对应的文件吗？")) return;
    await fetch("/api/history/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    await this.refresh();
  }
}

// ---------------- 初始化 ----------------
const videoGenerator = new VideoGenerator();
const imageGenerator = new ImageGenerator();
const historyManager = new HistoryManager("history-grid");
historyManager.refresh();

// 显示是否处于测试模式
fetch("/api/config").then(r => r.json()).then(cfg => {
  const banner = document.getElementById("test-mode-banner");
  const notes = [];
  if (cfg.test_mode) notes.push("测试模式：本地生成假视频/假图片，不调用真实 API");
  if (!cfg.test_mode && cfg.preview_only) notes.push("预览模式：只显示将要发送的请求体，不会真正调用 apimart（不产生费用）");
  notes.push(`参考图编码方式：${cfg.reference_image_encoding}`);
  if (notes.length) {
    banner.textContent = "⚠️ " + notes.join(" ｜ ");
    banner.style.display = "block";
  }
});
</script>

</body>
</html>
"""

@app.route("/")
def index():
    return HTML_PAGE

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
