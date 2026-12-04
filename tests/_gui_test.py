import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gui

api = gui.BackendAPI()
boot = api.get_boot_info()
assert boot["theme_mode"] in ("auto", "dark", "light")
assert boot["sites_count"] >= 4

det = api.detect_url("https://www.porntrex.com/video/123/test")
print("DETECT:", det)
assert det["site"] == "porntrex" and det["adapter"] == "kvs"

# 测试三态主题循环
t1 = api.cycle_theme()
t2 = api.cycle_theme()
t3 = api.cycle_theme()
assert {t1["mode"], t2["mode"], t3["mode"]} == {"auto", "dark", "light"}

# 验证 HTML 资源存在
html_path = gui._resource_path("web_ui.html")
assert os.path.isfile(html_path), "web_ui.html missing"
with open(html_path, encoding="utf-8") as f:
    txt = f.read()
assert "bento-card" in txt and "--font-serif" in txt and "#FAF9F5" in txt and "#D97757" in txt

# 验证 poll_state
st = api.poll_state(0)
assert st["sites_count"] >= 4
print("GUI OK")
