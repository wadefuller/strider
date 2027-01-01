#!/usr/bin/env python3
"""Redraw the README's images from the bundled synthetic example, in light and dark.

    uv run --no-project --with playwright python scripts/readme_images.py

Uses the Chrome already installed on this computer. Run it after a visible change to the dashboard.
The banner's bars are the example half-marathon block's ten key sessions, drawn to scale.
"""
import base64
import os

from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "docs", "img")
PAGE = "file://" + os.path.join(ROOT, "dashboard", "index.html")
INK = {"light": ("#0b0b0b", "#5f5e58"), "dark": ("#f0efec", "#a5a39a")}

BARS = """() => [...document.querySelectorAll('#anat i')].map(i => {
  const bar = i.parentElement, b = bar.getBoundingClientRect(), r = i.getBoundingClientRect();
  return {row: [...document.querySelectorAll('#anat i')].map(x => x.parentElement)
            .filter((x, n, all) => all.indexOf(x) === n).indexOf(bar),
          x: r.left - document.querySelector('#anat i').parentElement.getBoundingClientRect().left,
          w: r.width, fill: getComputedStyle(i).backgroundColor};
}).filter(s => s.w > 0)"""


def banner(segs, theme):
    """The wordmark beside the block: one row per week, warm-up to cool-down."""
    ink, soft = INK[theme]
    left, top, width, step, tall = 590, 20, 612, 25, 15
    scale = width / max(s["x"] + s["w"] for s in segs)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 280" role="img" aria-label="Strider">',
           '<g font-family="system-ui,-apple-system,Segoe UI,Roboto,Helvetica Neue,sans-serif">',
           '<text x="-6" y="158" font-size="124" font-weight="750" letter-spacing="-5" fill="%s">Strider</text>' % ink,
           '<text x="2" y="204" font-size="27" fill="%s">Ten weeks to race day, drawn to scale.</text>' % soft,
           '</g>']
    for s in segs:
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" rx="3" fill="%s"/>' % (
            left + s["x"] * scale, top + s["row"] * step, max(s["w"] * scale - 2, 1), tall, s["fill"]))
    return "\n".join(out + ["</svg>", ""])


def rounded(browser, path, radius=14):
    """Trim the corners to transparent, so the image sits cleanly on GitHub's light or dark page."""
    with open(path, "rb") as fh:
        data = base64.b64encode(fh.read()).decode()
    page = browser.new_page(viewport={"width": 1200, "height": 1000}, device_scale_factor=2)
    page.set_content('<body style="margin:0"><img style="display:block;zoom:.5;border-radius:%dpx" src="data:image/png;base64,%s">' % (radius * 2, data))
    page.wait_for_function("document.images[0].complete")
    page.locator("img").screenshot(path=path, omit_background=True)
    page.close()


def main():
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        for theme in ("light", "dark"):
            page = browser.new_page(viewport={"width": 1120, "height": 1000}, device_scale_factor=2)
            page.goto(PAGE + "?theme=" + theme)
            page.wait_for_selector("#anat i")
            path = lambda name: os.path.join(OUT, "%s-%s" % (name, theme))
            with open(path("banner") + ".svg", "w") as fh:
                fh.write(banner(page.evaluate(BARS), theme))
            # the detail tables are noise at README size
            page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = false; d.style.display = 'none'; })")
            page.locator("#decisionCard").screenshot(path=path("decision") + ".png")
            # one session, framed as a card of its own: the one run faster than prescribed
            page.evaluate("""() => {
              const all = [...document.querySelectorAll('#sessList .sess')];
              const keep = all.find(a => a.textContent.includes('3 x 10 min'));
              all.forEach(a => { if (a !== keep) a.remove(); });
              keep.style.border = '0';
            }""")
            page.locator("#sessList").screenshot(path=path("session") + ".png")
            # the top of the dashboard, without the "synthetic example" notice (the README's caption says it)
            box = page.evaluate("""() => {
              document.getElementById('banner').style.display = 'none';
              document.querySelector('nav.jump').style.display = 'none';
              let after = document.querySelector('.dcard').parentElement;
              while ((after = after.nextElementSibling)) after.style.display = 'none';
              const h = document.querySelector('.mast').getBoundingClientRect(), days = document.querySelector('.dcard').parentElement.getBoundingClientRect();
              return {top: Math.max(h.top + scrollY - 36, 0), bottom: days.bottom + scrollY + 36};
            }""")
            page.screenshot(path=path("dashboard") + ".png", full_page=True,
                            clip={"x": 0, "y": box["top"], "width": 1120, "height": box["bottom"] - box["top"]})
            page.close()
            for name in ("dashboard", "session", "decision"):
                rounded(browser, path(name) + ".png")
        browser.close()


if __name__ == "__main__":
    main()
