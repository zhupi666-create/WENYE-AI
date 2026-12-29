"""阶段四页面验收截图：质性编码工作台。

后端需已在 127.0.0.1:8000 运行，dist 已构建。
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000/"
OUT = Path("storage/_shots/phase4")


def _click_text(page, text: str, *, timeout: int = 8000, exact: bool = False) -> bool:
    try:
        page.get_by_text(text, exact=exact).first.click(timeout=timeout)
        page.wait_for_timeout(900)
        return True
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--force-device-scale-factor=1"])
        # dev 身份注入：允许免登录访问并归属到 dev-user。
        context = browser.new_context(
            viewport={"width": 1600, "height": 1000},
            locale="zh-CN",
            extra_http_headers={"X-User-Id": "dev-user"},
        )
        page = context.new_page()
        errors: list[str] = []
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        page.goto(BASE, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)

        # 侧栏 → 研究分析
        if not _click_text(page, "研究分析"):
            print("未找到「研究分析」入口")
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "01-研究分析页.png"), full_page=False)

        # 进入专业编码工作台（需要有项目；若无则先建一个）
        if not _click_text(page, "专业编码工作台"):
            # 可能没有项目，先尝试点击「访谈质性分析」标签，再看空状态
            _click_text(page, "访谈质性分析")
            page.wait_for_timeout(800)
            page.screenshot(path=str(OUT / "02-研究分析-空状态.png"), full_page=False)
        else:
            page.wait_for_timeout(1500)
            page.screenshot(path=str(OUT / "02-编码工作台.png"), full_page=False)

        if errors:
            print("控制台错误：")
            for e in errors[:10]:
                print("  ", e)
        else:
            print("0 控制台错误")
        browser.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
