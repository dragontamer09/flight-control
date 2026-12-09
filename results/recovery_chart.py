"""Draw the recovery time chart from results/recovery/summary.json (#34).

Run from the repository root:
    uv run --with matplotlib python results/recovery_chart.py results/recovery
"""

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

SERIES = "#257de0"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e5e5e5"

out = Path(sys.argv[1] if len(sys.argv) > 1 else "results/recovery")
data = json.loads((out / "summary.json").read_text(encoding="utf-8"))
runs = data["runs"]
names = [f"Run {r['run']}" for r in runs]
recovery = [r["recovery_s"] for r in runs]
lost = sum(r["lost_confirmed"] for r in runs)
confirmed = sum(r["confirmed_total"] for r in runs)
mean = sum(recovery) / len(recovery)

plt.rcParams.update({"font.size": 10, "text.color": TEXT, "axes.labelcolor": TEXT_2,
                     "xtick.color": TEXT_2, "ytick.color": TEXT_2})
fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=200)
bars = ax.bar(names, recovery, width=0.5, color=SERIES, zorder=2)
for bar, value in zip(bars, recovery):
    ax.text(bar.get_x() + bar.get_width() / 2, value + 0.06, f"{value:.2f} s",
            ha="center", va="bottom", color=TEXT, fontsize=9)
ax.set_ylabel("Recovery time (s)")
ax.set_ylim(0, max(recovery) * 1.25)
ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
for side in ("top", "right", "left"):
    ax.spines[side].set_visible(False)
ax.spines["bottom"].set_color(GRID)
ax.tick_params(length=0)
fig.suptitle("Booking recovery after manual failover", x=0.02, ha="left",
             fontsize=12, fontweight="bold", color=TEXT)
ax.set_title(f"From the first failed request to the first booking confirmed by the new primary.\n"
             f"Mean {mean:.2f} s over {len(runs)} runs. Lost confirmed bookings: {lost} of {confirmed:,}.",
             loc="left", fontsize=8.5, color=TEXT_2)
fig.tight_layout()
fig.savefig(out / "recovery-time.png", facecolor="white")
print(out / "recovery-time.png")
