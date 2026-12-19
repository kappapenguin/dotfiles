"""Unit tests for the setup.py facade / dotsetup package CLI (Python 3.12+, stdlib only)."""

import contextlib
import errno
import http.client
import http.server
import importlib.util
import io
import json
import os
import tempfile
import threading
import types
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_PATH = REPO_ROOT / "setup.py"
_UNSET = object()


def load_setup_module():
    spec = importlib.util.spec_from_file_location("setup_under_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SETUP = load_setup_module()


def make_defaults(model="demo/model"):
    return {
        "model": model,
        "formatter": True,
        "tool_output": {"max_lines": 10},
        "agents": {"title": {"model": "title/model"}},
        "commands": {
            "learn": {"description": "Learn", "template": "Load `learn`. $ARGUMENTS"}
        },
    }


def make_models(
    worker_model="demo/worker",
    review_model="demo/review",
    title_model="demo/title",
    fallbacks=None,
    forbidden=None,
):
    return {
        "worker": {
            "provider": "opencode",
            "model": worker_model,
        },
        "review": {
            "provider": "opencode",
            "model": review_model,
            "variant": "high",
        },
        "title": {"model": title_model},
        "fallbacks": list(fallbacks if fallbacks is not None else ["demo/free"]),
        "forbidden": list(forbidden if forbidden is not None else [r"forbidden-pro"]),
    }


def make_mcp():
    return {
        "demo-local": {
            "command": "npx",
            "args": ["-y", "demo-mcp@latest"],
            "env": {"DEMO_MCP_MODE": "read-only"},
            "requires_env": ["TEST_DEMO_MCP_TOKEN"],
        },
        "demo-remote": {
            "url": "${TEST_DEMO_MCP_URL}/mcp",
            "headers": {"Authorization": "Bearer ${TEST_DEMO_MCP_TOKEN}"},
            "requires_env": ["TEST_DEMO_MCP_URL", "TEST_DEMO_MCP_TOKEN"],
        },
    }


def make_stub_module(name, status="[OK]", detail="detail"):
    return {
        "name": name,
        "desc": name,
        "sync": lambda _home, _check, _skip: (
            status != "[ERROR]",
            [(name, "target", status, detail)],
        ),
        "validate": lambda _home, _assert, _opts=None: None,
    }


def _proc_result(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


_LINK_DENIED_WINERRORS = (5, 1314)


def _link_permission_denied(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if getattr(exc, "winerror", None) in _LINK_DENIED_WINERRORS:
        return True
    return getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM)


def create_dir_link_or_skip(test, target, link_path):
    try:
        SETUP.create_dir_link(target, link_path)
    except OSError as exc:
        cause = exc.__cause__
        if _link_permission_denied(exc) and (
            cause is None or _link_permission_denied(cause)
        ):
            test.skipTest(f"OS/user cannot create junction or symlink: {exc}")
        raise


def symlink_or_skip(test, target, link_path):
    try:
        os.symlink(target, link_path)
    except OSError as exc:
        if _link_permission_denied(exc):
            test.skipTest(f"OS/user cannot create symlink: {exc}")
        raise


class _TempWorkspaceMixin:
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("XDG_DATA_HOME", None)
        reg_patch = mock.patch.object(SETUP, "_read_windows_user_env", return_value={})
        reg_patch.start()
        self.addCleanup(reg_patch.stop)

    def make_temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def xdg_env(self, home):
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})

    @contextlib.contextmanager
    def dotagents_env(self, root, home):
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            with self.xdg_env(home):
                yield

    @contextlib.contextmanager
    def captured_stdio(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            yield stdout, stderr

    def make_dotagents_workspace(self, models_obj=None, mcp_obj=None):
        base = self.make_temp_dir()
        root = base / "repo"
        home = base / "home"
        root.mkdir()
        home.mkdir()
        agents = root / "dotagents" / ".agents"
        (agents / "rules").mkdir(parents=True)
        (agents / "rules" / "agent-mode.md").write_text(
            "---\ntrigger: always_on\n---\n\n- Resolve the mode first.\n",
            encoding="utf-8",
        )
        (agents / "skills" / "existing-skill").mkdir(parents=True)
        (agents / "models.json").write_text(
            json.dumps(models_obj if models_obj is not None else make_models()),
            encoding="utf-8",
        )
        (agents / "mcp.json").write_text(
            json.dumps(mcp_obj if mcp_obj is not None else make_mcp()),
            encoding="utf-8",
        )
        (agents / "opencode.defaults.json").write_text(
            json.dumps(make_defaults()), encoding="utf-8"
        )
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        self.addCleanup(self._cleanup_link, home / ".claude" / "skills")
        return root, home

    def _cleanup_link(self, path):
        if SETUP.is_link_or_junction(path) or os.path.lexists(path):
            try:
                SETUP.remove_link(path)
            except OSError:
                pass

    def require_link_creation(self):
        probe = self.make_temp_dir()
        target, link_path = probe / "target", probe / "link"
        target.mkdir()
        create_dir_link_or_skip(self, target, link_path)
        self._cleanup_link(link_path)

    def _enter_run_main_patches(
        self,
        stack,
        root,
        state_path,
        home,
        which,
        run_git,
        run_subprocess,
        mods,
        patch_root,
    ):
        stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", state_path))
        if patch_root:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
        if mods is not None:
            stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
            stack.enter_context(
                mock.patch.object(SETUP, "MODULE_MAP", {m["name"]: m for m in mods})
            )
        stack.enter_context(
            mock.patch.object(
                SETUP, "get_home_dir", return_value=root if home is _UNSET else home
            )
        )
        if which is not _UNSET:
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=which)
            )
        if run_git is not _UNSET:
            side = (
                {"side_effect": run_git}
                if callable(run_git)
                else {"return_value": run_git}
            )
            stack.enter_context(mock.patch.object(SETUP, "_run_git", **side))
        if run_subprocess is not _UNSET:
            stack.enter_context(
                mock.patch.object(SETUP.subprocess, "run", side_effect=run_subprocess)
            )

    def run_main(
        self,
        argv,
        root,
        mods=None,
        *,
        state=_UNSET,
        home=_UNSET,
        which=_UNSET,
        run_git=_UNSET,
        run_subprocess=_UNSET,
        patch_root=False,
    ):
        state_path = root / ".dotfiles-state.json"
        if state is not _UNSET and state is not None:
            state_path.write_text(json.dumps(state), encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            self._enter_run_main_patches(
                stack,
                root,
                state_path,
                home,
                which,
                run_git,
                run_subprocess,
                mods,
                patch_root,
            )
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(argv)
        saved = (
            json.loads(state_path.read_text(encoding="utf-8"))
            if state_path.is_file()
            else None
        )
        return types.SimpleNamespace(
            code=code, stdout=stdout.getvalue(), stderr=stderr.getvalue(), state=saved
        )


class _ToolchainMixin:
    def require_sh(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        return sh_exe


class _LocalStubHandler(http.server.BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(b'{"loaded": true}', "application/json")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = (
            b'data: {"choices":[{"delta":{"content":"hi"}}],'
            b'"usage":{"completion_tokens":2}}\n\n'
            b"data: [DONE]\n\n"
        )
        self._send(body, "text/event-stream")

    def log_message(self, format, *args):
        pass


@contextlib.contextmanager
def local_http_host():
    server = http.server.HTTPServer(("127.0.0.1", 0), _LocalStubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
