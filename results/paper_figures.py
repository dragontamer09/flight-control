"""Draw the paper's API sequence diagram, A/B load chart and replication chart.

Run from the repository root:
    uv run --with matplotlib python results/paper_figures.py
"""

import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt  # noqa: E402

RESULTS = Path(__file__).resolve().parent
OUT = RESULTS / "paper"
GRAY, TEAL, TEXT, GRID = "#5D7894", "#187F77", "#1B2733", "#E1E6EB"
plt.rcParams.update({"font.size": 9, "text.color": TEXT, "axes.labelcolor": TEXT})


def load(path):
    return json.loads((RESULTS / path).read_text(encoding="utf-8"))


def clean(axis):
    axis.grid(axis="y", color=GRID, zorder=0)
    axis.spines[["top", "right"]].set_visible(False)


def sequence():
    lanes = ["Client", "Airline API", "Catalog A", "Catalog B", "Primary", "Standby"]
    steps = [
        ("band", "SEARCH  LAX to ATL"),
        (0, 1, "GET /search"),
        (1, 2, "first legs: origin LAX, travel date"),
        (1, 2, "second legs from airports on A"),
        (1, 3, "second legs from airports on B"),
        (1, 4, "seats left for every candidate flight"),
        (1, 0, "200 itineraries"),
        ("band", "HOLD  one transaction"),
        (0, 1, "POST /holds"),
        (1, 3, "read both legs (A and B), check layover"),
        (1, 4, "lock both seat rows, check, insert hold"),
        (4, 5, "WAL, flushed"),
        (1, 0, "201 hold, 60 s  |  409 no seats"),
        ("band", "BOOK  one transaction"),
        (0, 1, "POST /bookings + key"),
        (1, 4, "claim key, consume hold, sell seats, store answer"),
        (4, 5, "WAL, flushed"),
        (1, 0, "201 confirmed, after the flush"),
        ("band", "RETRY  same idempotency key"),
        (0, 1, "POST /bookings + key"),
        (1, 4, "find the stored answer, touch its row"),
        (4, 5, "WAL, flushed"),
        (1, 0, "201 same booking_id"),
    ]
    fig, axis = plt.subplots(figsize=(7.4, 5.5), dpi=220)
    x = [0, 2.1, 4.2, 5.6, 7.1, 8.6]
    bottom = len(steps) + 0.6
    for position, name in zip(x, lanes):
        axis.plot([position] * 2, [0.1, bottom], color="#AEBAC5", lw=1, zorder=1)
        axis.text(position, -0.45, name, ha="center", va="center", fontsize=8.5, fontweight="bold",
                  color="white", bbox={"boxstyle": "round,pad=0.4", "fc": GRAY, "ec": "none"})
    for row, step in enumerate(steps, 1):
        if step[0] == "band":
            axis.axhspan(row - 0.42, row + 0.38, color="#EAF1F0", zorder=2)
            axis.text(-0.65, row, step[1], va="center", fontsize=8, fontweight="bold", color=TEAL, zorder=6)
            continue
        source, target, label = step
        reply = target == 0
        axis.annotate("", (x[target], row + 0.22), (x[source], row + 0.22), zorder=5,
                      arrowprops={"arrowstyle": "-|>", "lw": 1.1, "shrinkA": 0, "shrinkB": 0,
                                  "color": TEXT, "linestyle": "--" if reply else "-"})
        middle = (x[source] + x[target]) / 2
        axis.text(middle, row + 0.08, label, ha="center", va="bottom", fontsize=7, zorder=4,
                  bbox={"fc": "white", "ec": "none", "pad": 0.4})
    axis.set(xlim=(-0.75, 9.1), ylim=(bottom, -1))
    axis.axis("off")
    fig.savefig(OUT / "api-sequence.png", facecolor="white", bbox_inches="tight", pad_inches=0.05)


def ab_load():
    sides = [("Project 2", GRAY, "p2-baseline"), ("Project 3", TEAL, "p3")]
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.7), dpi=220, layout="constrained")
    for offset, (name, color, folder) in zip((-0.2, 0.2), sides):
        steps = load(f"{folder}/test-2.json")["steps"]
        ops = load(f"{folder}/test-2.json")["ops"]
        for axis, labels, values in [
            (axes[0], [f"{s['rate']}" for s in steps], [s["p95_server_ms"] for s in steps]),
            (axes[1], ["search", "hold", "book", "cancel"],
             [ops[o]["p95_server_ms"] for o in ("search", "hold", "book", "cancel")]),
        ]:
            bars = axis.bar([i + offset for i in range(len(labels))], values, 0.38, color=color, label=name, zorder=2)
            axis.bar_label(bars, fmt="%.1f", fontsize=6.5, padding=1.5)
            axis.set_xticks(range(len(labels)), labels)
            clean(axis)
    axes[0].set(title="Server time per traveler, by load", xlabel="Travelers per second", ylabel="p95 (ms)")
    axes[1].set(title="Server time per call, whole test", ylabel="p95 (ms)")
    axes[0].legend(frameon=False, fontsize=8, loc="upper left")
    for axis in axes:
        axis.title.set_fontsize(9.5)
        axis.margins(y=0.22)
    fig.savefig(OUT / "ab-load.png", facecolor="white")


def replication():
    runs = load("replication/summary.json")["runs"]
    fig, axes = plt.subplots(1, 3, figsize=(7.2, 2.6), dpi=220, layout="constrained")
    failures = [("crash", "Crash"), ("partition", "Link lost,\nthen crash")]
    panels = [
        ("Commit latency (p50)", "ms", "commit_p50_ms", [(None, "All runs")], "%.1f"),
        ("Recovery time", "s", "recovery_s", failures, "%.2f"),
        ("Lost confirmed bookings", "per run", "lost_confirmed", failures, "%.0f"),
    ]
    for axis, (title, unit, key, groups, fmt) in zip(axes, panels):
        highest = 0
        for offset, mode, color in ((-0.2, "sync", TEAL), (0.2, "async", GRAY)):
            for index, (failure, _) in enumerate(groups):
                values = [r[key] for r in runs if r["mode"] == mode and failure in (None, r["failure"])]
                highest = max(highest, *values)
                axis.bar(index + offset, median(values), 0.38, color=color, zorder=2,
                         label=mode if index == 0 else None)
                axis.plot([index + offset] * len(values), values, "o", ms=2.6, color=TEXT, alpha=0.55, zorder=3)
                axis.text(index + offset, max(values) + highest * 0.035, fmt % median(values), ha="center",
                          va="bottom", fontsize=7.5)
        axis.set_xticks(range(len(groups)), [label for _, label in groups])
        axis.set_title(title, fontsize=9.5)
        axis.set_ylabel(unit)
        axis.set_ylim(0, highest * 1.25 or 1)
        axis.set_xlim(-0.6, len(groups) - 0.4)
        clean(axis)
    axes[0].legend(frameon=False, fontsize=8, loc="upper left", bbox_to_anchor=(0.45, 1.0))
    fig.savefig(OUT / "replication.png", facecolor="white")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    sequence()
    ab_load()
    replication()
