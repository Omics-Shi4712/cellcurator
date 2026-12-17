"""Follow an ordinary attachment continuation once; solve reCAPTCHA via jfbym when configured."""
import os
import time

from . import captcha

# Read anchor metadata only. Never invoke a page event handler or follow a new URL.
INSPECT = r'''
const expected = arguments[0];
if (window.top !== window || location.href !== expected || document.contentType !== 'text/html') return 'other_page';
const label = a => (a.innerText || '').trim().toLowerCase();
const anchors = [...document.querySelectorAll('a[href]')].filter(a => a.getClientRects().length && ['click here','点击此处','继续下载','continue download'].includes(label(a)));
const exact = anchors.filter(a => a.href === expected && !a.hasAttribute('onclick') && !a.closest('form') && (!a.target || a.target === '_self') && !a.getAttribute('href').startsWith('#'));
if (/captcha|checking your browser|检查您的浏览器|verify you are human/i.test(document.title) || document.querySelector('[data-sitekey],iframe[src*="captcha"],iframe[src*="challenges.cloudflare.com"]')) return 'verification_page';
return anchors.length === 1 && exact.length === 1 ? 'ordinary_link' : 'no_confirmed_link';
'''


def wait_for_attachment(page, url, ready, timeout, *, clock=time.monotonic, sleep=time.sleep):
    start = clock(); deadline = start + timeout
    followed = False; captcha_attempts = 0; last_captcha_attempt = 0.0; last = 'waiting'
    while True:
        if ready(): return True, last
        now = clock()
        if now >= deadline: return False, last
        if now - start >= 5 and not followed:
            status = page.run_js(INSPECT, url)
            if status == 'ordinary_link':
                followed = True; last = 'followed_original_attachment_once'
                print('  已确认普通继续链接，打开原附件一次并等待。', flush=True)
                try:
                    page.get(url, timeout=max(.1, min(10, deadline-now)), retry=0)
                except Exception:
                    # Navigation can hand off to Chrome downloads. Do not retry.
                    last = 'continuation_navigation_interrupted'
            elif status == 'verification_page':
                if status != last:
                    last = status
                    print('  附件页要求浏览器验证，尝试打码平台自动处理…', flush=True)
                # 最多两次、间隔 30 秒；余额不足等永久错误直接放弃本轮。
                if (captcha_attempts < 2 and now - last_captcha_attempt >= 30
                        and os.environ.get('JFBYM_TOKEN', '').strip()):
                    captcha_attempts += 1
                    last_captcha_attempt = now
                    try:
                        captcha_token = captcha.solve(url, captcha.PMC_SITEKEY,
                                                      max_wait=min(180, max(10, deadline - clock())))
                        captcha.inject_token(page, captcha_token)
                        last = 'captcha_token_injected'
                        print('  已注入打码 token，等待页面重定向…', flush=True)
                        # 给页面最多 10 秒完成重定向后再继续正常轮询
                        redirect_deadline = clock() + 10
                        while clock() < redirect_deadline:
                            if ready(): return True, 'captcha_token_injected_and_ready'
                            sleep(1)
                    except Exception as exc:
                        last = f'captcha_solve_failed: {exc}'
                        print(f'  打码失败：{exc}', flush=True)
                        if captcha.is_permanent_error(exc):
                            captcha_attempts = 2
                            print('  打码平台返回永久性错误（如余额不足），本轮不再尝试打码。', flush=True)
            elif status != last:
                last = status
        sleep(min(1, max(0, deadline-clock())))
