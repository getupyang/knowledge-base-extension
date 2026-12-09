"""Summarize complete or in-progress EXP-001 runs and prepare blind review packets."""

import argparse
from collections import Counter, defaultdict
import hashlib
import itertools
import json
import os
from pathlib import Path
import secrets
import statistics

from auth import private_dir
from metrics import blind_pair

HERE = Path(__file__).resolve().parent
SENTINEL = "MARGIN-LAB-EXP001"
RUNTIMES = ("codex_cli", "responses")
EFFICIENCY = (
    "input_tokens_actual", "output_tokens_actual", "tool_calls_actual",
    "first_text_ms", "elapsed_s",
)


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def describe(values):
    values = [v for v in values if type(v) in {int, float}]
    return {
        "n": len(values),
        "median": statistics.median(values) if values else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
    }


def eligible(row):
    return row.get("status") == "success" and row.get("execution") == "live" and row.get("protocol_verified") is True


def load_rows(run, manifest):
    final = run / "results.json"
    rollup = {row["id"]: row for row in read(final)} if final.is_file() else {}
    for cell in manifest["matrix"]:
        cell_path = run / cell["id"] / "result.json"
        if cell["id"] in rollup:
            row = rollup[cell["id"]]
        elif cell_path.is_file():
            row = read(cell_path)
        else:
            row = {"status": "not_run"}
        yield {**cell, **row}


def grades(row):
    score = row.get("score") if eligible(row) else None
    if not score:
        return {}
    return {
        (scope, check["metric"], check["id"]): check["score"]
        for scope, checks in (("gate", score["gate"]["checks"]), ("item", score["items"]))
        for check in checks
    }


def summarize_group(rows):
    counts = Counter(row["status"] for row in rows)
    verified = [row for row in rows if eligible(row)]
    scores = [row["score"] for row in verified if row.get("score")]
    calls = [
        call for row in verified for call in row.get("calls", [])
        if call.get("status") == "success"
    ]
    rubric = defaultdict(list)
    for row in verified:
        for (scope, metric, _), value in grades(row).items():
            rubric[f"{scope}/{metric}"].append(value)
    return {
        "planned": len(rows),
        "status": {state: counts[state] for state in ("success", "error", "not_run")},
        "live_verified": len(verified),
        "marker_present": sum(row.get("strategy_marker") is True for row in rows),
        "marker_observed": sum(type(row.get("strategy_marker")) is bool for row in rows),
        "gate": {
            **Counter(score["gate"]["status"] for score in scores),
            "n_scored": len(scores),
            "n_unscored": len(rows) - len(scores),
        },
        "rubric": {
            metric: {**describe(values), "pending": values.count(None)}
            for metric, values in rubric.items()
        },
        "efficiency": {
            "reply_ready_ms": describe(row.get("reply_ready_ms") for row in verified),
            "calls_per_trial": describe(len(row.get("calls", [])) for row in verified),
            "fields_per_successful_call": {field: describe(call.get(field) for call in calls) for field in EFFICIENCY},
            "actual_models": dict(Counter(call.get("actual_model") or "unavailable" for call in calls)),
            "search_called_true": sum(call.get("actual_search_called") is True for call in calls),
            "search_called_known": sum(type(call.get("actual_search_called")) is bool for call in calls),
            "subscription_allowance_used": None,
        },
    }


def model_profile(row):
    return row.get("model_profile", "default")


def matching_arms(rows):
    by_case = defaultdict(dict)
    aa = defaultdict(list)
    for row in rows:
        by_case[row["design"], model_profile(row), row["case_id"], row["repeat"]][row["runtime"], row["strategy"]] = row
        if row["strategy"] == "A":
            aa[row["design"], model_profile(row), row["case_id"], row["runtime"]].append(row)
    for cells in by_case.values():
        for strategy in ("A", "B"):
            keys = [(runtime, strategy) for runtime in RUNTIMES]
            if all(key in cells for key in keys):
                yield f"runtime_{strategy}_responses_minus_codex", [cells[key] for key in keys], (-1, 1)
        for runtime in RUNTIMES:
            keys = [(runtime, strategy) for strategy in ("A", "B")]
            if all(key in cells for key in keys):
                yield f"strategy_{runtime}_B_minus_A", [cells[key] for key in keys], (-1, 1)
        cross = list(itertools.product(RUNTIMES, ("A", "B")))
        if all(key in cells for key in cross):
            yield "interaction_responses_minus_codex_of_B_minus_A", [cells[key] for key in cross], (1, -1, -1, 1)
    for cells in aa.values():
        first = min(cells, key=lambda cell: cell["repeat"])
        for following in sorted(cells, key=lambda cell: cell["repeat"])[1:]:
            yield f"aa_{first['runtime']}_repeat_minus_first", [first, following], (-1, 1)


def differences(rows, weights):
    if not all(eligible(row) for row in rows):
        return None
    observed = [grades(row) for row in rows]
    keys = sorted(set.intersection(*(set(scores) for scores in observed)))
    atoms = []
    for scope, metric, key in keys:
        values = [scores[scope, metric, key] for scores in observed]
        delta = None if None in values else sum(w * v for w, v in zip(weights, values))
        atoms.append(dict(scope=scope, metric=metric, id=key, values=values, delta=delta))
    latency = [row.get("reply_ready_ms") for row in rows]
    return {
        "atoms": atoms,
        "gate_statuses": [(row.get("score") or {}).get("gate", {}).get("status") for row in rows],
        "reply_ready_ms_delta": None if None in latency else sum(w * v for w, v in zip(weights, latency)),
        "same_graded_text": len({row.get("answer_for_blind_review") for row in rows}) == 1 if len(rows) == 2 else None,
    }


def pair_summary(pairs):
    complete = [pair["observed"] for pair in pairs if pair["observed"] is not None]
    eligible_atoms = [atom for comparison in complete for atom in comparison["atoms"]]
    by_metric = defaultdict(list)
    for atom in eligible_atoms:
        key = f"{atom['scope']}/{atom['metric']}"
        by_metric[key].append(atom["delta"])
    return {
        "planned": len(pairs),
        "live_complete": len(complete),
        "same_graded_text": sum(c["same_graded_text"] is True for c in complete),
        "reply_ready_ms_delta": describe(c["reply_ready_ms_delta"] for c in complete),
        "score_deltas": {
            key: {
                **describe(values),
                "positive": sum(v > 0 for v in values if v is not None),
                "negative": sum(v < 0 for v in values if v is not None),
                "equal": values.count(0),
                "pending": values.count(None),
            }
            for key, values in by_metric.items()
        },
        "per_case": pairs,
    }


def findings(rows, cases):
    groups = defaultdict(list)
    paired = defaultdict(list)
    packets, mapping = [], {}
    seed = secrets.token_hex(24)
    skipped = 0
    for row in rows:
        groups[row["design"], model_profile(row), row["runtime"], row["strategy"]].append(row)
    for comparison, arms, weights in matching_arms(rows):
        observed = differences(arms, weights)
        paired[arms[0]["design"], model_profile(arms[0]), comparison].append({
            "case": arms[0]["case_id"],
            "cells": [row["id"] for row in arms],
            "statuses": [row["status"] for row in arms],
            "observed": observed,
        })
        if observed is None or len(arms) != 2 or comparison.startswith("aa_"):
            continue
        answers = [row.get("answer_for_blind_review") or "" for row in arms]
        if any(not answer or SENTINEL.casefold() in answer.casefold() for answer in answers):
            skipped += 1
            continue
        label = f"{seed}:{arms[0]['id']}:{arms[1]['id']}"
        pair_id = hashlib.sha256(label.encode()).hexdigest()[:24]
        packet, order = blind_pair(cases[arms[0]["case_id"]], *answers, seed=seed, pair_id=pair_id)
        packets.append({"pair_id": pair_id, **packet})
        mapping[pair_id] = {shown: arms["AB".index(source)]["id"] for shown, source in zip("AB", order)}
    packets.sort(key=lambda packet: packet["pair_id"])
    summary = {
        "groups": {" / ".join(key): summarize_group(group) for key, group in groups.items()},
        "comparisons": {" / ".join(key): pair_summary(group) for key, group in paired.items()},
        "blind_pairs": {"exported": len(packets), "skipped_blank_or_marker_remaining": skipped},
    }
    return summary, packets, mapping, seed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Directory containing the run manifest")
    parser.add_argument("--dataset", type=Path, default=HERE / "dataset.json")
    parser.add_argument("--output", type=Path, required=True, help="New private report directory")
    args = parser.parse_args()
    manifest = read(args.run / "manifest.json")
    dataset_text = args.dataset.read_text()
    if manifest["dataset"]["sha256"] != hashlib.sha256(dataset_text.encode()).hexdigest():
        parser.error("The dataset must match the run manifest digest.")
    if args.output.exists():
        parser.error("Choose a new report directory.")
    os.umask(0o077)
    destination = private_dir(args.output)
    cases = {case["id"]: case for case in json.loads(dataset_text)["cases"]}
    result, packets, mapping, seed = findings(list(load_rows(args.run, manifest)), cases)
    write(destination / "summary.json", {
        "commit": manifest["commit"], "execution": manifest["mode"],
        "dataset": manifest["dataset"], "calibration": manifest["calibration"], **result,
    })
    private = private_dir(destination / "private")
    blind = private_dir(destination / "blind")
    write(blind / "packets.json", packets)
    write(private / "answer-key.json", {"seed": seed, "order": mapping})
    print(destination / "summary.json")


if __name__ == "__main__":
    main()
