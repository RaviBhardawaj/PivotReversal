#!/usr/bin/env python3
"""Builds the pages.dev site in cloud/dist from the glass dashboard page (glass_web/) plus the
web-only files (cloud/web/): sign-in, Supabase bridge, report page. The dashboard page itself is
not copied by hand, so a change to glass_web/ reaches the web dashboard with the next build.

    python3 cloud/build_web.py      → cloud/dist   (deploy: wrangler pages deploy cloud/dist)
"""
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GLASS = os.path.join(ROOT, "glass_web")
WEB = os.path.join(ROOT, "cloud", "web")
DIST = os.path.join(ROOT, "cloud", "dist")

HEAD = ('<meta name="robots" content="noindex,nofollow">\n'
        '<link rel="stylesheet" href="/cloud.css">\n')
SCRIPTS = ('<script src="/config.js"></script>\n'
           '<script src="/vendor/supabase-2.121.0.js"></script>\n'
           '<script src="/cloud.js"></script>\n')

REDIRECTS = "/m/* /index.html 200\n"
HEADERS = """/*
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  X-Robots-Tag: noindex, nofollow
  Cache-Control: no-cache
"""


def build():
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.copytree(GLASS, DIST)
    shutil.copytree(WEB, DIST, dirs_exist_ok=True)
    idx = os.path.join(DIST, "index.html")
    with open(idx, encoding="utf-8") as f:
        html = f.read()
    assert '<link rel="stylesheet" href="/glass.css">' in html and '<script src="/glass_sort.js"></script>' in html
    html = html.replace('<link rel="stylesheet" href="/glass.css">', '<link rel="stylesheet" href="/glass.css">\n' + HEAD, 1)
    html = html.replace('<script src="/glass_sort.js"></script>', SCRIPTS + '<script src="/glass_sort.js"></script>', 1)
    # No password box on the web page: the browser's password manager would put the saved login
    # email into the Symbol box next to it. AI keys are set on the server, not from the web.
    ai_key = '<input id="ai-key" type="password"'
    assert ai_key in html, "ai-key input changed in glass_web/index.html"
    html = html.replace(ai_key, '<input id="ai-key" type="text" disabled value="" placeholder="Set on the server only"', 1)
    with open(idx, "w", encoding="utf-8") as f:
        f.write(html)
    gj = os.path.join(DIST, "glass.js")
    with open(gj, encoding="utf-8") as f:
        js = f.read()
    wait = '$("status-text").textContent = "Starting up…"'
    assert wait in js
    js = js.replace(wait, '$("status-text").textContent = window.PIVOT_WAIT_TEXT || "Starting up…"', 1)
    with open(gj, "w", encoding="utf-8") as f:
        f.write(js)
    with open(os.path.join(DIST, "_redirects"), "w") as f:
        f.write(REDIRECTS)
    with open(os.path.join(DIST, "_headers"), "w") as f:
        f.write(HEADERS)
    return DIST


if __name__ == "__main__":
    print("Built", build())
