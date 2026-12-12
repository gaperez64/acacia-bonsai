"""Join the archived cap tables and compare master with two virtual bests."""

from collections import Counter
from itertools import combinations
from statistics import geometric_mean, median

from archive import (ADJUDICATIONS, CAPS, FINAL, FINAL2, OUT, ROOT, SERIES, SOLVED, adjudications,
                     load_tool, observations, parent_winner, phase_records, plot_csv, read,
                     source_hashes, winner_identity, winner_route, write)

OUT = OUT / "rq3"
PORTFOLIOS = {"external": ("semml", "ltlsynt", "acacia-v1"),
              "external+rc": ("rc", "semml", "ltlsynt", "acacia-v1")}


def routes(sources):
    result = {}
    for series, phase_root in (("master", FINAL2 / "phases-full"), ("rc", FINAL / "new/phases-full")):
        path, = observations(series)
        sources.add(path)
        for row in read(path):
            if row["result"] not in SOLVED:
                continue
            records = phase_records(phase_root, row, sources)
            win = parent_winner(records)
            events = records.worker_events().get(str(win.get("worker_pid")), [])
            arm = winner_identity(win, events)
            route = winner_route(win, arm, events)
            key = series, row["instance"], row["result"], float(row["seconds"])
            if key in result:
                raise ValueError(f"{path}: duplicate decision {key}")
            result[key] = (arm, route, int(row["cap_s"]))
    return result


def plot(summary, paired):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axis = plt.subplots(figsize=(6, 4))
    master = [row[2] for row in summary if row[1] == "external"]
    axis.plot(CAPS, master, "o-", label=SERIES["master"])
    for portfolio in PORTFOLIOS:
        axis.plot(CAPS, [row[3] for row in summary if row[1] == portfolio], "o-", label=portfolio)
    axis.set(xlabel="Cap (s)", ylabel="Instances solved", xticks=CAPS, ylim=(1250, 1524))
    axis.legend()
    axis.grid(alpha=0.25)
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(OUT / f"oracle-coverage.{ext}", dpi=180)
    plt.close(fig)

    fig, axes = plt.subplots(2, 3, figsize=(10, 6), sharex=True, sharey=True)
    for (portfolio, row) in zip(PORTFOLIOS, axes):
        for cap, axis in zip(CAPS, row):
            xy = [(master_s, oracle_s) for c, p, _, master_s, oracle_s, _ in paired
                  if c == cap and p == portfolio]
            lo = min(min(x, y) for x, y in xy)
            axis.plot([lo, cap], [lo, cap], color="0.5", linewidth=1)
            axis.scatter(*zip(*xy), s=5, alpha=0.4, linewidths=0)
            axis.set(xscale="log", yscale="log", title=f"{portfolio}, {cap} s (n={len(xy):,})")
            axis.set_aspect("equal", adjustable="box")
    fig.supxlabel(f"{SERIES['master']} time (s)")
    fig.supylabel("Virtual best time (s)")
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(OUT / f"paired-speed.{ext}", dpi=180)
    plt.close(fig)


def main():
    cactus = load_tool("benchmarking/cactus-report.py")
    sources = {*ADJUDICATIONS.values(), ROOT / "benchmarking/cactus-report.py",
               ROOT / "benchmarking/benchlib.py"}
    route_index = routes(sources)
    adj = adjudications()
    validation, issues, joined, unique, pairwise, virtual, summary, paired = [], [], [], [], [], [], [], []
    corpus = None
    for cap in CAPS:
        paths = {s: plot_csv(s, cap) for s in SERIES}
        sources.update(paths.values())
        data = {s: cactus.load_csv(p) for s, p in paths.items()}
        cactus.validate_instance_sets(data)
        ids = sorted(data["master"])
        if len(ids) != 1524 or (corpus is not None and corpus != ids):
            raise ValueError(f"{cap} s: expected the same 1,524 unique IDs at every cap")
        corpus = ids
        solves = {s: {i for i in ids if rows[i].solved} for s, rows in data.items()}
        for s, rows in data.items():
            over = sorted(i for i in solves[s] if rows[i].seconds > cap)
            issues.extend((cap, i, s, "decisive time exceeds cap") for i in over)
            validation.append((cap, s, len(rows), len(solves[s]), len(over), rows.raw_dataset_hash))
        for a, b in combinations(SERIES, 2):
            A, B = solves[a], solves[b]
            conflicts = [i for i in sorted(A & B) if data[a][i].result != data[b][i].result]
            issues.extend((cap, i, f"{a}/{b}", "opposite decisive verdicts") for i in conflicts)
            pairwise.append((cap, a, b, len(A & B), len(A - B), len(B - A),
                             len(A | B), len(ids) - len(A | B), len(conflicts)))
        for i in ids:
            mask = sum(1 << n for n, s in enumerate(SERIES) if i in solves[s])
            if mask.bit_count() == 1:
                s = list(SERIES)[mask.bit_length() - 1]
                unique.append((cap, i, s, data[s][i].result, data[s][i].seconds, mask))
            cells = []
            identifiers = ",".join(identifier for identifier, _ in adj.get((i, cap), []))
            for s in SERIES:
                row = data[s][i]
                arm, route, stage = ("", "", "")
                if row.solved:
                    arm, route, stage = route_index.get((s, i, row.result, row.seconds),
                                                        ("", "route unknown", ""))
                    if s in ("master", "rc") and (route == "route unknown" or stage > cap):
                        issues.append((cap, i, s, "winner route missing or outside cap"))
                cells.extend((row.result, row.seconds, arm, route, stage,
                              identifiers if s == "acacia-v1" else ""))
            joined.append((cap, i, mask, *cells))
        for portfolio, members in PORTFOLIOS.items():
            best = cactus.make_virtual_best([data[s] for s in members])
            covered = {i for i, row in best.items() if row.solved}
            common = solves["master"] & covered
            ratios = []
            for i in ids:
                winner = next((s for s in members if data[s][i] is best[i]), "")
                row, master = best[i], data["master"][i]
                virtual.append((cap, portfolio, i, row.result, row.seconds if winner else "", winner))
                if i in common and master.result == row.result:
                    if master.seconds <= 0 or row.seconds <= 0:
                        issues.append((cap, i, portfolio, "zero time on common solve"))
                        continue
                    ratio = row.seconds / master.seconds
                    ratios.append(ratio)
                    paired.append((cap, portfolio, i, master.seconds, row.seconds, ratio))
            summary.append((cap, portfolio, len(solves["master"]), len(covered),
                            len(solves["master"] - covered), len(covered - solves["master"]),
                            len(common), len(ratios),
                            sum(r > 1 for r in ratios), sum(r == 1 for r in ratios),
                            median(ratios), geometric_mean(ratios)))
    fields = ("result", "time_s", "winner", "winner_route", "stage_cap", "adjudication_id")
    write(OUT / "overlap.tsv", "cap instance solve_set " +
          " ".join(f"{s}_{f}" for s in SERIES for f in fields), joined)
    write(OUT / "unique.tsv", "cap instance series result time_s solve_set", unique)
    counts = Counter((cap, s) for cap, _, s, *_ in unique)
    write(OUT / "unique-counts.tsv", "cap series unique_solves",
          ((cap, s, counts[cap, s]) for cap in CAPS for s in SERIES))
    write(OUT / "pairwise.tsv", "cap a b both a_only b_only either neither verdict_conflicts", pairwise)
    write(OUT / "virtual-best.tsv", "cap portfolio instance result time_s winning_series", virtual)
    write(OUT / "oracle-summary.tsv", "cap portfolio master_solved oracle_solved master_only oracle_only "
          "both paired master_faster ties median_speedup geometric_mean_speedup", summary)
    write(OUT / "paired-speed.tsv", "cap portfolio instance master_s oracle_s oracle_over_master", paired)
    write(OUT / "validation.tsv", "cap series unique_rows decisive_rows decisive_over_cap raw_sha256", validation)
    write(OUT / "discrepancies.tsv", "cap instance series finding", issues)
    plot(summary, paired)
    source_hashes(OUT, sources)


if __name__ == "__main__":
    main()
