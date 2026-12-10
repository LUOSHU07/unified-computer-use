"""生成性能验证图表（数据来自 results/stress-*.json 的实测统计量）。"""
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

RES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def load(stage):
    return json.load(open(os.path.join(RES, f"stress-{stage}.json"), encoding="utf-8"))


stages = {s: load(s) for s in ("bsk-small", "bsk-real", "pw-small", "pw-real")}


def pick(stage, prefix):
    for name, m in stages[stage]["metrics"].items():
        if name.startswith(prefix):
            return m
    return None


actions = ["snapshot", "fill", "click", "read", "observe", "evaluate", "screenshot"]
labels = ["snapshot", "fill", "click", "read", "observe", "evaluate", "screenshot"]

# ---------- 图 1：延迟（real 夹具，两后端） ----------
fig, axes = plt.subplots(1, 2, figsize=(15, 6), sharey=True)
for ax, page, title in ((axes[0], "small", "40 元素夹具"), (axes[1], "real", "约 200 元素夹具")):
    x = np.arange(len(actions))
    w = 0.38
    for off, backend, color, stage in ((-w / 2, "bsk", "#c0392b", f"bsk-{page}"),
                                       (w / 2, "Playwright", "#2c7fb8", f"pw-{page}")):
        med = [pick(stage, a)["median"] for a in actions]
        lo = [pick(stage, a)["min"] for a in actions]
        hi = [pick(stage, a)["max"] for a in actions]
        p95 = [pick(stage, a)["p95"] for a in actions]
        ax.bar(x + off, med, w, label=backend, color=color, alpha=0.85)
        ax.errorbar(x + off, med, yerr=[np.array(med) - np.array(lo), np.array(hi) - np.array(med)],
                    fmt="none", ecolor="#444", elinewidth=0.8, capsize=2)
        ax.scatter(x + off, p95, marker="_", s=90, color="black", zorder=5)
    ax.set_yscale("log")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=20)
    ax.set_title(f"{title}（柱=中位数，须=min–max，横线=p95，n=50）")
    ax.grid(axis="y", alpha=0.3, which="both")
    ax.set_ylabel("毫秒（对数轴）")
axes[0].legend()
fig.suptitle("图 1　单动作往返延迟：BrowserSkill(bsk) 与内置 Playwright", fontsize=13)
fig.tight_layout()
fig.savefig(os.path.join(RES, "stress-latency.png"), dpi=150)

# ---------- 图 2：token 对比 ----------
cmp_path = os.path.join(RES, "stress-tokens-compare.json")
tc = json.load(open(cmp_path, encoding="utf-8"))
pages = ["small", "real"]
series = [
    ("bsk VOM（不截断）", [tc[p]["bsk_vom_tokens"] for p in pages], "#c0392b"),
    ("bsk VOM --max-tokens 300", [tc[p]["bsk_cap300_tokens"] for p in pages], "#e59866"),
    ("Playwright aria 全树", [tc[p]["pw_aria_full_tokens"] for p in pages], "#2c7fb8"),
    ("Playwright 驱动 snapshot（40 ref 上限）", [tc[p]["pw_driver_snapshot_tokens"] for p in pages], "#7fb3d5"),
    ("站点自身 outerHTML", [tc[p]["pw_raw_dom_tokens"] for p in pages], "#7f8c8d"),
    ("bsk 读 outerHTML（含扩展注入）", [tc[p]["bsk_raw_dom_tokens"] for p in pages], "#b03a2e"),
]
fig2, ax2 = plt.subplots(figsize=(11, 6))
x = np.arange(len(pages))
w = 0.13
for i, (name, vals, color) in enumerate(series):
    bars = ax2.bar(x + (i - 2.5) * w, vals, w, label=name, color=color)
    for b, v in zip(bars, vals):
        ax2.text(b.get_x() + b.get_width() / 2, v + 25, str(v), ha="center", fontsize=8)
ax2.set_xticks(x)
ax2.set_xticklabels(["40 元素夹具", "约 200 元素夹具"])
ax2.set_ylabel("token（cl100k_base 实测分词）")
ax2.set_title("图 2　同页观察形式的 token 成本（n=1 次取样，页面固定）")
ax2.legend(fontsize=8)
ax2.grid(axis="y", alpha=0.3)
fig2.tight_layout()
fig2.savefig(os.path.join(RES, "stress-tokens.png"), dpi=150)

print("saved stress-latency.png / stress-tokens.png")
