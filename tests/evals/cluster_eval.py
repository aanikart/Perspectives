"""Clustering eval: pairwise precision/recall on the frozen, hand-labeled pairs.

    python -m tests.evals.cluster_eval [--llm-check]

Runs the pipeline's own grouping (pipeline/cluster.py: MiniLM embeddings of "title. abstract",
the HIGH/LOW bands, union-find, chaining guard, optional LLM borderline check) over ALL frozen
articles at once (no 48-hour window: they are from a fixed date). Thresholds come from
pipeline/config.py unchanged. A pair is predicted "same event" if both articles end up in the
same story.

Data comes only from tests/evals/data.py (frozen files), never the live database. Clustering
runs through cluster.cluster_articles(), which doesn't touch the database. Each run's per-pair
details are saved to tests/evals/results/cluster_{off,on}.json, and the Clustering section of
tests/evals/results.md is rebuilt from those files plus the history files: the first evaluation
(cluster_{off,on}_v1.json, labels as first reported) and the rejected looser guard
(cluster_{off,on}_v2_rejected.json), so the design history stays visible.
The --llm-check run makes real API calls; its token usage is saved to llm_usage as "eval-...".
"""
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from pipeline import cluster, config, llm
from tests.evals.data import EVALS, load_cluster_articles, load_cluster_pairs

RESULTS_DIR = EVALS / "results"
RESULTS_MD = EVALS / "results.md"


def band(sim: float) -> str:
    return "high" if sim >= config.CLUSTER_HIGH else "borderline" if sim >= config.CLUSTER_LOW else "low"


def run(llm_check: bool) -> dict:
    articles = list(load_cluster_articles().values())
    for a in articles:
        a["title"] = a["headline"]          # the pipeline expects "title"
    index = {a["id"]: i for i, a in enumerate(articles)}

    usage = llm.Usage()
    res, emb = cluster.cluster_articles(articles, llm_check=llm_check, usage=usage)
    stats, groups = res.stats, res.groups
    verdicts = {frozenset((v["a"], v["b"])): None if v["same_event"] is None
                else {"same_event": v["same_event"], "reason": v["reason"]} for v in res.verdicts}
    story_of = {articles[i]["id"]: g for g, members in enumerate(groups) for i in members}
    headline = {a["id"]: f"{a['outlet']}: {a['title']}" for a in articles}

    pairs = []
    for p in load_cluster_pairs():
        sim = float(emb[index[p["id_a"]]] @ emb[index[p["id_b"]]])
        key = frozenset((p["id_a"], p["id_b"]))
        pairs.append({**p, "cosine": round(sim, 4), "band": band(sim),
                      "predicted": "yes" if story_of[p["id_a"]] == story_of[p["id_b"]] else "no",
                      "llm_asked": key in verdicts, "llm": verdicts.get(key)})

    result = {"mode": "on" if llm_check else "off", "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "low": config.CLUSTER_LOW, "high": config.CLUSTER_HIGH, "stats": stats,
              "total_llm_verdicts": len(verdicts), "pairs": pairs, "usage": None,
              "all_llm_verdicts": res.verdicts,
              "guard_splits": [{**s, "article_headline": headline[s["article"]],
                                "against_headline": headline[s["against"]]} for s in res.splits]}
    if llm_check:
        run_id = "eval-cluster-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        usage.save(run_id)
        result["usage"] = {"run_id": run_id, "rows": usage.rows(run_id), "summary": usage.summary()}
    return result


def metrics(pairs: list[dict]) -> dict:
    c = {k: 0 for k in ("TP", "FP", "FN", "TN")}
    for p in pairs:
        gold, pred = p["same_event"].strip().lower() == "yes", p["predicted"] == "yes"
        c[("T" if gold == pred else "F") + ("P" if pred else "N")] += 1
    prec = c["TP"] / (c["TP"] + c["FP"]) if c["TP"] + c["FP"] else 0.0
    rec = c["TP"] / (c["TP"] + c["FN"]) if c["TP"] + c["FN"] else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {**c, "precision": prec, "recall": rec, "F1": f1, "accuracy": (c["TP"] + c["TN"]) / len(pairs)}


def kind(p: dict) -> str:
    gold, pred = p["same_event"].strip().lower() == "yes", p["predicted"] == "yes"
    return ("T" if gold == pred else "F") + ("P" if pred else "N")


def pair_line(p: dict) -> str:
    s = (f"- {p['outlet_a']}: \"{p['headline_a']}\" / {p['outlet_b']}: \"{p['headline_b']}\" "
         f"(cos {p['cosine']:.3f}, {p['band']}, label {p['same_event']})")
    if p["llm_asked"]:
        v = p["llm"]
        s += " LLM: no answer" if v is None else f" LLM: {'same' if v['same_event'] else 'different'}: {v['reason']}"
    elif p["band"] == "borderline":
        s += " LLM: not asked"
    return s


def relabel(pairs: list[dict], labels: dict) -> list[dict]:
    """The same predictions, scored against the current labels (labels can be corrected later)."""
    return [{**p, "same_event": labels[(p["id_a"], p["id_b"])]} for p in pairs]


def row(name: str, pairs: list[dict]) -> str:
    m = metrics(pairs)
    return (f"| {name} | {m['TP']} | {m['FP']} | {m['FN']} | {m['TN']} | {m['precision']:.2f} | "
            f"{m['recall']:.2f} | {m['F1']:.2f} | {m['accuracy']:.2f} |")


def section(runs: dict, v1: dict | None = None, rejected: dict | None = None) -> str:
    out = ["## Clustering", ""]
    any_run = next(iter(runs.values()))
    labels = {(p["id_a"], p["id_b"]): p["same_event"] for p in load_cluster_pairs()}
    n_yes = sum(v == "yes" for v in labels.values())
    out.append(f"Method: pipeline/cluster.py grouping over all 156 frozen articles; {len(labels)} hand-labeled "
               f"pairs ({n_yes} yes / {len(labels) - n_yes} no); bands HIGH >= {any_run['high']}, "
               f"LOW >= {any_run['low']}, chosen a priori, not tuned on this set. A pair counts as \"same\" "
               f"if both articles land in the same story.")
    header = ["| Version | TP | FP | FN | TN | Precision | Recall | F1 | Accuracy |",
              "|---|---|---|---|---|---|---|---|---|"]
    if v1 or rejected:
        out += ["", "### How evaluation shaped the design", "",
                "Strict guard (current): every pair in a story must be >= LOW. A looser guard (every "
                "article >= LOW to the story's main, most central, article) was tried after the first "
                "evaluation and rejected: it tied overall but broke a direct 0.728 match, and for this app "
                "a wrong merge is worse than a missed one (docs/design_decisions.md). Label corrections "
                "by the labeler after re-checking: rows 2, 30 and 63 yes -> no (see README.md). "
                "\"Corrected labels\" rows score the same predictions against the current labels. "
                "These pairs informed "
                "those decisions, so they are not a clean held-out test; see the held-out plan in README.md.",
                ""] + header
        for mode in ("off", "on"):
            if v1 and mode in v1:
                out.append(row(f"First evaluation, LLM {mode}, labels as first reported", v1[mode]["pairs"]))
        for mode in ("off", "on"):
            if rejected and mode in rejected:
                out.append(row(f"Rejected looser guard, LLM {mode}, corrected labels",
                               relabel(rejected[mode]["pairs"], labels)))
        for mode in ("off", "on"):
            if mode in runs:
                out.append(row(f"**Current (strict guard), LLM {mode}**, corrected labels",
                               relabel(runs[mode]["pairs"], labels)))
    out += ["", "### Current version (strict guard)", "",
            "The LLM-on numbers come from the first live run (same rule; not re-run, to avoid new API "
            "calls). That run predates split logging, so its guard splits are not listed."] + [""] + header
    for mode in ("off", "on"):
        if mode in runs:
            out.append(row(f"LLM check {mode}", relabel(runs[mode]["pairs"], labels)))
    runs = {m: {**r, "pairs": relabel(r["pairs"], labels)} for m, r in runs.items()}
    pairs = any_run["pairs"]
    out += ["", "Labeled pairs per similarity band (label yes / no):", "",
            "| Band | Pairs | yes | no |", "|---|---|---|---|"]
    for b in ("high", "borderline", "low"):
        inb = [p for p in pairs if p["band"] == b]
        y = sum(p["same_event"].lower() == "yes" for p in inb)
        out.append(f"| {b} | {len(inb)} | {y} | {len(inb) - y} |")
    if "on" in runs:
        r = runs["on"]
        st, u = r["stats"], r["usage"]
        tin = sum(x["input_tokens"] for x in u["rows"])
        tout = sum(x["output_tokens"] for x in u["rows"])
        cost = sum(x["est_cost_usd"] for x in u["rows"])
        lab_border = [p for p in r["pairs"] if p["band"] == "borderline"]
        out += ["", f"LLM-on run ({config.MODEL_CHEAP}, run_id `{u['run_id']}`): {st['llm_calls']} borderline pairs "
                f"asked (cap {config.CLUSTER_MAX_LLM_CALLS}{', CAP HIT' if st['llm_cap_hit'] else ''}), "
                f"{st['llm_merges']} merged, {st['llm_failures']} failed, {st['split_by_guard']} articles split off by "
                f"the chaining guard; {tin} input + {tout} output tokens, "
                f"est. ${cost:.4f}. Labeled borderline pairs with an LLM verdict: "
                f"{sum(p['llm_asked'] for p in lab_border)} of {len(lab_border)}."]
    out += ["", "Run dates: " + ", ".join(f"{m} {runs[m]['date']}" for m in ("off", "on") if m in runs)]
    for mode in ("off", "on"):
        if mode not in runs:
            continue
        for k in ("FP", "FN"):
            wrong = [p for p in runs[mode]["pairs"] if kind(p) == k]
            out += ["", f"### Wrong pairs, LLM check {mode}: {k} ({len(wrong)})", ""]
            out += [pair_line(p) for p in wrong] or ["- none"]
    if "off" in runs and "on" in runs:
        off = {(p["id_a"], p["id_b"]): kind(p) for p in runs["off"]["pairs"]}
        fixed = [p for p in runs["on"]["pairs"] if off[(p["id_a"], p["id_b"])][0] == "F" and kind(p)[0] == "T"]
        broke = [p for p in runs["on"]["pairs"] if off[(p["id_a"], p["id_b"])][0] == "T" and kind(p)[0] == "F"]
        out += ["", f"### Fixed by the LLM check ({len(fixed)})", ""] + ([pair_line(p) for p in fixed] or ["- none"])
        out += ["", f"### Broken by the LLM check ({len(broke)})", ""] + ([pair_line(p) for p in broke] or ["- none"])
    for mode in ("off", "on"):
        if mode in runs:
            if "guard_splits" not in runs[mode]:
                out += ["", f"### Articles split off by the guard, LLM check {mode}", "",
                        "- not recorded (this run predates split logging)"]
                continue
            sp = runs[mode]["guard_splits"]
            out += ["", f"### Articles split off by the guard, LLM check {mode} ({len(sp)})", ""]
            out += [f"- {s['article_headline']} (similarity {s['similarity']:.3f} to "
                    f"{s['against_headline']})" for s in sp] or ["- none"]
    out += ["", "### Cosine per labeled pair", "", "| # | Outlet A | Outlet B | cos | band | label | off | on |",
            "|---|---|---|---|---|---|---|---|"]
    on = {(p["id_a"], p["id_b"]): p["predicted"] for p in runs.get("on", {"pairs": []})["pairs"]}
    off = {(p["id_a"], p["id_b"]): p["predicted"] for p in runs.get("off", {"pairs": []})["pairs"]}
    for n, p in enumerate(sorted(pairs, key=lambda p: -p["cosine"]), 1):
        k = (p["id_a"], p["id_b"])
        out.append(f"| {n} | {p['outlet_a']} | {p['outlet_b']} | {p['cosine']:.3f} | {p['band']} | "
                   f"{p['same_event']} | {off.get(k, '-')} | {on.get(k, '-')} |")
    return "\n".join(out) + "\n"


def write_results_md(runs: dict, v1: dict | None = None, rejected: dict | None = None) -> None:
    text = RESULTS_MD.read_text(encoding="utf-8") if RESULTS_MD.exists() else "# Evaluation results\n\n"
    new = section(runs, v1, rejected)
    pattern = re.compile(r"^## Clustering\n.*?(?=^## |\Z)", re.S | re.M)
    text = pattern.sub(lambda _: new + "\n", text) if pattern.search(text) else text.rstrip() + "\n\n" + new
    RESULTS_MD.write_text(text, encoding="utf-8")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cluster.add_llm_check_flag(parser)
    args = parser.parse_args(argv)
    result = run(args.llm_check)
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / f"cluster_{result['mode']}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    load = lambda name: json.loads((RESULTS_DIR / name).read_text()) if (RESULTS_DIR / name).exists() else None
    runs = {m: r for m in ("off", "on") if (r := load(f"cluster_{m}.json"))}
    v1 = {m: r for m in ("off", "on") if (r := load(f"cluster_{m}_v1.json"))}
    rejected = {m: r for m in ("off", "on") if (r := load(f"cluster_{m}_v2_rejected.json"))}
    write_results_md(runs, v1, rejected)
    m = metrics(result["pairs"])
    print(f"cluster eval (LLM check {result['mode']}): " + ", ".join(
        f"{k} {v:.3f}" if isinstance(v, float) else f"{k} {v}" for k, v in m.items()))
    if result["usage"]:
        print(result["usage"]["summary"], "run_id", result["usage"]["run_id"])


if __name__ == "__main__":
    main()
