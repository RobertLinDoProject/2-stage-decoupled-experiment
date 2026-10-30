# Two-Stage Decoupled Crowd Evacuation Experiments

本儲存庫提供論文原始 End-to-End 主實驗，以及 Reviewer 1 第一題使用的 Baseline Comparison、分階段故障效果分析與 Fault Attribution 程式。依論文實驗主題查找程式，請從 [實驗索引](experiments/paper_reproduction/README.md) 開始；正式執行參數與 canonical run 請見 [實驗登錄檔](experiments/official/official_experiments.json) 與 [執行指南](experiments/official/README.md)。

## 實驗範圍

| 實驗 | 程式入口 | 呈現方式 |
|---|---|---|
| 原始 End-to-End 主實驗 | `backend/src/two_stage/api/routers/decoupled_experiment.py`、`backend/src/two_stage/application/use_cases/decoupled_2_stage_experiment.py` | 前端 `/`，M0–M9 結果 |
| Baseline Comparison | `backend/src/two_stage/application/services/li_baseline.py`、`li_baseline_experiment.py` 與 `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v8_*.py` | Li baseline API 與離線分析 |
| 分階段故障效果分析 | `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py` | 離線分析 |
| Fault Attribution | `backend/src/two_stage/application/services/fault_attribution.py`、`fault_classification.py` | 前端 `/fault-attribution` |

`experiments/paper_reproduction/` 按研究主題整理入口與程式副本。可執行的原始程式仍位於表列路徑。報告請見 [Reviewer 1 第一題完整實驗報告](Reviewer1_第一題_RouteA_B1_B2_B3_完整實驗報告.md)。

## 執行

需要 Docker Compose。複製 `.env.example` 為 `.env` 後，設定所需模型服務與 API 金鑰：

```powershell
Copy-Item .env.example .env
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

Docker Compose 的前端預設位於 `http://localhost:5273/`。正式 E2E request、preflight 與 Fault Attribution job 的指令在 [執行指南](experiments/official/README.md)。Baseline Comparison 與分階段故障分析的原始 runner、輸入與執行方式，分別見 [Baseline Comparison](experiments/paper_reproduction/baseline_comparison/README.md) 和 [分階段故障分析](experiments/paper_reproduction/fault_attribution/stagewise_failure_analysis/README.md)。

## 資料與重現限制

感知與拓樸輸入位於 `data/`。Canonical E2E M0–M9、Li baseline job、Fault Attribution job，以及離線分析輸出位於 `storage/`、`experiments/exp_a/` 的指定路徑。大型結果不會因程式副本而自動納入 Git；若資料未公開，請依各實驗指南檢查必要輸入與雜湊，不要以另一版結果取代凍結證據。
