"""Optional dreamina-canvas CLI integration for direct upload to a specified Canvas."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import uuid

from . import settings, upload_bridge


class CanvasCliError(RuntimeError):
    pass


UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
CANVAS_PATH_PREFIX = "/ai-tool/ai-canvas/"
DEFAULT_LIST_TIMEOUT_SECONDS = 20
DEFAULT_UPLOAD_TIMEOUT_SECONDS = 240
MAX_CACHED_CANVASES = 50


def _cli_env():
    env = upload_bridge.subprocess_env()
    extra_dirs = [
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
    ]
    existing = env.get("PATH", "")
    parts = [d for d in extra_dirs if d and os.path.isdir(d)]
    if existing:
        parts.append(existing)
    env["PATH"] = os.pathsep.join(parts)
    return env


def find_cli_binary():
    """Locate the installed dreamina-canvas CLI executable."""
    env_bin = (os.environ.get("DREAMINA_CANVAS_BIN") or "").strip()
    candidates = []
    if env_bin:
        candidates.append(env_bin)

    exe_name = "dreamina-canvas.exe" if sys.platform.startswith("win") else "dreamina-canvas"
    env = _cli_env()
    found = shutil.which(exe_name, path=env.get("PATH"))
    if found:
        candidates.append(found)

    candidates.extend(
        [
            os.path.expanduser(os.path.join("~", ".local", "bin", exe_name)),
            os.path.join("/opt/homebrew/bin", exe_name),
            os.path.join("/usr/local/bin", exe_name),
        ]
    )

    seen = set()
    for path in candidates:
        if not path:
            continue
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen:
            continue
        seen.add(norm)
        if os.path.isfile(path) and (sys.platform.startswith("win") or os.access(path, os.X_OK)):
            return os.path.abspath(path)
    return ""


def extract_project_id(raw_value):
    """Extract a Canvas project UUID from either a raw UUID or a Jimeng/Dreamina Canvas URL."""
    text = str(raw_value or "").strip()
    if not text:
        raise CanvasCliError("请先选择或填写目标画布（支持画布 ID 或画布链接）。")

    if UUID_PATTERN.match(text):
        return text.lower()

    try:
        parsed = urllib.parse.urlparse(text)
    except Exception as exc:
        raise CanvasCliError("无法解析画布链接或 ID：{0}".format(text)) from exc

    if parsed.scheme.lower() in ("http", "https") and parsed.path:
        path = parsed.path.rstrip("/")
        idx = path.find(CANVAS_PATH_PREFIX)
        if idx >= 0:
            tail = path[idx + len(CANVAS_PATH_PREFIX) :].split("/", 1)[0]
            tail = urllib.parse.unquote(tail).strip()
            if UUID_PATTERN.match(tail):
                return tail.lower()

    raise CanvasCliError("目标画布格式无效，请填写有效的画布 UUID 或即梦画布链接。")


def canvas_web_url(project_id):
    pid = extract_project_id(project_id)
    return "https://jimeng.jianying.com/ai-tool/ai-canvas/{0}".format(pid)


def _extract_json_payload(stdout_text, stderr_text):
    for text in (stdout_text, stderr_text):
        raw = str(text or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        # Fall back to scanning lines from the end in case progress lines preceded JSON
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        return data
                except Exception:
                    continue
    return None


def _format_cli_error(returncode, payload, stderr_text):
    if returncode == 11:
        return "dreamina-canvas 尚未登录，请在终端执行 `dreamina-canvas auth login` 完成授权后再试。"
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            details = []
            msg = str(err.get("message") or "").strip()
            if msg:
                details.append(msg)
            for diag in err.get("diagnostics") or ():
                if isinstance(diag, dict):
                    d = str(diag.get("detail") or "").strip()
                    if d and d not in details:
                        details.append(d)
            if details:
                return "；".join(details)
    tail = str(stderr_text or "").strip()
    if tail:
        return tail.splitlines()[-1][:240]
    return "dreamina-canvas 执行失败（退出码 {0}）。".format(returncode)


def _run_cli_json(args, timeout_seconds=DEFAULT_LIST_TIMEOUT_SECONDS):
    binary = find_cli_binary()
    if not binary:
        raise CanvasCliError(
            "未检测到 dreamina-canvas CLI（请确认已安装至 ~/.local/bin/dreamina-canvas 或设置 DREAMINA_CANVAS_BIN）。"
        )

    cmd = [binary] + list(args) + ["--non-interactive", "--format", "json"]
    try:
        proc = subprocess.run(
            cmd,
            env=_cli_env(),
            capture_output=True,
            text=True,
            timeout=float(timeout_seconds),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CanvasCliError("dreamina-canvas 执行超时（>{0:g}s）。".format(timeout_seconds)) from exc
    except OSError as exc:
        raise CanvasCliError("无法启动 dreamina-canvas：{0}".format(exc)) from exc

    payload = _extract_json_payload(proc.stdout, proc.stderr)
    if proc.returncode != 0 or not isinstance(payload, dict) or not payload.get("ok"):
        raise CanvasCliError(_format_cli_error(proc.returncode, payload, proc.stderr))
    return payload


def list_canvases(limit=MAX_CACHED_CANVASES, timeout_seconds=DEFAULT_LIST_TIMEOUT_SECONDS):
    """Fetch recent editable canvases from dreamina-canvas CLI."""
    clamped = max(1, min(100, int(limit or MAX_CACHED_CANVASES)))
    payload = _run_cli_json(["canvas", "ls", "--limit", str(clamped)], timeout_seconds=timeout_seconds)
    items = (payload.get("data") or {}).get("items") or []
    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("projectId") or "").strip()
        if not pid:
            continue
        raw_name = str(item.get("name") or "").strip()
        display_name = raw_name if raw_name else "未命名画布 ({0})".format(pid[:8])
        result.append(
            {
                "project_id": pid,
                "name": display_name,
                "web_url": str(item.get("webUrl") or canvas_web_url(pid)),
                "updated_at": int(item.get("updatedAt") or 0),
            }
        )
    return result


def upload_video_to_canvas(
    video_path,
    target_canvas,
    title=None,
    max_file_size=None,
    timeout_seconds=DEFAULT_UPLOAD_TIMEOUT_SECONDS,
    status_callback=None,
):
    """Upload a local video via dreamina-canvas CLI and place it as a video node on the specified canvas."""
    project_id = extract_project_id(target_canvas)
    abs_path = os.path.abspath(str(video_path or ""))
    if not abs_path or not os.path.isfile(abs_path):
        raise CanvasCliError("待上传的视频文件不存在：{0}".format(abs_path or "(空)"))

    if status_callback:
        status_callback("正在校验并标准化 MP4...")
    prepared_path = upload_bridge.standardize_mp4(abs_path)
    if max_file_size:
        size = os.path.getsize(prepared_path)
        if size > int(max_file_size):
            raise CanvasCliError(
                "视频体积超出上限：{0:.1f}MB > {1:.1f}MB".format(
                    size / (1024.0 * 1024.0),
                    int(max_file_size) / (1024.0 * 1024.0),
                )
            )

    clean_title = str(title or "").strip()
    if not clean_title:
        clean_title = os.path.splitext(os.path.basename(prepared_path))[0] or "Blender Preview"

    resource_id = str(uuid.uuid4())
    submit_id = str(uuid.uuid4())

    if status_callback:
        status_callback("正在上传视频素材至云端画布...")
    upload_payload = _run_cli_json(
        [
            "resource",
            "upload",
            "--file",
            prepared_path,
            "--project-id",
            project_id,
            "--type",
            "video",
            "--import-kind",
            "local_upload",
            "--resource-id",
            resource_id,
            "--name",
            clean_title,
        ],
        timeout_seconds=timeout_seconds,
    )
    up_data = upload_payload.get("data") or {}
    registered_resource_id = str(up_data.get("resourceId") or resource_id).strip()
    if not registered_resource_id:
        raise CanvasCliError("素材上传未返回有效的 resourceId。")

    if status_callback:
        status_callback("正在将视频节点挂载至指定画布...")
    node_payload = _run_cli_json(
        [
            "node",
            "create",
            "video",
            "--project-id",
            project_id,
            "--resource-id",
            registered_resource_id,
            "--import-kind",
            "local_upload",
            "--title",
            clean_title,
            "--submit-id",
            submit_id,
        ],
        timeout_seconds=min(60, timeout_seconds),
    )
    node_data = node_payload.get("data") or {}
    node_obj = node_data.get("node") if isinstance(node_data.get("node"), dict) else {}
    node_id = str(node_obj.get("nodeId") or node_data.get("nodeId") or "").strip()

    return {
        "project_id": project_id,
        "resource_id": registered_resource_id,
        "node_id": node_id,
        "title": clean_title,
        "web_url": canvas_web_url(project_id),
    }


def load_cli_preferences():
    cfg = settings.load_config()
    raw_cache = cfg.get("cli_canvas_cache")
    cache = []
    if isinstance(raw_cache, list):
        for item in raw_cache[:MAX_CACHED_CANVASES]:
            if isinstance(item, dict) and item.get("project_id"):
                cache.append(
                    {
                        "project_id": str(item.get("project_id")),
                        "name": str(item.get("name") or item.get("project_id")[:8]),
                        "web_url": str(item.get("web_url") or ""),
                    }
                )
    return {
        "enabled": bool(cfg.get("cli_canvas_enabled", False)),
        "target": str(cfg.get("cli_canvas_target") or ""),
        "cache": cache,
    }


def save_cli_preferences(enabled=None, target=None, cache=None):
    cfg = settings.load_config()
    if enabled is not None:
        cfg["cli_canvas_enabled"] = bool(enabled)
    if target is not None:
        cfg["cli_canvas_target"] = str(target or "").strip()
    if cache is not None:
        cfg["cli_canvas_cache"] = list(cache)[:MAX_CACHED_CANVASES]
    try:
        settings.save_config(cfg)
    except Exception:
        pass
