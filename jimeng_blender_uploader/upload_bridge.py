"""Bridge between Blender and the local Jimeng/Dreamina import helper."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import base64
from collections import OrderedDict
import http.server
import secrets
import threading
import time
import urllib.parse


class UploadError(RuntimeError):
    pass


class CanvasUrlError(UploadError):
    pass


STANDARD_BIN_DIRS = (
    "/usr/local/bin",
    "/opt/homebrew/bin",
    "/usr/bin",
    os.path.expanduser("~/.nvm/current/bin"),
    os.path.expanduser("~/.volta/bin"),
)


def package_root():
    return os.path.dirname(os.path.abspath(__file__))


def helper_script():
    return os.path.join(package_root(), "helpers", "jimeng_upload", "local_bridge.js")


def helper_dir():
    return os.path.dirname(helper_script())


_LOCAL_BRIDGES = []
_LOCAL_BRIDGE_SPECS = OrderedDict()
_LOCAL_BRIDGES_LOCK = threading.RLock()
MAX_LOCAL_BRIDGE_SPECS = 32
DEFAULT_FFMPEG_TIMEOUT_SECONDS = 15 * 60
MAX_FFMPEG_ERROR_CHARS = 4000
DEFAULT_TARGET_URL = "https://jimeng.jianying.com/ai-tool/home"
OPEN_TARGET_GENERATE = "generate"
OPEN_TARGET_CANVAS = "canvas"
OPEN_TARGET_HOME = OPEN_TARGET_GENERATE
OPEN_TARGETS = {OPEN_TARGET_GENERATE, OPEN_TARGET_CANVAS}
DCC_IMPORT_PATH = "/ai-tool/dcc-import"
DCC_TRANSFER_QUERY_KEYS = {"channel", "thirdparty_id", "target", "transport_id"}
CANVAS_ALLOWED_HOSTS = {"jimeng.jianying.com", "dreamina.capcut.com"}
INVALID_PERCENT_ESCAPE_PATTERN = re.compile(r"%(?![0-9A-Fa-f]{2})")
MAX_CANVAS_URL_CHARS = 8192
MAX_CANVAS_PROJECT_ID_CHARS = 512
DEFAULT_TTL_SECONDS = 30 * 60
DEFAULT_CLOSE_AFTER_DOWNLOAD_SECONDS = 60


def _now_seconds():
    return time.time()


def _remember_local_bridge_spec(redirect_url, spec):
    if not redirect_url or not spec:
        return
    with _LOCAL_BRIDGES_LOCK:
        _LOCAL_BRIDGE_SPECS.pop(redirect_url, None)
        _LOCAL_BRIDGE_SPECS[redirect_url] = dict(spec)
        while len(_LOCAL_BRIDGE_SPECS) > MAX_LOCAL_BRIDGE_SPECS:
            _LOCAL_BRIDGE_SPECS.popitem(last=False)


def _load_local_bridge_spec(redirect_url):
    with _LOCAL_BRIDGES_LOCK:
        spec = _LOCAL_BRIDGE_SPECS.pop(redirect_url, None)
        if not spec:
            return {}
        _LOCAL_BRIDGE_SPECS[redirect_url] = spec
        return dict(spec)


def _runtime_root():
    return os.path.join(package_root(), "runtime", "ffmpeg")


def _bundled_ffmpeg_candidates():
    root = _runtime_root()
    if sys.platform.startswith("win"):
        machine = platform.machine().lower()
        if sys.maxsize <= 2**32:
            names = ("windows-x86", "windows-x86_64", "windows-arm64")
        elif machine in ("arm64", "aarch64"):
            names = ("windows-arm64", "windows-x86_64", "windows-x86")
        else:
            names = ("windows-x86_64", "windows-x86", "windows-arm64")
        return [os.path.join(root, name, "ffmpeg.exe") for name in names]
    if sys.platform == "darwin":
        machine = platform.machine().lower()
        if machine in ("arm64", "aarch64"):
            names = ("macos-aarch64", "macos-x86_64")
        else:
            names = ("macos-x86_64", "macos-aarch64")
        return [os.path.join(root, name, "ffmpeg") for name in names]
    return []


def _prepare_bundled_executable(path):
    if not path or not os.path.exists(path):
        return False
    if not sys.platform.startswith("win"):
        try:
            os.chmod(path, os.stat(path).st_mode | 0o755)
        except Exception:
            pass
    if sys.platform == "darwin":
        try:
            subprocess.run(
                ["xattr", "-d", "com.apple.quarantine", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except Exception:
            pass
    return os.path.exists(path) and (sys.platform.startswith("win") or os.access(path, os.X_OK))


def subprocess_env():
    env = os.environ.copy()
    existing = env.get("PATH", "")
    parts = [item for item in STANDARD_BIN_DIRS if item and os.path.isdir(item)]
    env["PATH"] = os.pathsep.join(parts + ([existing] if existing else []))
    return env


def _ffmpeg_candidates():
    candidates = list(_bundled_ffmpeg_candidates())
    env_ffmpeg = os.environ.get("JIMENG_UPLOADER_FFMPEG")
    if env_ffmpeg:
        candidates.append(env_ffmpeg)

    found = shutil.which("ffmpeg", path=subprocess_env().get("PATH"))
    if found:
        candidates.append(found)

    candidates.extend(("/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", "/usr/bin/ffmpeg"))
    if sys.platform.startswith("win"):
        roots = [
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        candidates.extend(os.path.join(root, "ffmpeg", "bin", "ffmpeg.exe") for root in roots if root)

    unique = []
    seen = set()
    for candidate in candidates:
        if not candidate:
            continue
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return unique


def _is_bundled_ffmpeg(path):
    try:
        runtime_root = os.path.normcase(os.path.abspath(_runtime_root()))
        candidate = os.path.normcase(os.path.abspath(path))
        return os.path.commonpath((runtime_root, candidate)) == runtime_root
    except (OSError, ValueError):
        return False


def _ffmpeg_candidate_available(path, repair=False):
    if repair and _is_bundled_ffmpeg(path):
        return _prepare_bundled_executable(path)
    if not path or not os.path.exists(path):
        return False
    return sys.platform.startswith("win") or os.access(path, os.X_OK)


def _remove_partial_output(output_path):
    if not output_path:
        return
    try:
        if os.path.exists(output_path):
            os.unlink(output_path)
    except OSError:
        pass


def _process_error_text(output):
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    text = str(output or "").strip()
    if len(text) > MAX_FFMPEG_ERROR_CHARS:
        text = "..." + text[-MAX_FFMPEG_ERROR_CHARS:]
    return text


def run_ffmpeg(arguments, output_path=None, timeout_seconds=None):
    """Run ffmpeg lazily, falling back to every usable bundled/system candidate."""
    timeout = float(timeout_seconds or DEFAULT_FFMPEG_TIMEOUT_SECONDS)
    failures = []
    attempted = []

    for candidate in _ffmpeg_candidates():
        if not _ffmpeg_candidate_available(candidate, repair=True):
            continue

        ffmpeg = os.path.abspath(candidate)
        attempted.append(ffmpeg)
        _remove_partial_output(output_path)
        command = [ffmpeg] + list(arguments)
        try:
            subprocess.check_output(
                command,
                cwd=helper_dir(),
                env=subprocess_env(),
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            detail = _process_error_text(getattr(exc, "output", None))
            reason = "timed out after {0:g} seconds".format(timeout)
            if detail:
                reason = "{0}: {1}".format(reason, detail)
            failures.append("{0}: {1}".format(ffmpeg, reason))
            _remove_partial_output(output_path)
            continue
        except subprocess.CalledProcessError as exc:
            detail = _process_error_text(exc.output) or "exit code {0}".format(exc.returncode)
            failures.append("{0}: {1}".format(ffmpeg, detail))
            _remove_partial_output(output_path)
            continue
        except OSError as exc:
            failures.append("{0}: {1}".format(ffmpeg, exc))
            _remove_partial_output(output_path)
            continue

        if output_path and (
            not os.path.exists(output_path) or os.path.getsize(output_path) <= 0
        ):
            failures.append("{0}: did not create a valid output file".format(ffmpeg))
            _remove_partial_output(output_path)
            continue

        return ffmpeg

    if not attempted:
        raise UploadError(
            "No usable ffmpeg executable was found in the bundled runtime or system fallbacks."
        )
    raise UploadError(
        "All available ffmpeg executables failed.\n{0}".format("\n".join(failures))
    )


def _base64_url(value):
    data = value.encode("utf-8") if isinstance(value, str) else value
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _allowed_origin(origin):
    if not origin:
        return False
    try:
        parsed = urllib.parse.urlparse(origin)
    except Exception:
        return False
    host = parsed.hostname or ""
    if parsed.scheme == "https" and (
        host == "jimeng.jianying.com"
        or host.endswith(".jianying.com")
        or host == "dreamina.capcut.com"
        or host.endswith(".capcut.com")
    ):
        return True
    return parsed.scheme in ("http", "https") and host in ("localhost", "127.0.0.1", "::1")


def _local_bridge_hostname(target_url):
    """Use the loopback spelling allowed by the destination site's CSP."""
    try:
        host = (urllib.parse.urlparse(target_url or DEFAULT_TARGET_URL).hostname or "").lower()
    except Exception:
        host = ""
    return "localhost" if host == "dreamina.capcut.com" or host.endswith(".capcut.com") else "127.0.0.1"


def _content_disposition(video_path):
    filename = os.path.basename(video_path or "blender-render.mp4").replace("\r", "_").replace("\n", "_")
    fallback = "".join(ch if 0x20 <= ord(ch) <= 0x7E and ch != '"' else "_" for ch in filename)
    encoded = urllib.parse.quote(filename)
    return "inline; filename=\"{0}\"; filename*=UTF-8''{1}".format(fallback, encoded)


def _make_redirect_url(target_url, resource_info_url):
    parsed = urllib.parse.urlparse(target_url or DEFAULT_TARGET_URL)
    path = "/ai-tool/home" if parsed.path.rstrip("/") == "/ai-tool" else parsed.path
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(key, value) for key, value in query if key not in ("channel", "thirdparty_id")]
    query.extend(
        [
            ("channel", "blender"),
            ("thirdparty_id", _base64_url(resource_info_url)),
        ]
    )
    return urllib.parse.urlunparse(parsed._replace(path=path, query=urllib.parse.urlencode(query)))


def normalize_canvas_url(canvas_url, expected_url=DEFAULT_TARGET_URL):
    """Validate and normalize a Canvas navigation URL for the current region."""
    raw_value = str(canvas_url or "")
    if len(raw_value) > MAX_CANVAS_URL_CHARS:
        raise CanvasUrlError("The Canvas link is too long.")
    if re.search(r"[\x00-\x1f\x7f]", raw_value):
        raise CanvasUrlError("The Canvas link contains invalid characters.")
    value = raw_value.strip()
    if not value:
        return ""

    try:
        parsed = urllib.parse.urlparse(value)
        expected = urllib.parse.urlparse(expected_url or DEFAULT_TARGET_URL)
        parsed_port = parsed.port
    except (TypeError, ValueError) as exc:
        raise CanvasUrlError("The Canvas link is invalid.") from exc

    expected_host = (expected.hostname or "").lower()
    if expected_host not in CANVAS_ALLOWED_HOSTS:
        raise CanvasUrlError("The current Dreamina host does not support Canvas links.")
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed_port not in (None, 443)
        or parsed.hostname.lower() != expected_host
        or parsed.params
    ):
        raise CanvasUrlError("The Canvas link must use the current Dreamina HTTPS host.")

    canvas_path = OPEN_TARGET_PATHS[OPEN_TARGET_CANVAS]
    if parsed.path in (canvas_path, canvas_path + "/"):
        normalized_path = canvas_path
        project_id = ""
    elif parsed.path.startswith(canvas_path + "/"):
        encoded_project_id = parsed.path[len(canvas_path) + 1 :]
        if not encoded_project_id or "/" in encoded_project_id:
            raise CanvasUrlError("The Canvas project path is invalid.")
        if INVALID_PERCENT_ESCAPE_PATTERN.search(encoded_project_id):
            raise CanvasUrlError("The Canvas project ID has invalid escaping.")
        try:
            project_id = urllib.parse.unquote_to_bytes(encoded_project_id).decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise CanvasUrlError("The Canvas project ID is invalid UTF-8.") from exc
        if (
            project_id in (".", "..")
            or len(project_id) > MAX_CANVAS_PROJECT_ID_CHARS
            or re.search(r"[\x00-\x1f\x7f]", project_id)
        ):
            raise CanvasUrlError("The Canvas project ID is invalid.")
        normalized_path = canvas_path + "/" + encoded_project_id
    else:
        raise CanvasUrlError("The link is not a Dreamina Canvas project URL.")

    canonical_netloc = expected_host
    return urllib.parse.urlunparse(
        parsed._replace(
            scheme="https",
            netloc=canonical_netloc,
            path=normalized_path,
        )
    )


def canvas_project_id(canvas_url, expected_url=DEFAULT_TARGET_URL):
    normalized = normalize_canvas_url(canvas_url, expected_url)
    if not normalized:
        return ""
    path = urllib.parse.urlparse(normalized).path
    canvas_path = OPEN_TARGET_PATHS[OPEN_TARGET_CANVAS]
    if path == canvas_path:
        return ""
    return urllib.parse.unquote_to_bytes(path[len(canvas_path) + 1 :]).decode("utf-8", "strict")


def create_transport_id():
    """Create a new transport identifier for one explicit button click."""
    return secrets.token_urlsafe(18)


def redirect_url_for_open_target(redirect_url, open_target, transport_id):
    """Build the unified DCC landing URL for one browser transfer."""
    if open_target not in OPEN_TARGETS:
        raise UploadError("Unsupported Dreamina open target: {0}".format(open_target))
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,160}", str(transport_id or "")):
        raise UploadError("The Dreamina transport_id is invalid.")

    parsed = urllib.parse.urlparse(redirect_url or "")
    try:
        parsed_port = parsed.port
    except ValueError as exc:
        raise UploadError("The Dreamina link is invalid.") from exc
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() not in CANVAS_ALLOWED_HOSTS
        or parsed_port not in (None, 443)
        or parsed.username
        or parsed.password
    ):
        raise UploadError("The Dreamina link is invalid.")

    bridge_query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    thirdparty_ids = [
        value
        for key, value in bridge_query
        if key.casefold() == "thirdparty_id" and value
    ]
    if len(thirdparty_ids) != 1:
        raise UploadError("The Dreamina bridge link must contain one thirdparty_id.")

    query = [
        (key, value)
        for key, value in bridge_query
        if key.casefold() not in DCC_TRANSFER_QUERY_KEYS
    ]
    query.extend(
        [
            ("channel", "blender"),
            ("thirdparty_id", thirdparty_ids[0]),
            ("target", open_target),
            ("transport_id", transport_id),
        ]
    )
    return urllib.parse.urlunparse(
        parsed._replace(
            path=DCC_IMPORT_PATH,
            query=urllib.parse.urlencode(query),
            fragment="",
        )
    )


def _start_python_bridge(video_path, prompt, target_url):
    if not video_path or not os.path.exists(video_path):
        raise UploadError("Video file does not exist: {0}".format(video_path or ""))

    token = secrets.token_urlsafe(24)
    ttl_seconds = float(os.environ.get("JIMENG_LOCAL_BRIDGE_TTL_MS") or 0) / 1000.0
    if ttl_seconds <= 0:
        ttl_seconds = DEFAULT_TTL_SECONDS
    close_after_download_seconds = float(
        os.environ.get("JIMENG_LOCAL_BRIDGE_CLOSE_AFTER_DOWNLOAD_MS") or 0
    ) / 1000.0
    if close_after_download_seconds <= 0:
        close_after_download_seconds = DEFAULT_CLOSE_AFTER_DOWNLOAD_SECONDS
    expires_at = _now_seconds() + ttl_seconds
    prompt_text = prompt or ""

    class LocalBridgeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            return

        def _write_cors(self):
            origin = self.headers.get("Origin", "")
            if _allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")

        def _send_json(self, status_code, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self._write_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self._write_cors()
            self.end_headers()

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path or "")
            query = urllib.parse.parse_qs(parsed.query)
            if (query.get("token") or [""])[0] != token:
                self._send_json(403, {"status": "failed", "code": "INVALID_TOKEN"})
                return
            lease_valid, lease_generation = self.server.jimeng_lease_snapshot()
            if not lease_valid:
                self._send_json(410, {"status": "failed", "code": "TOKEN_EXPIRED"})
                self.server.schedule_shutdown(0, expected_generation=lease_generation)
                return
            _remember_local_bridge_spec(
                self.server.jimeng_redirect_url,
                self.server.jimeng_bridge_spec,
            )
            if parsed.path in ("/resouce_info", "/resource_info"):
                port = int(getattr(self.server, "server_port", 0) or 0)
                self._send_json(
                    200,
                    {
                        "file_url": "http://{0}:{1}/file?token={2}".format(
                            self.server.jimeng_public_hostname,
                            port,
                            urllib.parse.quote(token),
                        ),
                        "prompt": prompt_text,
                    },
                )
                return
            if parsed.path != "/file":
                self._send_json(404, {"status": "failed", "code": "NOT_FOUND"})
                return
            if not os.path.exists(video_path):
                self._send_json(404, {"status": "failed", "code": "FILE_NOT_FOUND"})
                return

            self.send_response(200)
            self._write_cors()
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(os.path.getsize(video_path)))
            self.send_header("Content-Disposition", _content_disposition(video_path))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(video_path, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)
            self.server.schedule_shutdown(
                close_after_download_seconds,
                expected_generation=lease_generation,
            )

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LocalBridgeHandler)
    shutdown_lock = threading.RLock()
    shutdown_state = {
        "timer": None,
        "generation": 0,
        "expires_at": expires_at,
    }

    def close_server(generation):
        with shutdown_lock:
            # cancel() cannot stop a Timer callback that is already queued.
            # Only the newest lease generation is allowed to close the server.
            if (
                generation != shutdown_state["generation"]
                or getattr(server, "jimeng_closing", False)
            ):
                return
            server.jimeng_closing = True
            shutdown_state["timer"] = None
        with _LOCAL_BRIDGES_LOCK:
            try:
                _LOCAL_BRIDGES.remove(server)
            except ValueError:
                pass
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass

    def schedule_shutdown(delay_seconds, expected_generation=None, renewed_expires_at=None):
        with shutdown_lock:
            if getattr(server, "jimeng_closing", False):
                return False
            if (
                expected_generation is not None
                and expected_generation != shutdown_state["generation"]
            ):
                # A file request that began before renew_lease() must not replace
                # the renewed TTL with its close-after-download timer.
                return False
            timer = shutdown_state.get("timer")
            shutdown_state["generation"] += 1
            generation = shutdown_state["generation"]
            if renewed_expires_at is not None:
                shutdown_state["expires_at"] = renewed_expires_at
                server.jimeng_expires_at = renewed_expires_at
            if timer:
                timer.cancel()
            next_timer = threading.Timer(
                max(0.0, float(delay_seconds)),
                close_server,
                args=(generation,),
            )
            next_timer.daemon = True
            shutdown_state["timer"] = next_timer
            next_timer.start()
            return True

    def lease_snapshot():
        with shutdown_lock:
            return (
                not getattr(server, "jimeng_closing", False)
                and _now_seconds() <= shutdown_state["expires_at"],
                shutdown_state["generation"],
            )

    def renew_lease():
        renewed_expires_at = _now_seconds() + ttl_seconds
        if not schedule_shutdown(
            ttl_seconds,
            renewed_expires_at=renewed_expires_at,
        ):
            return None
        return renewed_expires_at

    port = int(server.server_port)
    public_hostname = _local_bridge_hostname(target_url)
    resource_info_url = "http://{0}:{1}/resouce_info?token={2}".format(
        public_hostname,
        port,
        urllib.parse.quote(token),
    )
    redirect_url = _make_redirect_url(target_url, resource_info_url)
    server.schedule_shutdown = schedule_shutdown
    server.jimeng_lease_snapshot = lease_snapshot
    server.jimeng_renew_lease = renew_lease
    server.jimeng_redirect_url = redirect_url
    server.jimeng_public_hostname = public_hostname
    server.jimeng_expires_at = expires_at
    server.jimeng_closing = False
    server.jimeng_bridge_spec = {
        "video_path": video_path,
        "prompt": prompt_text,
        "target_url": target_url,
    }
    with _LOCAL_BRIDGES_LOCK:
        _LOCAL_BRIDGES.append(server)
    _remember_local_bridge_spec(redirect_url, server.jimeng_bridge_spec)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    schedule_shutdown(ttl_seconds)

    return {
        "status": "ready",
        "port": port,
        "pid": os.getpid(),
        "helper_pid": os.getpid(),
        "resource_info_url": resource_info_url,
        "redirect_url": redirect_url,
        "expires_at": int(expires_at * 1000),
        "video": video_path,
    }


def standardize_mp4(source_path, force=False):
    source_path = os.path.abspath(source_path)
    root, ext = os.path.splitext(source_path)
    if ext.lower() == ".mp4" and not force:
        return source_path

    target_path = root + "_jimeng_upload.mp4"
    arguments = [
        "-y",
        "-i",
        source_path,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-vf",
        "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_range=tv,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
        "-tag:v",
        "avc1",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        target_path,
    ]
    run_ffmpeg(arguments, output_path=target_path)
    return target_path


def _startup_kwargs():
    if sys.platform.startswith("win"):
        flags = 0
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP
        return {"creationflags": flags}
    return {"start_new_session": True}


def _format_bytes(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return "{0:.1f}{1}".format(value, unit) if unit != "B" else "{0}B".format(int(value))
        value /= 1024
    return "{0}B".format(size)


def _validate_file_size(video_path, max_file_size=None):
    if not max_file_size:
        return
    size = os.path.getsize(video_path)
    if size > int(max_file_size):
        raise UploadError(
            "Exported file is too large: {0} > {1}".format(
                _format_bytes(size),
                _format_bytes(int(max_file_size)),
            )
        )


def start_local_bridge(video_path, prompt, target_url, timeout_seconds=10, max_file_size=None):
    video_path = os.path.abspath(video_path)
    if not os.path.exists(video_path):
        raise UploadError("Video file does not exist: {0}".format(video_path))

    video_path = standardize_mp4(video_path)
    _validate_file_size(video_path, max_file_size)

    return _start_python_bridge(video_path, prompt, target_url)


def local_bridge_is_active(redirect_url):
    if not redirect_url:
        return False
    with _LOCAL_BRIDGES_LOCK:
        server = next(
            (
                item
                for item in _LOCAL_BRIDGES
                if getattr(item, "jimeng_redirect_url", "") == redirect_url
                and not getattr(item, "jimeng_closing", False)
            ),
            None,
        )
    if server is None:
        return False
    _remember_local_bridge_spec(
        redirect_url,
        getattr(server, "jimeng_bridge_spec", None),
    )
    return True


def _renew_local_bridge(redirect_url):
    if not redirect_url:
        return None
    with _LOCAL_BRIDGES_LOCK:
        server = next(
            (
                item
                for item in _LOCAL_BRIDGES
                if getattr(item, "jimeng_redirect_url", "") == redirect_url
                and not getattr(item, "jimeng_closing", False)
            ),
            None,
        )
    if server is None:
        return None
    expires_at = server.jimeng_renew_lease()
    if expires_at is None:
        return None
    _remember_local_bridge_spec(
        redirect_url,
        getattr(server, "jimeng_bridge_spec", None),
    )
    return expires_at


def ensure_local_bridge(
    redirect_url,
    video_path=None,
    prompt="",
    target_url=DEFAULT_TARGET_URL,
    max_file_size=None,
):
    """Reuse a live bridge or recreate an expired bridge for the same video."""
    renewed_expires_at = _renew_local_bridge(redirect_url)
    if renewed_expires_at is not None:
        return {
            "status": "ready",
            "redirect_url": redirect_url,
            "restarted": False,
            "expires_at": int(renewed_expires_at * 1000),
        }

    spec = _load_local_bridge_spec(redirect_url)

    if spec:
        result = _start_python_bridge(
            spec["video_path"],
            spec.get("prompt", ""),
            spec.get("target_url") or target_url,
        )
    else:
        if not video_path:
            raise UploadError("The previous local bridge expired and no video is available to restart it.")
        result = start_local_bridge(
            video_path,
            prompt,
            target_url,
            max_file_size=max_file_size,
        )

    result["restarted"] = True
    return result


def upload_video(video_path, prompt, target_url, timeout_seconds=10):
    return start_local_bridge(video_path, prompt, target_url, timeout_seconds)
