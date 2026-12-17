"""jfbym 打码平台对接 — reCAPTCHA Enterprise（PMC 附件页）自动识别。

2026-12-11 实测确认的接口事实：
  创建任务 POST http://api.jfbym.com/api/YmServer/funnelApi
    参数 {"token","type":"40010","googlekey","pageurl","enterprise":1,"invisible":1,"data-s"}
    成功返回 {"code":10000,"data":{"captchaId":"...","recordId":"...","unique_code":"..."}}
  取结果 POST http://api.jfbym.com/api/YmServer/funnelApiResult
    参数 {"token","captchaId","recordId"}
    处理中 {"code":10001,"data":[]}
    成功   {"code":10001,"data":{"data":"<token>"}}
    已结束 {"code":10010,"data":[]}

PMC 页面事实（sitekey_probe_20261210/page.html）：
  data-sitekey = 6LcWVREsAAAAAM_wKdeto88B7lW8itjuq79Rvmj8
  data-size    = invisible  → invisible=1
  data-callback= onSuccess  → 成功后页面轮询 recaptcha-*-e cookie 并 reload
  data-s       = 每次页面加载随机，必须从当前页面读取
"""
from __future__ import annotations

import os
import re
import time

import requests

FUNNEL_API = "http://api.jfbym.com/api/YmServer/funnelApi"
RESULT_API = "http://api.jfbym.com/api/YmServer/funnelApiResult"

PMC_SITEKEY = "6LcWVREsAAAAAM_wKdeto88B7lW8itjuq79Rvmj8"

# 从当前验证页读取 data-s；页面没有时返回空串
READ_DATA_S_JS = r"""
const el = document.querySelector('[data-sitekey]');
return el ? (el.getAttribute('data-s') || '') : '';
"""

# 把打码 token 写回验证页并触发页面自身的成功回调。
# PMC 验证页的 reCAPTCHA 声明了 data-callback="onSuccess"：onSuccess 会轮询
# recaptcha-ca-e / recaptcha-fastly-e 等 cookie，成功后 location.reload(true)。
INJECT_JS = r"""
const token = String(arguments[0] || '');
if (!token) return 'empty_token';
let filled = 0;
for (const el of document.querySelectorAll(
    'textarea[name="g-recaptcha-response"], textarea#g-recaptcha-response, input[name="g-recaptcha-response"]')) {
  el.value = token;
  el.innerHTML = token;
  filled += 1;
  try {
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  } catch (e) {}
}
try {
  if (typeof window.onSuccess === 'function') {
    window.onSuccess(token);
    return 'called_onSuccess:filled=' + filled;
  }
} catch (e) {}
try {
  const cfg = window.___grecaptcha_cfg;
  if (cfg && cfg.clients) {
    for (const id of Object.keys(cfg.clients)) {
      const client = cfg.clients[id];
      for (const key of Object.keys(client)) {
        const entry = client[key];
        if (entry && typeof entry.callback === 'function') {
          entry.callback(token);
          return 'called_client_callback:filled=' + filled;
        }
      }
    }
  }
} catch (e) {}
return 'injected_only:filled=' + filled;
"""


class CaptchaError(RuntimeError):
    pass


PERMANENT_CODES = {10002}  # 10002 = 余额不足；重试没有意义


def is_permanent_error(exc: Exception) -> bool:
    """True when retrying the same platform call cannot succeed (e.g. no balance)."""
    text = str(exc)
    if "余额不足" in text:
        return True
    match = re.search(r"'code':\s*(\d+)", text)
    return bool(match and int(match.group(1)) in PERMANENT_CODES)


def _token() -> str:
    t = os.environ.get("JFBYM_TOKEN", "").strip()
    if not t:
        raise CaptchaError("JFBYM_TOKEN environment variable not set")
    return t


def create_task(page_url: str, sitekey: str = PMC_SITEKEY, *,
                token: str | None = None,
                data_s: str = "",
                invisible: int = 1,
                enterprise: int = 1,
                timeout: float = 20) -> tuple[str, str]:
    """提交任务，返回 (captchaId, recordId)。"""
    payload = {
        "token": token or _token(),
        "type": "40010",           # reCAPTCHA V2 / Enterprise
        "googlekey": sitekey,
        "pageurl": page_url,
        "enterprise": enterprise,
        "invisible": invisible,
        "data-s": data_s,
    }
    resp = requests.post(FUNNEL_API, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 10000:
        raise CaptchaError(f"create_task failed: {data}")
    info = data.get("data") or {}
    captcha_id = str(info.get("captchaId") or "")
    record_id = str(info.get("recordId") or "")
    if not captcha_id or not record_id:
        raise CaptchaError(f"create_task missing captchaId/recordId: {data}")
    return captcha_id, record_id


def wait_result(captcha_id: str, record_id: str, *,
                token: str | None = None,
                poll_interval: float = 3,
                max_wait: float = 120,
                timeout: float = 20) -> str:
    """轮询直到拿到 token 字符串，或超时抛出 CaptchaError。"""
    deadline = time.monotonic() + max_wait
    while True:
        time.sleep(poll_interval)
        if time.monotonic() > deadline:
            raise CaptchaError(f"wait_result timeout after {max_wait}s (captchaId={captcha_id})")
        resp = requests.post(RESULT_API,
                             json={"token": token or _token(),
                                   "captchaId": captcha_id,
                                   "recordId": record_id},
                             timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        code = data.get("code")
        if code == 10001:
            result = (data.get("data") or {}).get("data", "")
            if result:
                return result          # 识别成功
            continue                   # 仍在处理
        if code == 10009:
            continue                   # 结果准备中，继续轮询
        if code == 10004:
            continue                   # 平台侧网络拥塞，稍后重试
        if code == 10010:
            raise CaptchaError(f"任务已结束但没有拿到 token: {data}")
        raise CaptchaError(f"wait_result error: {data}")


def solve(page_url: str, sitekey: str = PMC_SITEKEY, *,
          token: str | None = None,
          data_s: str = "",
          invisible: int = 1,
          poll_interval: float = 3,
          max_wait: float = 120) -> str:
    """提交任务并等待，返回 reCAPTCHA token 字符串。"""
    captcha_id, record_id = create_task(
        page_url, sitekey, token=token, data_s=data_s, invisible=invisible)
    print(f"  [captcha] 任务已提交 captchaId={captcha_id}，等待打码平台返回…", flush=True)
    result = wait_result(captcha_id, record_id, token=token,
                         poll_interval=poll_interval, max_wait=max_wait)
    print(f"  [captcha] 收到 token（{len(result)} 字节）", flush=True)
    return result


def solve_from_page(page, page_url: str, sitekey: str = PMC_SITEKEY, **kwargs) -> str:
    """从当前验证页读取 data-s 后提交任务。"""
    try:
        data_s = page.run_js(READ_DATA_S_JS) or ""
    except Exception:
        data_s = ""
    return solve(page_url, sitekey, data_s=str(data_s), **kwargs)


def inject_token(page, captcha_token: str) -> str:
    """把打码 token 写入验证页并触发页面成功回调；返回页面脚本报告的状态。"""
    if not captcha_token:
        raise CaptchaError("empty captcha token")
    try:
        return str(page.run_js(INJECT_JS, captcha_token) or "")
    except Exception as exc:
        raise CaptchaError(f"inject_token failed: {exc}") from exc
