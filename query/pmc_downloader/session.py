"""Open an isolated visible Chrome profile or attach to an authorized browser."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
import socket
import subprocess
import sys


def _normalize(path: Path) -> str:
    return str(path).replace("/", "\\").rstrip("\\").lower()


def running_profile_port(profile: Path) -> int | None:
    """Return the debug port of a running Chrome using this exact profile dir, if any.

    Chrome hands off to an existing instance when the same --user-data-dir is
    already open, so a second launch silently exits and its debug port never
    opens. Detect that case and attach to the running instance instead.
    """
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
             "Where-Object { $_.CommandLine -notmatch '--type=' } | "
             "Select-Object -ExpandProperty CommandLine"],
            capture_output=True, text=True, timeout=15, errors="replace",
        ).stdout
    except Exception:
        return None
    target = _normalize(profile)
    for line in out.splitlines():
        m_udd = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', line)
        m_port = re.search(r'--remote-debugging-port=(\d+)', line)
        if not (m_udd and m_port):
            continue
        used = m_udd.group(1) or m_udd.group(2)
        if _normalize(Path(used)) == target:
            return int(m_port.group(1))
    return None


@contextmanager
def browser_session(args):
    from DrissionPage import Chromium, ChromiumOptions
    from .browser_support import open_bit_browser

    owner = not (args.debug_port or args.browser_id)
    options = ChromiumOptions()
    if args.debug_port:
        options.set_address(f"127.0.0.1:{int(args.debug_port)}")
        options.existing_only()
    elif args.browser_id:
        info = open_bit_browser(args.browser_id)
        if not info or not info.get("port"):
            raise RuntimeError("无法打开比特浏览器配置；请确认本地客户端已启动")
        options.set_address(f"127.0.0.1:{int(info['port'])}")
        options.existing_only()
    else:
        profile = Path(args.profile_dir).expanduser().resolve()
        profile.mkdir(parents=True, exist_ok=True)
        proxy = getattr(args, "proxy", None) or ""
        existing_port = running_profile_port(profile)
        if existing_port and not proxy:
            print(f"  该配置目录已有 Chrome 在运行（调试端口 {existing_port}），直接接入。", flush=True)
            options.set_address(f"127.0.0.1:{existing_port}")
            options.existing_only()
            owner = False
        else:
            if existing_port:
                # The requested profile is locked by another Chrome, which was
                # started without this proxy. Launch a separate profile so the
                # proxy flag actually applies instead of silently handing off.
                profile = profile.with_name(profile.name + "-proxy")
                profile.mkdir(parents=True, exist_ok=True)
                print(f"  配置目录已被占用，改用独立配置目录 {profile} 启动带代理的 Chrome。", flush=True)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            options.set_local_port(port)
            options.set_user_data_path(str(profile))
            if args.browser_path:
                options.set_browser_path(str(args.browser_path))
            if getattr(args, "headless", False):
                options.headless()
                options.set_argument("--no-sandbox")
                options.set_argument("--disable-dev-shm-usage")
            if proxy:
                options.set_argument("--proxy-server", proxy)
    browser = Chromium(options)
    page = None
    close_tab = True
    try:
        if args.tab_id:
            page = browser.get_tab(args.tab_id)
            close_tab = False
        else:
            page = browser.new_tab(background=False)
        yield page
    finally:
        if owner and not args.keep_browser:
            browser.quit()
        elif close_tab and page is not None and not args.keep_browser:
            page.close()
