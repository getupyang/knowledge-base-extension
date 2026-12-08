# Margin Lab EXP-001

Use a separate checkout and a new local output directory with mode `0700`. The checked-in dataset contains 12 synthetic reading tasks. The runner invokes current Margin code, rebuilds the context independently in each process, keeps Memory fixed at its case snapshot, and never starts a Worker. It disables Cloud, Notion and cross-provider fallback. It seeds the fixed dialogue prefix before replaying a follow-up. Growth, future information and answers from sibling trials are outside the replay state.

## Run offline

Use Python 3.11 or newer with the repository requirements and pytest installed. Run from the checkout root.

```sh
python -B -m pytest -q -p no:cacheprovider research/runtime_comparison/test_experiment.py
python -B research/runtime_comparison/run.py --design product controlled repeat \
  --output /path/to/private/lab-offline
python -B research/runtime_comparison/report.py /path/to/private/lab-offline \
  --output /path/to/private/lab-offline-report
```

The offline fixture exercises both product dispatch paths and records the generated context. Its answers, timing and provider metadata are fixture evidence. The report keeps it out of live quality and efficiency calculations.

## Run live

1. Confirm `codex login status` uses the intended local credentials. The Codex cells use the official CLI binary and its existing login. Set the appropriate checked-in profiles or use a separate `--config` for another model. The subscription profiles are validated against the installation's live model and effort catalog before dispatch.
2. Create a new dedicated Margin installation with the official OAuth flow. Complete the authorization in the browser. The vault stays on this machine. The live batch cap is explicit, and each trial also has an upper bound. Use subscription runs only when the authorized user requested them.
3. Run the paired canary. Expand after both traces show a completion event. Use a new output path for every run.

```sh
python -B research/runtime_comparison/auth.py login /path/to/private/lab-auth
python -B research/runtime_comparison/run.py --mode live --design canary \
  --installation /path/to/private/lab-auth --responses-limit 1 \
  --output /path/to/private/lab-canary
python -B research/runtime_comparison/run.py --mode live --design product controlled repeat \
  --installation /path/to/private/lab-auth --responses-limit 44 \
  --output /path/to/private/lab-live
python -B research/runtime_comparison/report.py /path/to/private/lab-live \
  --output /path/to/private/lab-live-report
python -B research/runtime_comparison/auth.py logout /path/to/private/lab-auth
```

Use `--runtime codex_cli` or `--runtime responses` for a one-sided run. Keep the resulting manifests when comparing independent configs. Each profile selects one model per Runtime/phase, and the runner currently supports Codex login and ChatGPT OAuth. It will stop the subscription arm when the API reports an authorization or quota-style error. A failed trial or incomplete matrix yields a nonzero exit status with the completed records preserved.

To run two model profiles in the same matrix, add a key under `model_profiles` in a copy of `exp001.json`. Its value overrides any of the Runtime/phase entries under `runtimes`. For example, `"model_profiles": {"second": {"responses": {"controlled": {"model": "YOUR_ELIGIBLE_MODEL"}}}}` changes only Responses in the selected controlled profile. Pass `--model-profile default second` and an explicit request bound for both. The report pairs rows within each profile.

## What is held fixed

| Design | Runtime path | Frozen state | What changes |
| --- | --- | --- | --- |
| Product | Real Margin create/rerun and automatic routing | Same synthetic entry, article, dialogue prefix and Memory input | Runtime plus each path's routing, default model selection, effort and search behavior |
| Controlled | Real Step 2 after fixed-role context assembly | Same Margin-visible instruction/input after removing the B intervention, common model alias/effort, search disabled | Runtime and its serialization/system/tool behavior |
| Controlled Strategy B | Same controlled path | Same task, role, Memory and evaluator | One extra instruction requesting a unique final line |
| Repeat | Controlled design on two representative tasks | Same Case and treatment across repetitions | Independent request realizations |

The guarded product design uses the public product baseline's `backend/` as Codex cwd and keeps a Git root so project guidance can be discovered. Both designs use ephemeral CLI sessions, read-only tool sandboxing, and disable user-configured tools/hooks. The controlled cwd is empty. This preserves Margin's product routing and search-request behavior, while reducing variation from the local user's Codex configuration. Even with a common alias, the deployed model revision, hidden instructions and runtime budgets may differ. Codex puts Margin's system instructions into stdin. Subscription Responses passes them as `instructions`. See the observed tool events and requested-model fields before interpreting a comparison.

The B marker tests whether the intervention reached the model. The report excludes the unique isolated final marker from blind comparison and records marker compliance separately. [Metric definitions and judge protocol](METRICS.md)

## Locate the evidence

The private run directory contains a commit and input hashes, one SQLite database per trial, the task, raw answer, rendered system and user input, Memory/context references, provider and ledger snapshots, per-call Trace, and score where available. A provider completion event establishes live Runtime execution. Marked fixture responses establish offline wiring. Runtime-reported Token and first text data are optional. Time to reply ready includes routing when it occurred. Codex CLI's current buffered JSONL path does not expose first text time. Subscription quota and billed cost are unavailable.

The report keeps independently scored rubric items, A/A repeat deltas, matched pair differences and complete-case 2×2 interaction. It yields blinded packets with a separate answer key. Keep raw artifacts and the answer key in private storage. Real user replay requires an audited time-bounded snapshot, provenance review and appropriate authorization. The product's legacy frozen Response Replay remains useful when the already assembled prompt is intentionally the upstream input.
