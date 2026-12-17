"""
浏览器工具模块 - 提供比特浏览器连接和 Cloudflare 验证处理

功能：
1. 比特浏览器的创建、打开、关闭、连接
2. Cloudflare 五秒盾自动验证
3. 可被多个脚本复用

使用前请确保：
1. 已安装 DrissionPage: pip install DrissionPage
2. 已安装 requests: pip install requests
3. 比特浏览器客户端已启动（端口54345）
"""

from DrissionPage import ChromiumPage, ChromiumOptions
import requests
import json
import os
import time
from pathlib import Path

# 比特浏览器配置
BIT_BROWSER_URL = "http://127.0.0.1:54345"
BIT_HEADERS = {'Content-Type': 'application/json'}

# 全局代理配置（存储当前使用的代理）
_CURRENT_PROXY_CONFIG = None
BROWSER_UTILS_VERSION = "2026-06-18-cf-success-detect-v6"


def get_browser_utils_runtime_info():
    return (
        f"browser_utils version={BROWSER_UTILS_VERSION}; "
        f"file={Path(__file__).resolve()}"
    )


def page_looks_blocked(page):
    title = (getattr(page, "title", "") or "").lower()
    html = (getattr(page, "html", "") or "").lower()
    combined = f"{title} {html}"
    search_result_markers = [
        "search results",
        "search-results",
        "articles & chapters",
        "your search did not return any results",
        "refine search",
    ]
    hard_challenge_markers = [
        "checking your browser",
        "just a moment",
        "verify you are human",
        "正在进行安全验证",
        "请验证您是真人",
        "请稍候",
    ]
    if (
        "arthroscopyjournals.onlinelibrary.wiley.com/action/dosearch" in (getattr(page, "url", "") or "").lower()
        and any(marker in combined for marker in search_result_markers)
        and not any(marker in combined for marker in hard_challenge_markers)
    ):
        return False

    blocked_markers = [
        "checking your browser",
        "just a moment",
        "verify you are human",
        "正在进行安全验证",
        "请验证您是真人",
        "请稍候",
        "noindex,nofollow",
    ]
    return any(marker in title or marker in html for marker in blocked_markers)


def page_has_clickable_cloudflare_checkbox(page):
    try:
        div = page.ele("x:/html/body/div[1]/div/div[1]/div/div", timeout=0.5)
        if not div:
            return False
        iframe = div.sr("t:iframe")
        if not iframe:
            return False
        e2 = iframe.ele("t:body")
        if not e2:
            return False
        return bool(e2.sr("@type=checkbox"))
    except Exception:
        return False


def click_cloudflare_shadow_checkbox(page):
    try:
        div = page.ele("x:/html/body/div[1]/div/div[1]/div/div", timeout=0.5)
        if not div:
            return False
        iframe = div.sr("t:iframe")
        if not iframe:
            return False
        body = iframe.ele("t:body")
        if not body:
            return False
        checkbox = body.sr("@type=checkbox")
        if not checkbox:
            return False
        checkbox.click()
        return True
    except Exception:
        return False


def _iter_page_and_frames(page, max_depth=2):
    """Yield the page and any iframe contexts DrissionPage can expose."""
    seen = set()

    def walk(context, label, depth):
        marker = id(context)
        if marker in seen:
            return
        seen.add(marker)
        yield label, context

        if depth >= max_depth:
            return

        get_frames = getattr(context, "get_frames", None)
        if not callable(get_frames):
            return

        try:
            frames = get_frames(timeout=0.5) or []
        except Exception:
            frames = []

        for index, frame in enumerate(frames, 1):
            yield from walk(frame, f"{label}.frame[{index}]", depth + 1)

    yield from walk(page, "page", 0)


def _click_verification_text_checkbox_in_context(context):
    script = """
return (function() {
  const targetText = '请验证您是真人';
  const roots = [document];
  const elements = [];
  const seen = new Set();

  while (roots.length) {
    const root = roots.shift();
    let rootElements = [];
    try {
      rootElements = Array.from(root.querySelectorAll('*'));
    } catch (error) {
      rootElements = [];
    }

    for (const el of rootElements) {
      if (seen.has(el)) continue;
      seen.add(el);
      elements.push(el);
      if (el.shadowRoot) roots.push(el.shadowRoot);
    }
  }

  const anchors = elements.filter((el) => {
    const text = (el.textContent || '').trim();
    const hasClass = el.classList && el.classList.contains('HfTQ0');
    return hasClass && text.includes(targetText);
  });

  const fallbackAnchors = anchors.length ? anchors : elements.filter((el) => {
    const text = (el.textContent || '').trim();
    return text === targetText || text.includes(targetText);
  });

  const anchor = fallbackAnchors[0];
  const checkboxes = elements.filter((el) => {
    try {
      return el.matches && el.matches('input[type="checkbox"]');
    } catch (error) {
      return false;
    }
  });

  if (!anchor) {
    return {
      clicked: false,
      reason: 'verification_text_not_found',
      anchorCount: 0,
      checkboxCount: checkboxes.length
    };
  }

  if (!checkboxes.length) {
    return {
      clicked: false,
      reason: 'checkbox_not_found',
      anchorCount: fallbackAnchors.length,
      checkboxCount: 0
    };
  }

  const anchorRect = anchor.getBoundingClientRect();
  const anchorCenterX = anchorRect.left + (anchorRect.width / 2);
  const scored = checkboxes
    .map((el) => {
      const rect = el.getBoundingClientRect();
      const checkboxCenterX = rect.left + (rect.width / 2);
      const above = rect.bottom <= anchorRect.top + 24;
      const verticalGap = above ? (anchorRect.top - rect.bottom) : Math.abs(rect.top - anchorRect.bottom);
      const horizontalGap = Math.abs(checkboxCenterX - anchorCenterX);
      return { el, rect, above, verticalGap, horizontalGap, area: rect.width * rect.height };
    })
    .sort((a, b) => {
      if (a.above !== b.above) return a.above ? -1 : 1;
      if (a.verticalGap !== b.verticalGap) return a.verticalGap - b.verticalGap;
      if (a.horizontalGap !== b.horizontalGap) return a.horizontalGap - b.horizontalGap;
      return b.area - a.area;
    });

  const selected = scored[0];
  if (!selected || !selected.el) {
    return {
      clicked: false,
      reason: 'checkbox_candidate_empty',
      anchorCount: fallbackAnchors.length,
      checkboxCount: checkboxes.length
    };
  }

  const checkbox = selected.el;
  try {
    checkbox.scrollIntoView({ block: 'center', inline: 'center' });
  } catch (error) {}

  const rect = checkbox.getBoundingClientRect();
  const rectInfo = {
    left: rect.left,
    top: rect.top,
    width: rect.width,
    height: rect.height
  };

  try {
    checkbox.focus({ preventScroll: true });
  } catch (error) {}

  const x = rect.left + (rect.width / 2);
  const y = rect.top + (rect.height / 2);
  const eventInit = {
    bubbles: true,
    cancelable: true,
    composed: true,
    view: window,
    clientX: x,
    clientY: y,
    button: 0,
    buttons: 1
  };

  try {
    checkbox.dispatchEvent(new PointerEvent('pointerover', eventInit));
    checkbox.dispatchEvent(new PointerEvent('pointermove', eventInit));
    checkbox.dispatchEvent(new PointerEvent('pointerdown', eventInit));
    checkbox.dispatchEvent(new MouseEvent('mouseover', eventInit));
    checkbox.dispatchEvent(new MouseEvent('mousemove', eventInit));
    checkbox.dispatchEvent(new MouseEvent('mousedown', eventInit));
    checkbox.dispatchEvent(new PointerEvent('pointerup', { ...eventInit, buttons: 0 }));
    checkbox.dispatchEvent(new MouseEvent('mouseup', { ...eventInit, buttons: 0 }));
    checkbox.click();
    checkbox.dispatchEvent(new MouseEvent('click', { ...eventInit, buttons: 0 }));
    return {
      clicked: true,
      reason: 'clicked',
      anchorCount: fallbackAnchors.length,
      checkboxCount: checkboxes.length,
      checkboxRect: rectInfo
    };
  } catch (error) {
    return {
      clicked: false,
      reason: 'click_error: ' + error.message,
      anchorCount: fallbackAnchors.length,
      checkboxCount: checkboxes.length,
      checkboxRect: rectInfo
    };
  }
})();
"""
    result = context.run_js(script)
    if result is True:
        return {"clicked": True, "reason": "clicked"}
    if isinstance(result, dict):
        return result
    return {"clicked": bool(result), "reason": f"unexpected_result:{result!r}"}


def click_cloudflare_checkbox_via_verification_text(page, diagnostics=None):
    try:
        for label, context in _iter_page_and_frames(page):
            try:
                result = _click_verification_text_checkbox_in_context(context)
                if diagnostics is not None:
                    diagnostics.append({
                        "method": "verification_text",
                        "context": label,
                        "context_obj": context,
                        "result": result,
                    })
                if result.get("clicked"):
                    return True
            except Exception as e:
                if diagnostics is not None:
                    diagnostics.append({
                        "method": "verification_text",
                        "context": label,
                        "context_obj": context,
                        "error": str(e),
                    })
                continue
    except Exception:
        return False

    return False


def _context_page_offset(context):
    frame_ele = getattr(context, "frame_ele", None)
    if not frame_ele:
        return 0, 0

    try:
        location = getattr(frame_ele.rect, "location", None)
        if location:
            return location[0], location[1]
    except Exception:
        pass

    try:
        viewport_location = getattr(frame_ele.rect, "viewport_location", None)
        if viewport_location:
            return viewport_location[0], viewport_location[1]
    except Exception:
        pass

    return 0, 0


def click_cloudflare_checkbox_coordinates_from_diagnostics(page, diagnostics):
    for item in diagnostics:
        result = item.get("result") or {}
        rect = result.get("checkboxRect")
        context = item.get("context_obj")
        if not rect or context is None:
            continue

        offset_x, offset_y = _context_page_offset(context)
        x = offset_x + rect["left"] + rect["width"] / 2
        y = offset_y + rect["top"] + rect["height"] / 2
        if click_point(page, x, y):
            return True

    return False


def click_cloudflare_checkbox_via_drission_frames(page, diagnostics=None):
    locators = [
        'xpath:(//span[contains(@class, "HfTQ0") and contains(., "请验证您是真人")]/preceding::input[@type="checkbox"])[last()]',
        'xpath://input[@type="checkbox"]',
    ]

    for label, context in _iter_page_and_frames(page):
        for locator in locators:
            checkbox = None
            try:
                checkbox = context.ele(locator, timeout=0.5)
                found = bool(checkbox)
                if diagnostics is not None:
                    diagnostics.append({
                        "method": "drission_frame_locator",
                        "context": label,
                        "locator": locator,
                        "found": found,
                    })
                if not checkbox:
                    continue

                checkbox.click()
                return True
            except Exception as e:
                if diagnostics is not None:
                    diagnostics.append({
                        "method": "drission_frame_locator",
                        "context": label,
                        "locator": locator,
                        "error": str(e),
                    })
                try:
                    if checkbox:
                        checkbox.click(by_js=True)
                        return True
                except Exception:
                    pass
                continue

    return False


def summarize_cloudflare_diagnostics(diagnostics):
    if not diagnostics:
        return "无诊断信息"

    parts = []
    for item in diagnostics[:8]:
        method = item.get("method", "?")
        context = item.get("context", "?")
        if "error" in item:
            detail = f"error={item['error']}"
        elif item.get("method") == "verification_text":
            result = item.get("result") or {}
            detail = (
                f"reason={result.get('reason')}, "
                f"anchors={result.get('anchorCount')}, "
                f"checkboxes={result.get('checkboxCount')}"
            )
        else:
            detail = f"found={item.get('found')}"
        parts.append(f"{method}@{context}({detail})")

    if len(diagnostics) > len(parts):
        parts.append(f"... 共{len(diagnostics)}条")
    return "; ".join(parts)


def click_point(page, x, y):
    try:
        page._run_cdp(
            "Input.dispatchMouseEvent",
            type="mouseMoved",
            x=x,
            y=y,
            button="none",
        )
        page._run_cdp(
            "Input.dispatchMouseEvent",
            type="mousePressed",
            x=x,
            y=y,
            button="left",
            clickCount=1,
        )
        page._run_cdp(
            "Input.dispatchMouseEvent",
            type="mouseReleased",
            x=x,
            y=y,
            button="left",
            clickCount=1,
        )
        return True
    except Exception:
        pass

    try:
        page.actions.move_to((x, y), duration=0).click()
        return True
    except Exception:
        try:
            page.actions.click((x, y))
            return True
        except Exception:
            return False


def page_looks_like_wiley_cloudflare_challenge(page):
    url = (getattr(page, "url", "") or "").lower()
    title = (getattr(page, "title", "") or "").lower()
    html = (getattr(page, "html", "") or "").lower()
    return (
        "arthroscopyjournals.onlinelibrary.wiley.com" in url
        and (
            "请稍候" in title
            or "正在进行安全验证" in html
            or "请验证您是真人" in html
        )
    )


def click_wiley_cloudflare_default_area(page, diagnostics=None):
    if not page_looks_like_wiley_cloudflare_challenge(page):
        return False

    try:
        point = page.run_js(
            """
return (function() {
  const roots = [document];
  const elements = [];
  const seen = new Set();

  while (roots.length) {
    const root = roots.shift();
    let rootElements = [];
    try {
      rootElements = Array.from(root.querySelectorAll('*'));
    } catch (error) {
      rootElements = [];
    }

    for (const el of rootElements) {
      if (seen.has(el)) continue;
      seen.add(el);
      elements.push(el);
      if (el.shadowRoot) roots.push(el.shadowRoot);
    }
  }

  const checkbox = elements.find((el) => {
    try {
      const rect = el.getBoundingClientRect();
      return el.matches && el.matches('input[type="checkbox"]') && rect.width > 8 && rect.height > 8;
    } catch (error) {
      return false;
    }
  });
  if (checkbox) {
    const rect = checkbox.getBoundingClientRect();
    return {
      x: rect.left + rect.width / 2,
      y: rect.top + rect.height / 2,
      width: rect.width,
      height: rect.height,
      reason: 'visible_checkbox'
    };
  }

  const textAnchor = elements
    .map((el) => {
      const rect = el.getBoundingClientRect();
      return {
        text: (el.textContent || '').trim(),
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height
      };
    })
    .find((item) => item.text.includes('请验证您是真人') && item.width > 20 && item.height > 10);
  if (textAnchor) {
    return {
      x: Math.max(8, textAnchor.left - 28),
      y: textAnchor.top + textAnchor.height / 2,
      width: textAnchor.width,
      height: textAnchor.height,
      reason: 'verification_text_anchor'
    };
  }

  const iframes = elements.filter((el) => el.tagName && el.tagName.toLowerCase() === 'iframe');
  const visibleFrames = iframes
    .map((el) => {
      const rect = el.getBoundingClientRect();
      const text = `${el.src || ''} ${el.title || ''} ${el.id || ''} ${el.className || ''}`.toLowerCase();
      return {
        x: rect.left + Math.max(26, Math.min(34, rect.width * 0.08)),
        y: rect.top + rect.height / 2,
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height,
        src: el.src || '',
        title: el.title || '',
        isChallenge: text.includes('cloudflare') || text.includes('challenge') || text.includes('turnstile'),
        reason: 'visible_iframe'
      };
    })
    .filter((item) => item.width >= 120 && item.height >= 40);

  const cloudflareFrame = visibleFrames.find((item) => item.isChallenge);
  if (cloudflareFrame) return { ...cloudflareFrame, reason: 'challenge_iframe' };

  const viewportWidth = window.innerWidth || document.documentElement.clientWidth || 0;
  const viewportHeight = window.innerHeight || document.documentElement.clientHeight || 0;
  const turnstileContainers = elements
    .map((el) => {
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      const text = (el.innerText || el.textContent || '').trim();
      const marker = `${el.id || ''} ${el.className || ''} ${el.getAttribute('name') || ''}`.toLowerCase();
      const childCount = el.children ? el.children.length : 0;
      return {
        el,
        tag: (el.tagName || '').toLowerCase(),
        marker,
        text,
        childCount,
        display: style.display,
        visibility: style.visibility,
        opacity: Number(style.opacity || 1),
        pointerEvents: style.pointerEvents,
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height,
        area: rect.width * rect.height
      };
    })
    .filter((item) => {
      if (item.tag !== 'div') return false;
      if (item.text) return false;
      if (item.display === 'none' || item.visibility === 'hidden' || item.opacity === 0) return false;
      if (item.width < 240 || item.height < 45 || item.height > 140) return false;
      if (item.left < -5 || item.top < 120) return false;
      if (viewportHeight && item.top > viewportHeight - 100) return false;
      if (viewportWidth && item.left > viewportWidth - 120) return false;
      return true;
    })
    .map((item) => {
      let score = 0;
      if (item.marker.includes('turnstile') || item.marker.includes('cf-') || item.marker.includes('challenge')) score += 60;
      if (item.childCount === 0) score += 35;
      if (item.width >= 300 && item.width <= 760) score += 15;
      if (item.height >= 55 && item.height <= 95) score += 15;
      if (item.top >= 180 && (!viewportHeight || item.top <= viewportHeight * 0.75)) score += 10;
      return { ...item, score };
    })
    .sort((a, b) => {
      if (a.score !== b.score) return b.score - a.score;
      return b.area - a.area;
    });

  if (turnstileContainers.length) {
    const item = turnstileContainers[0];
    return {
      x: item.left + Math.max(24, Math.min(36, item.width * 0.07)),
      y: item.top + item.height / 2,
      left: item.left,
      top: item.top,
      width: item.width,
      height: item.height,
      score: item.score,
      reason: 'turnstile_widget_container'
    };
  }

  const verificationHeading = elements
    .map((el) => {
      const rect = el.getBoundingClientRect();
      return {
        text: (el.textContent || '').trim(),
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height
      };
    })
    .find((item) => item.text.includes('正在进行安全验证') && item.width > 20 && item.height > 10);
  if (verificationHeading) {
    return {
      x: verificationHeading.left + 28,
      y: verificationHeading.top + verificationHeading.height + 128,
      width: verificationHeading.width,
      height: verificationHeading.height,
      reason: 'verification_heading_layout'
    };
  }

  // Wiley Cloudflare challenge layout is stable: card starts near x=247,
  // checkbox center is about x=275 and y=405 in viewport coordinates.
  return {
    x: Math.max(240, Math.min(window.innerWidth - 80, 275)),
    y: Math.max(320, Math.min(window.innerHeight - 160, 405)),
    reason: 'wiley_challenge_default',
    width: window.innerWidth,
    height: window.innerHeight
  };
})();
"""
        )
    except Exception as e:
        if diagnostics is not None:
            diagnostics.append({
                "method": "wiley_default_area",
                "error": str(e),
            })
        return False

    if not isinstance(point, dict):
        return False

    if diagnostics is not None:
        diagnostics.append({
            "method": "wiley_default_area",
            "context": "page",
            "found": True,
            "point": point,
        })

    x = point.get("x")
    y = point.get("y")
    if x is None or y is None:
        return False

    if click_point(page, x, y):
        print(
            "  [OK] clicked Wiley Cloudflare default area "
            f"({point.get('reason')}, x={x:.1f}, y={y:.1f})"
        )
        return True
    return False


def choose_cloudflare_click_candidate(candidates):
    """
    从候选元素中选出最像 Cloudflare 验证控件的一个。
    优先级：
    1. checkbox
    2. turnstile / cloudflare / challenge 相关 iframe
    3. 明确的按钮/继续/验证文本
    """
    if not candidates:
        return None

    def score(item):
        text = f"{item.get('text', '')} {item.get('title', '')} {item.get('src', '')}".lower()
        kind = (item.get("kind") or "").lower()
        tag = (item.get("tag") or "").lower()
        score_value = 0

        if item.get("type") == "checkbox" or kind == "checkbox":
            score_value += 100
        if "turnstile" in text or "cloudflare" in text or "challenge" in text:
            score_value += 50
        if tag == "iframe" or kind == "iframe":
            score_value += 20
        if any(word in text for word in ["continue", "verify", "proceed", "click", "human"]):
            score_value += 10
        if item.get("visible"):
            score_value += 5
        width = item.get("w") or item.get("width") or 0
        height = item.get("h") or item.get("height") or 0
        if width and height:
            score_value += min(width * height // 500, 10)

        return score_value

    return sorted(candidates, key=score, reverse=True)[0]


def choose_next_click_candidate(candidates, skipped_candidates):
    available = [item for item in candidates if item not in skipped_candidates]
    return choose_cloudflare_click_candidate(available)


def capture_cloudflare_diagnostics(page, label="cloudflare"):
    """
    记录当前 Cloudflare 阻塞页的诊断快照。
    返回截图路径（如果成功）和文本摘要。
    """
    try:
        debug_dir = Path("cloudflare_debug")
        debug_dir.mkdir(exist_ok=True)

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        shot_path = debug_dir / f"{label}_{timestamp}.png"
        page.get_screenshot(path=str(shot_path), full_page=True)

        text = ""
        try:
            text = page.run_js(
                "return document.body ? document.body.innerText.slice(0, 3000) : ''"
            ) or ""
        except Exception:
            text = ""

        summary = {
            "title": getattr(page, "title", ""),
            "url": getattr(page, "url", ""),
            "text": text,
            "screenshot": str(shot_path),
        }
        return summary
    except Exception as e:
        return {"error": str(e)}


def attempt_click_cloudflare_checkbox(page, show_diagnostics=False):
    """
    尝试点击 Cloudflare 验证控件。

    兼容三种常见情况：
    1. 主页面 / iframe / shadow DOM 中有“请验证您是真人”和 checkbox
    2. DrissionPage 能进入 iframe 后直接定位 checkbox
    3. 传统 shadow-root 路径
    4. iframe 元素本身可见但内部选择器不稳定，改用坐标点击
    """
    diagnostics = []
    try:
        verification_text_clicked = click_cloudflare_checkbox_via_verification_text(
            page,
            diagnostics=diagnostics,
        )
        if click_cloudflare_checkbox_coordinates_from_diagnostics(page, diagnostics):
            print("  [OK] clicked Cloudflare checkbox via frame coordinates")
            return True
        if verification_text_clicked:
            print("  [OK] clicked Cloudflare checkbox via verification text anchor")
            return True
        if click_cloudflare_checkbox_via_drission_frames(page, diagnostics=diagnostics):
            print("  [OK] clicked Cloudflare checkbox inside frame")
            return True
        if click_cloudflare_shadow_checkbox(page):
            print("  [OK] clicked Cloudflare checkbox via shadow root")
            return True

        candidates = []

        if page_has_clickable_cloudflare_checkbox(page):
            candidates.append({
                "kind": "checkbox",
                "tag": "input",
                "type": "checkbox",
                "text": "cloudflare checkbox",
                "visible": True,
            })

        for cb in page.eles('xpath://input[@type="checkbox"]', timeout=0.5) or []:
            try:
                candidates.append({
                    "kind": "checkbox",
                    "tag": "input",
                    "type": "checkbox",
                    "text": getattr(cb, "text", "") or "",
                    "visible": True,
                    "element": cb,
                })
            except Exception:
                continue

        for iframe in page.eles('tag:iframe', timeout=0.5) or []:
            try:
                candidates.append({
                    "kind": "iframe",
                    "tag": "iframe",
                    "src": iframe.attr("src") or "",
                    "title": iframe.attr("title") or "",
                    "visible": True,
                    "element": iframe,
                })
            except Exception:
                continue

        skipped_candidates = []
        while True:
            selected = choose_next_click_candidate(candidates, skipped_candidates)
            if not selected:
                break

            element = selected.get("element")
            if selected.get("kind") == "checkbox":
                if element is None:
                    skipped_candidates.append(selected)
                    continue
                try:
                    element.click()
                    return True
                except Exception:
                    skipped_candidates.append(selected)
                    continue

            if selected.get("kind") == "iframe":
                if element is None:
                    skipped_candidates.append(selected)
                    continue
                try:
                    rect = getattr(element, "rect", None)
                    if rect:
                        location = getattr(rect, "location", None)
                        size = getattr(rect, "viewport_size", None) or getattr(rect, "size", None)
                        if location and size:
                            center_x = location[0] + min(28, max(10, size[0] // 4))
                            center_y = location[1] + size[1] // 2
                            if click_point(page, center_x, center_y):
                                return True
                except Exception:
                    skipped_candidates.append(selected)
                    continue

            skipped_candidates.append(selected)

        if click_wiley_cloudflare_default_area(page, diagnostics=diagnostics):
            return True
    except Exception:
        if show_diagnostics:
            print("    Cloudflare点击诊断: 顶层点击流程异常")
        return False

    if show_diagnostics:
        print(f"    Cloudflare点击诊断: {summarize_cloudflare_diagnostics(diagnostics)}")

    return False


def get_proxy_config():
    """
    获取当前的代理配置
    
    返回：
        dict: 代理配置字典，如果没有配置则返回None
    """
    return _CURRENT_PROXY_CONFIG


def set_proxy_config(proxy_config):
    """
    设置全局代理配置
    
    参数：
        proxy_config: 代理配置字典 {'type': 'http', 'host': '', 'port': '', 'username': '', 'password': ''}
    """
    global _CURRENT_PROXY_CONFIG
    _CURRENT_PROXY_CONFIG = proxy_config


def create_bit_browser(name='web_scraper', remark='用于网页抓取', use_proxy=False, proxy_config=None):
    """
    创建比特浏览器窗口
    
    参数：
        name: 浏览器窗口名称
        remark: 窗口备注
        use_proxy: 是否使用代理
        proxy_config: 代理配置字典 {'type': 'http', 'host': '', 'port': '', 'username': '', 'password': ''}
    
    返回：
        browser_id: 浏览器ID，失败返回None
    """
    # 默认代理配置（如果没有指定则使用这个）
    default_proxy = {
        "proxyType": "http",
        "host": "127.0.0.1",
        "port": 10808,
    }
    
    json_data = {
        'name': name,
        'remark': remark,
        'proxyMethod': 2,  # 2=自定义
        'browserFingerPrint': {
            'coreVersion': '124'  # Chrome内核版本
        }
    }
    
    # 如果使用代理，更新配置
    if use_proxy and proxy_config:
        json_data.update({
            'proxyType': proxy_config.get('type', 'http'),
            'host': proxy_config.get('host', ''),
            'port': str(proxy_config.get('port', '')),
            'proxyUserName': proxy_config.get('username', ''),
            'proxyPassword': proxy_config.get('password', ''),
        })
        # 保存代理配置到全局变量
        set_proxy_config(proxy_config)
    else:
        # 使用默认代理
        json_data.update(default_proxy)
        # 保存默认代理配置
        set_proxy_config(default_proxy)
    
    try:
        res = requests.post(
            f"{BIT_BROWSER_URL}/browser/update",
            data=json.dumps(json_data),
            headers=BIT_HEADERS,
            timeout=10
        ).json()
        
        if res.get('success'):
            browser_id = res['data']['id']
            print(f"[OK] 比特浏览器窗口已创建，ID: {browser_id}")
            return browser_id
        else:
            print(f"[ERR] 创建浏览器失败: {res.get('msg', '未知错误')}")
            return None
    except Exception as e:
        print(f"[ERR] 连接比特浏览器失败: {e}")
        print("  请确保比特浏览器客户端已启动（端口54345）")
        return None


def open_bit_browser(browser_id):
    """
    打开比特浏览器窗口并返回调试信息
    
    参数：
        browser_id: 浏览器ID
    
    返回：
        debug_info: 调试信息字典，包含端口等信息，失败返回None
    """
    json_data = {"id": browser_id}
    
    try:
        res = requests.post(
            f"{BIT_BROWSER_URL}/browser/open",
            data=json.dumps(json_data),
            headers=BIT_HEADERS,
            timeout=30
        ).json()
        
        if res.get('success'):
            data = res.get('data', {})
            http_url = data.get('http', '')
            ws_url = data.get('ws', '')
            
            # 提取端口号
            port = None
            if http_url:
                port = http_url.split(':')[-1].rstrip('/')
            elif ws_url:
                port = ws_url.split(':')[-1].split('/')[0]
            
            print(f"[OK] 比特浏览器已打开")
            print(f"  调试端口: {port}")
            
            return {
                'port': port,
                'http': http_url,
                'ws': ws_url,
                'driver': data.get('driver'),
                'webdriver': data.get('webdriver')
            }
        else:
            print(f"[ERR] 打开浏览器失败: {res.get('msg', '未知错误')}")
            return None
    except Exception as e:
        print(f"[ERR] 打开浏览器异常: {e}")
        return None


def list_running_browsers():
    """
    获取当前正在运行的比特浏览器列表
    
    返回：
        list: 正在运行的浏览器列表，每项包含id和name等信息
    """
    try:
        # 获取所有浏览器列表
        res = requests.post(
            f"{BIT_BROWSER_URL}/browser/list",
            data=json.dumps({"page": 0, "pageSize": 100}),
            headers=BIT_HEADERS,
            timeout=10
        ).json()
        
        if not res.get('success'):
            print(f"[ERR] 获取浏览器列表失败: {res.get('msg', '未知错误')}")
            return []
        
        all_browsers = res.get('data', {}).get('list', [])
        
        # 筛选出正在运行的浏览器（isOpen=1）
        running_browsers = [b for b in all_browsers if b.get('isOpen') == 1]
        
        return running_browsers
    except Exception as e:
        print(f"[ERR] 获取浏览器列表失败: {e}")
        return []


def close_bit_browser(browser_id):
    """
    关闭比特浏览器窗口
    
    参数：
        browser_id: 浏览器ID
    """
    json_data = {'id': browser_id}
    
    try:
        requests.post(
            f"{BIT_BROWSER_URL}/browser/close",
            data=json.dumps(json_data),
            headers=BIT_HEADERS,
            timeout=10
        )
        print(f"[OK] 比特浏览器已关闭")
    except Exception as e:
        print(f"[WARN] 关闭浏览器时出错: {e}")


def connect_to_bit_browser(debug_info):
    """
    使用DrissionPage连接到比特浏览器
    
    参数：
        debug_info: open_bit_browser返回的调试信息
    
    返回：
        page: ChromiumPage对象，失败返回None
    """
    try:
        port = debug_info['port']
        
        if not port:
            print("[ERR] 无法获取调试端口")
            return None
        
        # 创建配置
        co = ChromiumOptions()
        co.set_local_port(int(port))
        
        # 创建页面对象
        page = ChromiumPage(addr_or_opts=co)
        print(f"[OK] DrissionPage已连接到比特浏览器")
        
        return page
    except Exception as e:
        print(f"[ERR] 连接浏览器失败: {e}")
        import traceback
        traceback.print_exc()
        return None


def wait_for_cloudflare_simple(page, max_wait=60, target_element_xpath=None, allow_refresh=True, ready_check=None):
    """
    简单的Cloudflare验证等待（适用于文章列表页面）

    参数：
        page: ChromiumPage对象
        max_wait: 最大等待时间（秒）
        target_element_xpath: 目标元素的xpath（用于判断页面加载完成）
        ready_check: 可选就绪判定（例如附件访问 cookie）；不会以页面未阻塞冒充成功

    返回：
        bool: 是否验证成功
    """
    print("  正在等待Cloudflare验证...")
    print(f"  [DEBUG] {get_browser_utils_runtime_info()}")
    start_time = time.time()
    last_log_time = start_time
    last_refresh_time = start_time
    last_click_attempt_time = start_time - 3
    checkbox_click_count = 0
    captcha_attempts = 0
    last_captcha_attempt = 0.0
    last_captcha_refresh = start_time

    while time.time() - start_time < max_wait:
        try:
            current_time = time.time()
            blocked = page_looks_blocked(page)
            page_ready = False
            
            # 检查目标元素是否存在
            if ready_check is not None:
                page_ready = bool(ready_check())
            elif target_element_xpath:
                target_elements = page.eles(f'xpath:{target_element_xpath}', timeout=0.5)
                if target_elements:
                    page_ready = True
            else:
                # 如果没有指定目标元素，检查通用特征
                if not blocked:
                    # 检查URL是否正常
                    if page.url and not ('challenge' in page.url.lower()):
                        page_ready = True

            if page_ready:
                elapsed = time.time() - start_time
                print(f"  [OK] 页面加载完成！(耗时: {elapsed:.1f}秒)")
                return True

            # 检测 reCAPTCHA（优先级高于 Cloudflare，避免空转）
            try:
                has_recaptcha = page.run_js(
                    "return /captcha|checking your browser|检查您的浏览器/i.test(document.title) || "
                    "!!document.querySelector('[data-sitekey],iframe[src*=\"recaptcha\"]');"
                )
            except Exception:
                has_recaptcha = False
            if has_recaptcha:
                if (captcha_attempts < 2
                        and current_time - last_captcha_attempt >= 30
                        and os.environ.get('JFBYM_TOKEN', '').strip()):
                    captcha_attempts += 1
                    last_captcha_attempt = current_time
                    print(f"  [INFO] 检测到 reCAPTCHA，调用打码平台（第 {captcha_attempts}/2 次）…", flush=True)
                    try:
                        from . import captcha
                        remaining = max(10, max_wait - (current_time - start_time))
                        token = captcha.solve(page.url, captcha.PMC_SITEKEY, max_wait=remaining)
                        captcha.inject_token(page, token)
                        print("  [INFO] token 已注入，等待页面响应…", flush=True)
                        time.sleep(5)
                        # 重新检查就绪条件
                        if ready_check and ready_check():
                            print("  [OK] reCAPTCHA 通过，页面已就绪", flush=True)
                            return True
                    except Exception as exc:
                        print(f"  [WARN] 打码失败：{exc}", flush=True)
                        from . import captcha as _captcha
                        if _captcha.is_permanent_error(exc):
                            captcha_attempts = 2
                            print("  [WARN] 打码平台返回永久性错误（如余额不足），本轮不再尝试打码。", flush=True)
                # 验证页在重新加载后经常自行放行；定时刷新比空等有效。
                if allow_refresh and current_time - last_captcha_refresh >= 12:
                    try:
                        print("    验证页仍在，刷新后继续等待...")
                        page.refresh()
                    except Exception:
                        pass
                    last_captcha_refresh = current_time

            # 页面未就绪时持续探测并点击 Cloudflare 控件。
            # 有些挑战内容在 iframe/shadow DOM 里，顶层 html 看不到 blocked 标记。
            if current_time - last_click_attempt_time >= 3:
                try:
                    if attempt_click_cloudflare_checkbox(page, show_diagnostics=True):
                        checkbox_click_count += 1
                        print(f"  [OK] 已点击验证控件 (第{checkbox_click_count}次)")
                        time.sleep(2)
                except Exception as e:
                    print(f"    Cloudflare点击异常: {e}")
                last_click_attempt_time = current_time

            # A checkbox can complete synchronously; check the actual success
            # condition before refreshing or spending another wait interval.
            if ready_check is not None and ready_check():
                print("  [OK] 自动验证后已满足附件访问条件", flush=True)
                return True

            if blocked and allow_refresh and current_time - last_refresh_time >= 15:
                try:
                    print("    阻塞页仍在，刷新后继续等待...")
                    page.refresh()
                except Exception:
                    pass
                last_refresh_time = current_time
            
            # 每3秒打印一次状态
            if current_time - last_log_time >= 3:
                print(f"    等待中... ({int(current_time - start_time)}秒，点击{checkbox_click_count}次)")
                last_log_time = current_time
            
            time.sleep(1)
            
        except Exception as e:
            time.sleep(1)
            continue
    
    print(f"  [WARN] 等待超时({max_wait}秒)")
    return False


def wait_for_cloudflare(page, max_wait=60, mode='simple', **kwargs):
    """
    统一的Cloudflare验证等待入口
    
    参数：
        page: ChromiumPage对象
        max_wait: 最大等待时间（秒）
        mode: 验证模式
            - 'simple': 简单模式（适用于列表页）
            - 'video': 视频模式（适用于视频下载页）
            - 'article': 文章模式（适用于文章详情页）
        **kwargs: 其他参数，如target_element_xpath
    
    返回：
        bool: 是否验证成功
    """
    if mode == 'simple':
        return wait_for_cloudflare_simple(page, max_wait, **kwargs)
    else:
        return wait_for_cloudflare_simple(page, max_wait, **kwargs)

