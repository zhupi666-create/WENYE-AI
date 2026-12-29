"""阶段三页面验收截图：多媒体资料库 + 转写编辑器。

用本机已安装的 Chrome（``channel="chrome"``），不额外下载浏览器。
后端需已在 127.0.0.1:8000 运行，且 dist 已构建（后端直接托管 index.html）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000/"
OUT = Path("storage/_shots/phase3")


def _click_text(page, text: str, *, timeout: int = 8000, exact: bool = False) -> bool:
    try:
        page.get_by_text(text, exact=exact).first.click(timeout=timeout)
        page.wait_for_timeout(900)
        return True
    except Exception:  # noqa: BLE001 - 导航项文案可能随权限变化
        return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--force-device-scale-factor=1"])
        page = browser.new_page(viewport={"width": 1600, "height": 1000}, locale="zh-CN")
        errors: list[str] = []
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        page.goto(BASE, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(OUT / "01-首页.png"), full_page=False)

        # 侧栏 → 资料管理
        if not _click_text(page, "资料管理"):
            for alt in ("资料库", "田野资料", "我的资料"):
                if _click_text(page, alt):
                    break
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "02-资料管理-文件资料.png"), full_page=False)

        # 切到「多媒体资料」分区
        if not _click_text(page, "多媒体资料"):
            print("未找到「多媒体资料」入口，当前可见按钮：")
            print([t.strip() for t in page.locator("button").all_inner_texts()][:40])
        page.wait_for_timeout(1800)
        page.screenshot(path=str(OUT / "03-多媒体资料库.png"), full_page=False)

        # 打开第一份资料的转写稿，验证编辑器（播放器 + 时间轴 + 来源标识）
        opened = False
        # 优先打开普通话那份（真实识别、多版本），便于核对只读标识与版本线。
        card = page.locator("article, li, div").filter(has_text="01普通话访谈录音片段").filter(
            has=page.get_by_role("button", name="转写稿")
        )
        target = card.last.get_by_role("button", name="转写稿") if card.count() else None
        if target is not None and target.count():
            target.click()
            page.wait_for_timeout(2200)
            opened = True
        else:
            for label in ("转写稿", "转写"):
                locator = page.get_by_role("button", name=label)
                if locator.count():
                    locator.first.click()
                    page.wait_for_timeout(2000)
                    opened = True
                    break
        if opened:
            page.screenshot(path=str(OUT / "04-转写编辑器.png"), full_page=False)
            # 点第二句，验证播放器与文本联动
            try:
                segments = page.locator(".te-segment, [class*='segment']")
                if segments.count() > 1:
                    segments.nth(1).click()
                    page.wait_for_timeout(1200)
                    page.screenshot(path=str(OUT / "05-句级跳转.png"), full_page=False)
            except Exception as exc:  # noqa: BLE001
                print("句级跳转点击失败：", exc)
        else:
            print("没有找到可打开的转写稿按钮")

        browser.close()

    kept = [item for item in errors if "favicon" not in item.lower() and "404" not in item]
    print(f"截图输出：{OUT}")
    print(f"控制台错误 {len(kept)} 条：")
    for item in kept[:10]:
        print("  -", item[:160])
    return 0 if not kept else 1


if __name__ == "__main__":
    sys.exit(main())
