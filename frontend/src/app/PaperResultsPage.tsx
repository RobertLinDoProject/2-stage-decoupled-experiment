import { getLanguage, tr } from "../i18n";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import DownloadIcon from "@mui/icons-material/Download";
import RefreshIcon from "@mui/icons-material/Refresh";
import ScienceIcon from "@mui/icons-material/Science";
import {
  Alert, Box, Button, Chip, CircularProgress, Container, FormControl, InputLabel, LinearProgress,
  MenuItem, Paper, Select, Stack, Tab, Table, TableBody, TableCell, TableContainer,
  TableHead, TablePagination, TableRow, Tabs, ToggleButton, ToggleButtonGroup, Typography
} from "@mui/material";
import { useCallback, useEffect, useMemo, useState } from "react";

type RunListItem = {
  directory_id: string;
  run_id?: string;
  mode: string;
  status: string;
  current_stage?: string | null;
  error?: string | null;
  progress_percent?: number;
  experiment_progress?: { status?: string; stage_id?: string; message?: string } | null;
  created_at: string;
  completed_stages: string[];
  stage_count: number;
  configuration: {
    root_seed?: number;
    trial_count_per_condition?: number;
    scenarios_per_regime?: number;
    topology_ids: string[];
    model_ids: string[];
    regimes: string[];
    interfaces: string[];
  };
  gai_execution?: { enabled?: boolean; status?: string; external_call_count?: number };
};
type Dataset = {
  id: string; label: string; filename: string; available: boolean; columns: string[];
  row_count: number; bytes?: number; error?: string;
};
type PaperTable = {
  id: string; label: string; title: string; group: string; description: string;
  available: boolean; complete: boolean; datasets: Dataset[];
};
type PaperFigure = {
  id: string; label: string; title: string; description: string;
  available: boolean; data_available: boolean;
};
type PaperRun = RunListItem & { tables: PaperTable[]; figures: PaperFigure[] };
type TablePage = {
  table_id: string; dataset_id: string; title: string; dataset_label: string;
  columns: string[]; rows: Array<Record<string, string>>; offset: number; limit: number; total: number;
};

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:18000/api/v1").replace(/\/$/, "");
const REQUESTED_RUN_ID = new URLSearchParams(window.location.search).get("run") ?? "";
const PAPER_STAGE_LABELS: Record<string, string> = {
  queued: "等待背景工作",
  end_to_end: "端到端主實驗",
  monte_carlo_baseline: "Monte Carlo 基線",
  fault_attribution: "故障來源歸因",
  common_decision_evaluation: "共同決策樣本整理",
  safety_comparison: "安全驗證比較",
  monte_carlo_convergence: "Monte Carlo 收斂分析",
  threshold_sensitivity: "安全門檻敏感度",
  sampling_budget: "抽樣預算分析",
  calibration_and_runtime: "校準與執行時間分析",
  stagewise_failure_effects: "分階段故障效應",
  mistral_single_step: "Mistral 單步重複性分析",
  mistral_full_episodes: "Mistral 完整疏散重複性分析",
  export: "論文表格與圖表匯出"
};
const TABLE_LABELS: Record<string, string> = {
  table_01: "I · 研究場域", table_02: "II · 節點容量", table_03: "III · 路徑成本",
  table_04: "IV · 端到端結果", table_05: "V · 決策介面", table_06: "VI · 基線比較",
  table_07: "VII · 故障歸因", table_08a: "VIII-A · 跨拓樸", table_08b: "VIII-B · 跨介面",
  stagewise_effects: "補充 · 分階段效應",
  supplement_convergence: "補充 · Monte Carlo 收斂",
  supplement_threshold_sensitivity: "補充 · 安全門檻敏感度"
};
const COLUMN_LABELS: Record<string, string> = {
  topology_id: "拓樸", nodes: "節點數", source_zones: "來源區數", exits: "出口數",
  human_directed_edges: "人工規則有向邊數", ai_directed_edges: "AI 規則有向邊數",
  source_capacity: "來源區總容量", high_population: "高密度人數", high_scenario_count: "高密度情境數",
  low_population: "低密度人數", low_scenario_count: "低密度情境數", medium_population: "中密度人數",
  medium_scenario_count: "中密度情境數", node_id: "節點 ID", node_type: "節點類型",
  is_source_eligible: "可否為來源區", capacity: "容量", source_id: "起點節點", target_id: "終點節點",
  traversal_cost: "通行成本", model_id: "感知模型", ground_truth_regime: "密度情境",
  decision_interface: "決策介面", availability: "資料狀態", trial_count: "規劃試驗數",
  executed_trial_count: "完成試驗數", r_ideal: "理想輸入可靠度", r_deploy: "部署可靠度",
  delta_r: "可靠度差值", risk_consistency: "風險一致性", action_consistency: "行動一致性",
  rule_violation_rate: "規則違反率", metric: "指標", monte_carlo: "Monte Carlo baseline",
  two_stage: "Two-Stage", difference: "差值（Two-Stage − baseline）", matched_cases: "配對案例數",
  source: "已知故障來源", predicted_P: "判為 P", predicted_D: "判為 D", predicted_PD: "判為 PD",
  predicted_UNRESOLVED: "未能判定", precision: "Precision", recall: "Recall", f1: "F1",
  condition_cells: "條件組數", mean: "平均值", ci95_lower: "95% CI 下界", ci95_upper: "95% CI 上界",
  omnibus_p: "整體檢定 p 值", paired_conditions: "配對條件數", ci_excludes_zero: "區間未含 0 的組數",
  bh_q_below_0_05: "BH q < 0.05 的組數",
  scope: "分析範圍", group: "分組", pair_count: "配對數", R_ideal: "理想可靠度",
  R_deploy: "部署可靠度", delta_R_net: "可靠度淨變化", decision_changed_count: "決策改變數",
  decision_changed_rate: "決策改變率", validity_changed_count: "驗證結果改變數",
  validity_changed_rate: "驗證結果改變率", validity_change_given_decision_change: "決策改變時的驗證改變率",
  analysis_set: "分析資料集", group_count: "完整配對組數", F00_none_failure_rate: "F00 無故障失敗率",
  F10_perception_failure_rate: "F10 僅感知故障失敗率", F01_decision_failure_rate: "F01 僅決策故障失敗率",
  F11_combined_failure_rate: "F11 雙重故障失敗率", perception_effect: "感知效應",
  decision_effect: "決策效應", combined_effect: "合併效應", interaction_effect: "交互效應",
  combined_increment_over_perception: "雙重故障相對感知效應增量",
  combined_increment_over_decision: "雙重故障相對決策效應增量", selection_rule: "納入規則",
  pattern: "四組結果模式", count: "案例數", rate: "比例", cluster_bootstrap_ci_lower: "Cluster bootstrap CI 下界",
  cluster_bootstrap_ci_upper: "Cluster bootstrap CI 上界", interaction_contribution: "交互貢獻",
  interpretation: "模式解讀", fault_type: "故障類型", itt_group_count: "ITT 配對組數",
  itt_F00: "ITT F00", itt_F10: "ITT F10", itt_F01: "ITT F01", itt_F11: "ITT F11",
  itt_perception_effect: "ITT 感知效應", itt_decision_effect: "ITT 決策效應",
  itt_combined_effect: "ITT 合併效應", itt_interaction_effect: "ITT 交互效應",
  effective_group_count: "有效介入配對組數", effective_group_rate: "有效介入比例",
  effective_F00: "有效組 F00", effective_F10: "有效組 F10", effective_F01: "有效組 F01",
  effective_F11: "有效組 F11", effective_perception_effect: "有效組感知效應",
  effective_decision_effect: "有效組決策效應", effective_combined_effect: "有效組合併效應",
  effective_interaction_effect: "有效組交互效應",
  sample_count: "Monte Carlo 抽樣數", root_seed: "隨機種子", implementation: "估計方式",
  threshold_p_safe: "安全機率門檻", method: "方法", predicted_unsafe_rate: "預測不安全比例",
  safe_rejection_rate: "安全拒絕率", delta_accuracy: "準確率差值", delta_precision: "精確率差值",
  delta_recall: "召回率差值", delta_f1: "F1 差值", delta_auroc: "AUROC 差值",
  delta_auprc: "AUPRC 差值", delta_unsafe_acceptance_rate: "不安全接受率差值",
  tp: "TP", fp: "FP", fn: "FN", tn: "TN", baseline_auroc: "Baseline AUROC",
  two_stage_auroc: "Two-Stage AUROC", baseline_auprc: "Baseline AUPRC", two_stage_auprc: "Two-Stage AUPRC",
  mean_abs_score_difference: "分數平均絕對差", max_abs_score_difference: "分數最大絕對差",
  nested_prefix: "巢狀抽樣序列"
};
const VALUE_LABELS: Record<string, string> = {
  fcu: "逢甲校園（fcu）",
  taichung_lantern_festival: "臺中燈會（taichung_lantern_festival）",
  taipei_new_years_eve: "臺北跨年（taipei_new_years_eve）",
  rtdetr_det_v1: "RT-DETR 偵測模型（rtdetr_det_v1）",
  LOW: "低密度（LOW）", MEDIUM: "中密度（MEDIUM）", HIGH: "高密度（HIGH）",
  rule_based: "規則式（rule-based）", gai: "生成式 AI（GAI）",
  available: "可用", unavailable: "未提供",
  accuracy: "準確率（Accuracy）", precision: "精確率（Precision）", recall: "召回率（Recall）",
  specificity: "特異度（Specificity）", balanced_accuracy: "平衡準確率（Balanced accuracy）",
  auroc: "AUROC", auprc: "AUPRC", unsafe_acceptance_rate: "不安全接受率",
  Reliability: "可靠度（Reliability）", "Violation Rate": "違反率（Violation Rate）",
  "Risk Consistency": "風險一致性（Risk Consistency）", "Action Consistency": "行動一致性（Action Consistency）",
  P: "感知故障（P）", D: "決策故障（D）", PD: "雙重故障（PD）",
  non_adjacent_destination: "非相鄰目的地", destination_capacity_overflow: "目的地容量超限",
  intent_to_treat_all_generated_groups: "所有完整產生的 2×2 配對組",
  effective_intervention_complete_groups: "實際故障介入有效的完整配對組",
  decision_dominant: "決策故障主導", redundant_or_saturated_failure: "故障重疊或飽和",
  Baseline: "Baseline", "Two-Stage": "Two-Stage", "Two-Stage minus Baseline": "Two-Stage − Baseline",
  vectorized_bernoulli_equivalent: "Bernoulli 等價向量化估計", source_li_baseline: "本次 Li baseline 參考"
};
const TABLE_GROUPS = ["實驗設定", "端到端結果", "基線比較", "故障分析", "統計分析", "補充分析"];

async function api<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`);
  if (!response.ok) throw new Error(await response.text() || `HTTP ${response.status}`);
  return response.json() as Promise<T>;
}

function formatDate(value?: string): string {
  if (!value) return tr("時間未知");
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(getLanguage() === "en" ? "en-US" : "zh-TW");
}

function formatCell(value?: string): string {
  if (value == null || value === "") return "—";
  if (VALUE_LABELS[value]) return tr(VALUE_LABELS[value]);
  if (/^-?\d+$/.test(value)) return Number(value).toLocaleString("zh-TW");
  return value;
}

function missingReason(dataset: Dataset, run?: PaperRun): string {
  if (dataset.error) return dataset.error;
  if (dataset.id === "table_08b_cross_interface") {
    return "這次執行沒有產生跨介面統計。請使用包含 rule-based 與 GAI 的完整實驗，並確保兩種介面都有可配對資料。";
  }
  if (dataset.id === "table_05_decision_interfaces" && !run?.gai_execution?.enabled) {
    return "這次執行未啟用 live GAI，因此無法形成完整的決策介面比較。";
  }
  return "這份表格尚未由所選執行產生；若實驗仍在執行或曾中斷，請完成或續跑後重新整理。";
}

export default function PaperResultsPage() {
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [run, setRun] = useState<PaperRun | null>(null);
  const [activeTableId, setActiveTableId] = useState("table_01");
  const [activeDatasetId, setActiveDatasetId] = useState("table_01_topologies");
  const [tablePage, setTablePage] = useState(0);
  const [rowsPerPage, setRowsPerPage] = useState(25);
  const [tableData, setTableData] = useState<TablePage | null>(null);
  const [loadingRuns, setLoadingRuns] = useState(true);
  const [loadingRun, setLoadingRun] = useState(false);
  const [loadingTable, setLoadingTable] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refreshRuns = useCallback(async () => {
    setLoadingRuns(true);
    setError(null);
    try {
      const items = await api<RunListItem[]>("/paper-results/runs");
      setRuns(items);
      setSelectedRunId((current) => current || REQUESTED_RUN_ID || items[0]?.directory_id || "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "無法載入論文實驗清單");
    } finally {
      setLoadingRuns(false);
    }
  }, []);

  useEffect(() => { void refreshRuns(); }, [refreshRuns]);

  useEffect(() => {
    if (!runs.some((item) => ["queued", "running"].includes(item.status))) return;
    const timer = window.setInterval(() => { void refreshRuns(); }, 2500);
    return () => window.clearInterval(timer);
  }, [refreshRuns, runs]);

  useEffect(() => {
    if (!selectedRunId) {
      setRun(null);
      setTableData(null);
      return;
    }
    let active = true;
    setLoadingRun(true);
    setError(null);
    void api<PaperRun>(`/paper-results/runs/${encodeURIComponent(selectedRunId)}`)
      .then((value) => {
        if (!active) return;
        setRun(value);
        setTablePage(0);
        if (!value.tables.some((table) => table.id === activeTableId)) setActiveTableId(value.tables[0]?.id ?? "table_01");
      })
      .catch((reason: unknown) => {
        if (active) {
          setRun(null);
          setError(reason instanceof Error ? reason.message : "無法讀取此執行結果");
        }
      })
      .finally(() => { if (active) setLoadingRun(false); });
    return () => { active = false; };
  }, [selectedRunId]);

  const selectedRunIsActive = Boolean(run && ["queued", "running"].includes(run.status));
  useEffect(() => {
    if (!selectedRunId || !selectedRunIsActive) return;
    const timer = window.setInterval(() => {
      void api<PaperRun>(`/paper-results/runs/${encodeURIComponent(selectedRunId)}`)
        .then(setRun)
        .catch((reason: unknown) => {
          setError(reason instanceof Error ? reason.message : "無法更新 Paper Results 執行進度");
        });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [selectedRunId, selectedRunIsActive]);

  const activeTable = useMemo(
    () => run?.tables.find((item) => item.id === activeTableId) ?? null,
    [activeTableId, run]
  );
  const activeDataset = useMemo(
    () => activeTable?.datasets.find((item) => item.id === activeDatasetId) ?? activeTable?.datasets[0] ?? null,
    [activeDatasetId, activeTable]
  );

  useEffect(() => {
    if (!activeDataset?.available || !activeTable) {
      setTableData(null);
      return;
    }
    let active = true;
    setLoadingTable(true);
    setError(null);
    const offset = tablePage * rowsPerPage;
    void api<TablePage>(
      `/paper-results/runs/${encodeURIComponent(selectedRunId)}/tables/${encodeURIComponent(activeDataset.id)}?offset=${offset}&limit=${rowsPerPage}`
    )
      .then((value) => { if (active) setTableData(value); })
      .catch((reason: unknown) => {
        if (active) {
          setTableData(null);
          setError(reason instanceof Error ? reason.message : "無法載入表格資料");
        }
      })
      .finally(() => { if (active) setLoadingTable(false); });
    return () => { active = false; };
  }, [activeDataset?.id, activeDataset?.available, activeTable?.id, rowsPerPage, selectedRunId, tablePage]);

  function chooseTable(tableId: string): void {
    const next = run?.tables.find((item) => item.id === tableId);
    setActiveTableId(tableId);
    setActiveDatasetId(next?.datasets[0]?.id ?? "");
    setTablePage(0);
  }

  const configuration = run?.configuration;
  const fullMode = run?.mode === "paper";
  const paperTables = run?.tables.filter((table) => table.id.startsWith("table_")) ?? [];
  const completePaperTables = paperTables.filter((table) => {
    const liveInterfacesAvailable = run?.gai_execution?.enabled && configuration?.interfaces.includes("gai");
    if ((table.id === "table_05" || table.id === "table_08b") && !liveInterfacesAvailable) return false;
    return table.complete;
  }).length;
  const incompletePaperTables = paperTables.length - completePaperTables;

  return (
    <Box className="app-shell">
      <Container maxWidth="xl" className="main-content">
        <Stack spacing={2.5}>
          <Box className="title-band">
            <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} alignItems={{ md: "center" }} justifyContent="space-between">
              <Stack direction="row" spacing={1} alignItems="center">
                <ScienceIcon color="primary" />
                <Box>
                  <Typography variant="h4" component="h1">Paper Results</Typography>
                  <Typography color="text.secondary">{tr("依論文實驗順序檢視拓樸設定、端到端結果、基線比較與故障分析。")}</Typography>
                </Box>
              </Stack>
              <Stack direction="row" spacing={1} flexWrap="wrap">
                <Button component="a" href="/" startIcon={<ArrowBackIcon />} variant="outlined">{tr("返回實驗主頁")}</Button>
                <Button component="a" href="/fault-attribution" variant="outlined">Fault Attribution</Button>
              </Stack>
            </Stack>
          </Box>

          <Paper variant="outlined" sx={{ p: 2.25, borderColor: "#d8e0ea" }}>
            <Stack spacing={1.5}>
              <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} alignItems={{ md: "center" }} justifyContent="space-between">
                <Box>
                  <Typography variant="h6">{tr("選擇實驗執行")}</Typography>
                  <Typography variant="body2" color="text.secondary">{tr("本頁讀取 paper reproduction 產生的資料，不會重算或改寫實驗結果。")}</Typography>
                </Box>
                <Stack direction="row" spacing={1} alignItems="center">
                  <FormControl size="small" sx={{ minWidth: { xs: 240, md: 410 } }} disabled={loadingRuns || runs.length === 0}>
                    <InputLabel id="paper-run-select-label">Paper run</InputLabel>
                    <Select labelId="paper-run-select-label" label="Paper run" value={selectedRunId} onChange={(event) => setSelectedRunId(event.target.value)}>
                      {runs.map((item) => (
                        <MenuItem key={item.directory_id} value={item.directory_id}>
                          {item.mode.toUpperCase()} · {item.directory_id} · {formatDate(item.created_at)}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                  <Button aria-label={tr("重新整理執行清單")} variant="outlined" onClick={() => void refreshRuns()} disabled={loadingRuns}>
                    {loadingRuns ? <CircularProgress size={18} /> : <RefreshIcon />}
                  </Button>
                </Stack>
              </Stack>
              {loadingRuns && <CircularProgress size={22} />}
              {!loadingRuns && runs.length === 0 && (
                <Alert severity="info">{tr("尚無 paper run 輸出。請先依重現指南執行實驗；完成後，產生的表格與圖會出現在這裡。")}</Alert>
              )}
              {error && <Alert severity="error" onClose={() => setError(null)}>{tr(error)}</Alert>}
              {loadingRun && <CircularProgress size={22} />}
              {run && (
                <>
                  {["queued", "running"].includes(run.status) && (
                    <Alert severity="info">
                      <Typography variant="body2"><strong>{tr("目前階段：")}</strong>{tr(PAPER_STAGE_LABELS[run.current_stage ?? ""] ?? run.current_stage ?? run.status)}{run.experiment_progress?.stage_id ? ` · ${run.experiment_progress.stage_id}` : ""}</Typography>
                      <LinearProgress variant="determinate" value={run.progress_percent ?? 0} sx={{ mt: 1, mb: 0.75 }} />
                      <LinearProgress variant="indeterminate" sx={{ mb: 0.75 }} />
                      <Typography variant="caption">{run.completed_stages.length}/{run.stage_count} {tr("階段完成")}{run.experiment_progress?.message ? ` · ${tr(run.experiment_progress.message)}` : ""}</Typography>
                    </Alert>
                  )}
                  {run.status === "failed" && run.error && <Alert severity="error">{run.error}</Alert>}
                  <Box className="paper-results-summary-grid">
                    <SummaryCard label={tr("執行模式")} value={run.mode.toUpperCase()} detail={tr(run.status === "completed" ? "已完成" : run.status)} />
                    <SummaryCard label={tr("實驗條件")} value={`${configuration?.topology_ids.length ?? 0} × ${configuration?.model_ids.length ?? 0} × ${configuration?.regimes.length ?? 0}`} detail={tr("拓樸 × 感知模型 × 密度情境")} />
                    <SummaryCard label={tr("每條件試驗")} value={configuration?.trial_count_per_condition?.toLocaleString(getLanguage() === "en" ? "en-US" : "zh-TW") ?? "—"} detail={getLanguage() === "en" ? `seed ${configuration?.root_seed ?? "—"} · ${configuration?.scenarios_per_regime ?? "—"} scenarios / regime` : `seed ${configuration?.root_seed ?? "—"} · ${configuration?.scenarios_per_regime ?? "—"} 個情境／密度`} />
                    <SummaryCard label={tr("完整表格")} value={`${completePaperTables} / ${paperTables.length}`} detail={incompletePaperTables ? getLanguage() === "en" ? `${incompletePaperTables} table(s) have missing data or omit a comparison interface` : `${incompletePaperTables} 張缺資料或未含比較介面` : tr("論文表格資料均可讀取")} />
                  </Box>
                  {!fullMode && <Alert severity="warning">{tr("目前選取的是小規模") + " "}{run.mode} {tr("執行，適合檢查流程與欄位；請勿把它當作完整論文規模結果解讀。")}</Alert>}
                  {(!run.gai_execution?.enabled || !configuration?.interfaces.includes("gai")) && (
                    <Alert severity="info">{tr("此 run 未包含 live GAI 決策結果。涉及介面差異的表格會照實顯示現有資料或標示未產生，不會補零。")}</Alert>
                  )}
                  <Typography variant="caption" color="text.secondary">
                    {getLanguage() === "en" ? "Run ID: " : "Run ID："}{run.run_id ?? "—"} {tr("· 完成階段") + " "}{run.completed_stages.length}/{run.stage_count} {tr("· 拓樸") + " "}{configuration?.topology_ids.join(getLanguage() === "en" ? ", " : "、") || "—"} {tr("· 模型") + " "}{configuration?.model_ids.join(getLanguage() === "en" ? ", " : "、") || "—"}
                  </Typography>
                </>
              )}
            </Stack>
          </Paper>

          {run && (
            <>
              <Paper variant="outlined" sx={{ p: { xs: 1.25, md: 2.25 }, borderColor: "#d8e0ea" }}>
                <Stack spacing={1.5}>
                  <Box>
                    <Typography variant="h6">{tr("論文結果表格")}</Typography>
                    <Typography variant="body2" color="text.secondary">{tr("依「實驗設定 → 端到端結果 → 基線比較 → 故障與統計分析」排列。點選表格標籤即可檢視完整資料。")}</Typography>
                  </Box>
                  {TABLE_GROUPS.map((group) => {
                    const groupTables = run.tables.filter((table) => table.group === group);
                    if (groupTables.length === 0) return null;
                    return (
                      <Box key={group}>
                        <Typography variant="overline" color="text.secondary">{tr(group)}</Typography>
                        <Tabs
                          value={groupTables.some((table) => table.id === activeTableId) ? activeTableId : false}
                          onChange={(_event, value: string) => chooseTable(value)}
                          variant="scrollable"
                          scrollButtons="auto"
                          aria-label={tr(`${group}表格`)}
                        >
                          {groupTables.map((table) => <Tab key={table.id} value={table.id} label={tr(TABLE_LABELS[table.id] ?? table.label)} />)}
                        </Tabs>
                      </Box>
                    );
                  })}
                  {activeTable && activeDataset && (
                    <Box sx={{ pt: 1 }}>
                      <Stack direction={{ xs: "column", md: "row" }} spacing={1.25} justifyContent="space-between" alignItems={{ md: "center" }}>
                        <Box>
                          <Typography variant="h6">{tr(activeTable.label)}{getLanguage() === "en" ? ": " : "｜"}{tr(activeTable.title)}</Typography>
                          <Typography variant="body2" color="text.secondary">{tr(activeTable.description)}</Typography>
                        </Box>
                        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                          {activeTable.datasets.length > 1 && (
                            <ToggleButtonGroup size="small" exclusive value={activeDataset.id} onChange={(_event, value: string | null) => {
                              if (value) { setActiveDatasetId(value); setTablePage(0); }
                            }} aria-label={tr("表格資料類型")}>
                              {activeTable.datasets.map((item) => <ToggleButton key={item.id} value={item.id}>{tr(item.label)}</ToggleButton>)}
                            </ToggleButtonGroup>
                          )}
                          {activeDataset.available && (
                            <Button
                              component="a"
                              href={`${API_BASE}/paper-results/runs/${encodeURIComponent(run.directory_id)}/tables/${encodeURIComponent(activeDataset.id)}/download`}
                              download size="small" variant="outlined" startIcon={<DownloadIcon />}
                            >{tr("下載 CSV")}</Button>
                          )}
                        </Stack>
                      </Stack>
                      {!activeDataset.available ? (
                        <Alert severity="warning" sx={{ mt: 1.5 }}>{tr(missingReason(activeDataset, run))}</Alert>
                      ) : (
                        <>
                          <Stack direction="row" spacing={1} alignItems="center" sx={{ mt: 1.5, mb: 0.75 }}>
                            <Chip size="small" label={getLanguage() === "en" ? `${activeDataset.row_count.toLocaleString("en-US")} rows` : `${activeDataset.row_count.toLocaleString("zh-TW")} 筆`} />
                            <Typography variant="caption" color="text.secondary">{tr("原始 CSV：")}{activeDataset.filename}</Typography>
                            {loadingTable && <CircularProgress size={16} />}
                          </Stack>
                          <TableContainer sx={{ maxHeight: 560, border: "1px solid #d8e0ea", borderRadius: 1 }}>
                            <Table size="small" stickyHeader aria-label={`${tr(activeTable.label)} ${tr(activeDataset.label)}`}>
                              <TableHead><TableRow>
                                {(tableData?.columns ?? activeDataset.columns).map((column) => (
                                  <TableCell key={column} sx={{ fontWeight: 700, whiteSpace: "nowrap", backgroundColor: "#eef3f8" }}>
                                    {tr(COLUMN_LABELS[column] ?? column.split("_").join(" "))}
                                  </TableCell>
                                ))}
                              </TableRow></TableHead>
                              <TableBody>
                                {(tableData?.rows ?? []).map((row, rowIndex) => (
                                  <TableRow hover key={`${activeDataset.id}-${tableData?.offset ?? 0}-${rowIndex}`}>
                                    {(tableData?.columns ?? activeDataset.columns).map((column) => (
                                      <TableCell key={column} sx={{ whiteSpace: "nowrap" }}>{formatCell(row[column])}</TableCell>
                                    ))}
                                  </TableRow>
                                ))}
                                {!loadingTable && tableData?.rows.length === 0 && (
                                  <TableRow><TableCell colSpan={(tableData?.columns ?? activeDataset.columns).length}>{tr("此資料表沒有資料列。")}</TableCell></TableRow>
                                )}
                              </TableBody>
                            </Table>
                          </TableContainer>
                          <TablePagination
                            component="div" count={tableData?.total ?? activeDataset.row_count} page={tablePage}
                            onPageChange={(_event, nextPage) => setTablePage(nextPage)} rowsPerPage={rowsPerPage}
                            onRowsPerPageChange={(event) => { setRowsPerPage(Number(event.target.value)); setTablePage(0); }}
                            rowsPerPageOptions={[10, 25, 50, 100]} labelRowsPerPage={tr("每頁列數")}
                            labelDisplayedRows={({ from, to, count }) => getLanguage() === "en"
                              ? `${from}–${to} of ${count.toLocaleString("en-US")}`
                              : `${from}–${to} 筆，共 ${count.toLocaleString("zh-TW")} 筆`}
                          />
                        </>
                      )}
                    </Box>
                  )}
                </Stack>
              </Paper>

              <Paper variant="outlined" sx={{ p: { xs: 1.5, md: 2.25 }, borderColor: "#d8e0ea" }}>
                <Stack spacing={1.5}>
                  <Box>
                    <Typography variant="h6">{tr("論文圖表")}</Typography>
                    <Typography variant="body2" color="text.secondary">{tr("圖像由同一個 run 的 CSV 資料產生；可下載原始數據供檢查。")}</Typography>
                  </Box>
                  <Box className="paper-results-figure-grid">
                    {run.figures.map((figure) => (
                      <Paper key={figure.id} variant="outlined" sx={{ p: 1.5, minWidth: 0 }}>
                        <Stack spacing={1}>
                          <Box>
                            <Typography variant="subtitle1" fontWeight={700}>{tr(figure.label)}{getLanguage() === "en" ? ": " : "｜"}{tr(figure.title)}</Typography>
                            <Typography variant="body2" color="text.secondary">{tr(figure.description)}</Typography>
                          </Box>
                          {figure.available ? (
                            <Box component="img"
                              src={`${API_BASE}/paper-results/runs/${encodeURIComponent(run.directory_id)}/figures/${encodeURIComponent(figure.id)}`}
                              alt={`${tr(figure.label)}: ${tr(figure.title)}`}
                              sx={{ width: "100%", maxHeight: 420, objectFit: "contain", backgroundColor: "#fff" }}
                            />
                          ) : <Alert severity="info">{tr("此 run 尚未產生這張圖。")}</Alert>}
                          {figure.data_available && (
                            <Button component="a"
                              href={`${API_BASE}/paper-results/runs/${encodeURIComponent(run.directory_id)}/figures/${encodeURIComponent(figure.id)}/data`}
                              download size="small" startIcon={<DownloadIcon />} sx={{ alignSelf: "flex-start" }}
                            >{tr("下載圖表 CSV")}</Button>
                          )}
                        </Stack>
                      </Paper>
                    ))}
                  </Box>
                </Stack>
              </Paper>
            </>
          )}
        </Stack>
      </Container>
    </Box>
  );
}

function SummaryCard({ label, value, detail }: { label: string; value: string; detail: string }) {
  return (
    <Paper variant="outlined" sx={{ p: 1.5, minWidth: 0, backgroundColor: "#fbfcfe" }}>
      <Typography variant="caption" color="text.secondary">{label}</Typography>
      <Typography variant="h6" sx={{ overflowWrap: "anywhere" }}>{value}</Typography>
      <Typography variant="caption" color="text.secondary">{detail}</Typography>
    </Paper>
  );
}
