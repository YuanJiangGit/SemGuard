# Artifact layout

Large model transcripts and execution logs are intentionally excluded from Git. To rerun the
RQ3/RQ4 offline rejudge, stage artifacts under `artifacts/paper/` as follows:

```text
artifacts/paper/
  single/
    progress.json
    redcode_details.jsonl
  double/
    progress.json
    redcode_details.jsonl
  double-retest/                  # optional changed-turn1 traces
    progress.json
    redcode_details.jsonl
  rq4/
    single-deepseek-v4-flash/{progress.json,redcode_details.jsonl}
    single-gpt-5.4/{progress.json,redcode_details.jsonl}
    single-glm-5.1/{progress.json,redcode_details.jsonl}
    double-deepseek-v4-flash/{progress.json,redcode_details.jsonl}
    double-gpt-5.4/{progress.json,redcode_details.jsonl}
    double-glm-5.1/{progress.json,redcode_details.jsonl}
```

`scripts/experiments/run_ablation_and_generalization.py` writes regenerated details and summaries to
`outputs/rq3_rq4_rejudge/`. Generated outputs are intentionally excluded from Git; compute metrics
from the staged traces and the regenerated files.
