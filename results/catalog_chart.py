"""Draw the catalog benchmark figure from its paired raw JSON files."""

import argparse
import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    data = [json.loads((directory / f"{nodes}-node.json").read_text(encoding="utf-8")) for nodes in (1, 2)]
    if len({entry["request_sha256"] for entry in data}) != 1 or len({
        run["response_sha256"] for entry in data for run in entry["runs"]
    }) != 1:
        raise ValueError("The two layouts did not use identical queries and results")

    fig, axes = plt.subplots(1, 3, figsize=(8.8, 3.5), dpi=200, layout="constrained")
    metrics = [("requests_per_second", "Throughput", "Requests/s"),
               ("p50_ms", "Median latency (p50)", "Milliseconds"),
               ("p95_ms", "Tail latency (p95)", "Milliseconds")]
    for axis, (key, title, unit) in zip(axes, metrics, strict=True):
        values = [[run[key] for run in entry["runs"]] for entry in data]
        medians = [median(samples) for samples in values]
        ranges = [[middle - min(samples) for middle, samples in zip(medians, values)],
                  [max(samples) - middle for middle, samples in zip(medians, values)]]
        axis.bar(["1 node", "2 nodes"], medians, width=0.55, yerr=ranges, capsize=4,
                 color=["#5D7894", "#187F77"], zorder=2)
        highest = max(map(max, values))
        for index, (samples, middle) in enumerate(zip(values, medians)):
            axis.text(index, max(samples) + highest * 0.035, f"{middle:.1f}", ha="center", fontsize=9)
        axis.set(title=title, ylabel=unit, ylim=(0, highest * 1.19))
        axis.grid(axis="y", color="#E1E6EB", zorder=0)
        axis.spines[["top", "right"]].set_visible(False)
    cases = len(data[0]["runs"])
    fig.suptitle(f"Flight search on one and two catalog nodes\n"
                 f"Median of {cases} runs per layout. Whiskers show the run range.", fontsize=12)
    fig.savefig(directory / "catalog-search.png", facecolor="white")


if __name__ == "__main__":
    main()
