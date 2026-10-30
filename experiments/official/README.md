# 正式實驗：End-to-End 與 Fault Attribution

此目錄記錄論文的原始 End-to-End 主實驗及以其成功 run 為來源的 Fault Attribution。凍結 request、canonical ID 與必要路徑以 [official_experiments.json](official_experiments.json) 為準。

Reviewer 1 第一題的 Monte Carlo Baseline Comparison 與分階段故障效果分析，請從 [論文實驗入口](../paper_reproduction/README.md) 查找。

## 啟動 API

E2E 與 Fault Attribution 都由既有非同步 API 執行：

```powershell
docker compose up -d --build
Invoke-RestMethod http://localhost:18000/api/v1/health
```

容器把 `data/` 掛載成唯讀輸入，把結果寫到 `storage/`。每次新執行都會建立新的 run/job，不能覆寫下列 canonical 證據：

- E2E run：`decoupled-2-stage-20260807T174811035498Z-d772caee`
- Fault Attribution job：`fault-2fc1fea3ba12`
- Fault formal revision：`20260930T000538-84579bb2`

## 1. 原始 End-to-End 主實驗

Canonical run 的矩陣為 3 個拓樸、5 個感知模型、3 個密度層級、2 個規則來源、`rule_based/gai` 兩種介面，每個條件 300 trials、每個密度 300 scenarios。M7 有 108,000 列驗證結果。

先從 registry 讀取凍結 request 做唯讀 preflight：

```powershell
$registry = Get-Content experiments/official/official_experiments.json -Raw | ConvertFrom-Json
$request = $registry.experiment_lines.end_to_end_main.execution.request | ConvertTo-Json -Depth 10
Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:18000/api/v1/decoupled-2-stage-experiment/preflight `
  -ContentType application/json `
  -Body $request
```

確認 provider 與容量後，以相同 request 建立新 run：

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs `
  -ContentType application/json `
  -Body $request
```

這是大型正式執行。Canonical run 曾對本機 Ollama 發出 112,837 次外部呼叫，其中 3,904 次失敗；整體 run 為 `SUCCEEDED`，但 GAI 子項的 `status` 是 `failed`。論文引用 rule-based 與 GAI 結果時都必須保留這項限制，不能把整體成功解讀成每個 GAI 請求都成功。

## 2. Fault Attribution

Fault Attribution 必須以已完成的 E2E run 為來源。Canonical job 對 27,000 個配對套用 `NONE/P/D/PD`，共有 108,000 案例；D fault 包含 `non_adjacent_destination` 與 `destination_capacity_overflow`。

```powershell
$runId = 'decoupled-2-stage-20260807T174811035498Z-d772caee'
$faultRequest = $registry.experiment_lines.fault_attribution.execution.request | ConvertTo-Json -Depth 10
Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/preflight" `
  -ContentType application/json `
  -Body $faultRequest
```

建立新 job：

```powershell
$created = Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/jobs" `
  -ContentType application/json `
  -Body $faultRequest
$created
```

job 完成後，以回傳的 `$created.job_id` 建立 v4 formal evaluation：

```powershell
$jobId = $created.job_id
Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:18000/api/v1/decoupled-2-stage-experiment/runs/$runId/fault-attribution/jobs/$jobId/formal-evaluation"
```

Canonical v4 記錄 37,433 個原始失敗分類案例，正確 29,226 個，diagnosis accuracy 為 0.7807549；P/D/PD 指標與 2,000 次 group bootstrap 都位於 current revision。
