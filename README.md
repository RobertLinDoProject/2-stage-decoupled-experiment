# Two-Stage Decoupled Crowd Evacuation Experiments

**Language / 語言:** [繁體中文](#繁體中文) | [English](#english)

---

## 繁體中文

本專案提供「二階段解耦人群疏散」研究的可執行程式，評估人口感知誤差如何影響疏散決策與安全性，並比較不確定性傳播基線與解析式安全驗證、分析各階段故障效應，以及根據控制介入結果歸因故障來源。

請先閱讀[實驗設計與結果摘要](EXPERIMENTAL_RESULTS.md)，了解研究問題、統計分母、主要發現與限制。[實驗索引](experiments/paper_reproduction/README.md)依研究主題整理程式與執行方式；[正式實驗登錄檔](experiments/official/official_experiments.json)列出凍結的實驗請求與 canonical 證據路徑。

### 實驗程式與呈現位置

| 論文實驗部分 | 主要程式 | 前端呈現 |
|---|---|---|
| 端到端疏散評估 | `backend/src/two_stage/api/routers/decoupled_experiment.py`、`backend/src/two_stage/application/use_cases/decoupled_2_stage_experiment.py` | 主頁 `/`，包含 M0–M9 結果 |
| 不確定性傳播基線比較 | `backend/src/two_stage/application/services/li_baseline.py`、`li_baseline_experiment.py` 與 `experiments/exp_a/c4_rule_based_architecture_isolation/` 下的分析程式 | 基線 API 與離線分析；結果彙整於 `/paper-results` |
| 分階段故障效應分析 | `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py` | 離線分析；結果彙整於 `/paper-results` |
| 故障來源歸因 | `backend/src/two_stage/application/services/fault_attribution.py`、`fault_classification.py` | `/fault-attribution` |

`experiments/paper_reproduction/` 依研究主題整理重現材料。其中 `programs/` 是供查閱的原始程式副本；執行時請依各指南使用原始來源路徑。

### 執行論文實驗

需要 Docker Compose。完整論文模式另需在本機啟動 Ollama，並準備指南指定的 Mistral 模型。從 repository 根目錄執行：

```sh
ollama pull mistral:7b-instruct-v0.3-q4_K_M
docker compose -f compose.paper.yml run --rm --build reproduce
```

完整模式會使用登錄檔設定，執行 300 次／條件及兩種決策介面，並產生端到端、基線比較、收斂與門檻敏感度、故障歸因及統計分析。完整執行需要較多時間與磁碟空間；模型推論也可能使新結果與論文的凍結數值略有差異。輸出會寫入 `storage/paper_runs/<run-directory>/`，包含實驗 manifest、表格、圖表及補充分析。

若只想確認程式流程和前端欄位，可執行不需 Ollama 的 smoke mode：

```sh
docker compose -f compose.paper.yml run --rm --build reproduce --mode smoke
```

Smoke mode 是小規模流程檢查，不代表完整論文規模估計。完整設定、續跑方式及模型連線設定請見[論文實驗重現指南](experiments/paper_reproduction/README.md)。

### 啟動互動式前端

```powershell
Copy-Item .env.example .env
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

前端預設網址為 `http://localhost:5273/`。實驗完成後可前往 `http://localhost:5273/paper-results` 查看表格與圖表。正式執行前的檢查與工作請求格式，請參閱[正式執行指南](experiments/official/README.md)；離線分析步驟請參閱[基線比較指南](experiments/paper_reproduction/baseline_comparison/README.md)及[分階段故障分析指南](experiments/paper_reproduction/fault_attribution/stagewise_failure_analysis/README.md)。

### 資料與結果

感知資料與拓樸輸入位於 `data/`。canonical M0–M9 結果、基線與故障分析作業及衍生表格位於 `storage/`，因檔案規模而不納入 Git。重現確切報告數值需要相應的凍結產物與 checksum 驗證；本專案提供的重跑流程則會以登錄輸入產生新的實驗結果。

---

## English

This repository contains executable code for a study of two-stage decoupled crowd evacuation. It evaluates how population-perception error affects evacuation decisions and safety, compares uncertainty-propagation baselines with analytic safety validation, measures stagewise failure effects, and attributes failure sources from controlled interventions.

Read [Experimental Design and Results](EXPERIMENTAL_RESULTS.md) for the research questions, denominators, findings, and limitations. The [experiment index](experiments/paper_reproduction/README.md) maps each study topic to source code and run instructions. The [official experiment registry](experiments/official/official_experiments.json) records frozen requests and canonical evidence paths.

### Experiment map

| Study component | Main source | Frontend presentation |
|---|---|---|
| End-to-end evacuation evaluation | `backend/src/two_stage/api/routers/decoupled_experiment.py` and `backend/src/two_stage/application/use_cases/decoupled_2_stage_experiment.py` | Main page `/`, including M0–M9 results |
| Uncertainty-propagation baseline comparison | `backend/src/two_stage/application/services/li_baseline.py`, `li_baseline_experiment.py`, and analysis runners under `experiments/exp_a/c4_rule_based_architecture_isolation/` | Baseline API and offline analyses; results are summarized at `/paper-results` |
| Stagewise failure-effect analysis | `experiments/exp_a/c4_rule_based_architecture_isolation/run_c4_v9_decoupling_effects.py` | Offline analysis; results are summarized at `/paper-results` |
| Fault-source attribution | `backend/src/two_stage/application/services/fault_attribution.py` and `fault_classification.py` | `/fault-attribution` |

The `experiments/paper_reproduction/` directory groups reproduction materials by study topic. Its `programs/` directories contain source copies for inspection; follow each guide to run the canonical source paths.

### Run the paper experiments

Docker Compose is required. The full paper mode also requires a local Ollama server and the Mistral model listed in the guide. From the repository root, run:

```sh
ollama pull mistral:7b-instruct-v0.3-q4_K_M
docker compose -f compose.paper.yml run --rm --build reproduce
```

The full mode uses the registered configuration, runs 300 trials per condition with both decision interfaces, and generates end-to-end, baseline-comparison, convergence and threshold-sensitivity, fault-attribution, and statistical analyses. It requires substantial time and disk space. Model inference may cause newly generated results to differ slightly from the paper's frozen values. Outputs are written to `storage/paper_runs/<run-directory>/`, including the experiment manifest, tables, figures, and supplementary analyses.

To check the workflow and frontend fields without Ollama, run the small smoke mode:

```sh
docker compose -f compose.paper.yml run --rm --build reproduce --mode smoke
```

Smoke mode checks the workflow at reduced scale; it does not produce paper-scale estimates. See the [paper experiment reproduction guide](experiments/paper_reproduction/README.md) for the full configuration, resume instructions, and model connection settings.

### Launch the interactive frontend

```powershell
Copy-Item .env.example .env
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

The frontend is available at `http://localhost:5273/` by default. After an experiment finishes, view its tables and figures at `http://localhost:5273/paper-results`. See the [formal execution guide](experiments/official/README.md) for preflight checks and job requests, and the [baseline comparison guide](experiments/paper_reproduction/baseline_comparison/README.md) and [stagewise failure-analysis guide](experiments/paper_reproduction/fault_attribution/stagewise_failure_analysis/README.md) for offline analysis steps.

### Data and results

Perception data and topology inputs are in `data/`. Canonical M0–M9 results, baseline and fault-analysis jobs, and derived tables are stored in `storage/` and excluded from Git because of their size. Reproducing the exact reported values requires the relevant frozen artifacts and checksum validation. The rerun workflow in this repository generates new results from the registered inputs.
