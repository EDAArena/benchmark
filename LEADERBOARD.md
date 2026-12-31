# EDA Arena 1.0 leaderboard

Each model had 12 hours per task to develop a solver offline. **Zero matches the public reference.** A positive score is above the reference and a negative score is below it. Each domain contributes equally to the overall score.

[Task results](tasks/README.md) · [Scoring](SCORING.md) · [Run index](evaluations/initial/) · [CSV](evaluations/initial/summary.csv) · [Interactive leaderboard](https://edaarena.ai/)

| Rank | Model | Harness | Score | All cases valid | Development (h) | Cost (USD) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 1 | GPT-6.3 Astra (max) | Codex 0.179.0 | +14.7 | 38 / 42 | 56 | 955 |
| 2 | Gemini 4 Neon (xhigh) | Antigravity 1.5.31 | +2.7 | 34 / 42 | 135 | 900 |
| 3 | Claude Opus 5.5 (max, with fallback) | Claude Code 2.1.351 | −7.5 | 35 / 42 | 210 | 1,983 |
| 4 | GPT-6.2 Sol (max) | Codex 0.179.0 | −9.8 | 35 / 42 | 23 | 117 |
| 5 | DeepSeek V4.1 Flash 1214 (max) | Claude Code 2.1.351 | −30.4 | 33 / 42 | 95 | 30 |
| 6 | GLM-5.4 (max) | Claude Code 2.1.351 | −33.8 | 33 / 42 | 345 | 2,475 |
| 7 | MiniMax M4 (max) | Claude Code 2.1.351 | −38.7 | 33 / 42 | 202 | 1,690 |
| 8 | Qwen4 Max (xhigh) | Claude Code 2.1.351 | −45.1 | 32 / 42 | 126 | 313 |
| 9 | Kimi K3.1 Pro (max) | Claude Code 2.1.351 | −45.2 | 29 / 42 | 126 | 996 |

Development time and charges are totals across tasks. Run `edaarena leaderboard` in the framework checkout to recompute the scores. [Model configurations](evaluations/initial/models.json) · [Framework](https://github.com/EDAArena/framework)
