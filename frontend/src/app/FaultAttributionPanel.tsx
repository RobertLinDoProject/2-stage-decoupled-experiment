import { getLanguage, tr } from "../i18n";
import FailureClassification, { type Classification } from "./FailureClassification";
import PairedInterventionPatterns, { type PairedAnalysis } from "./PairedInterventionPatterns";
import ScienceIcon from "@mui/icons-material/Science";
import {
  Alert,
  Box,
  Button,
  Checkbox,
  FormControl,
  InputLabel,
  LinearProgress,
  ListItemText,
  MenuItem,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography
} from "@mui/material";
import { useEffect, useMemo, useRef, useState } from "react";

type Selection = { topologyIds: string[]; modelIds: string[]; regimes: string[]; faultTypes: string[] };
type Capability = { available: boolean; topology_ids?: string[]; model_ids?: string[]; regimes?: string[]; fault_types?: string[]; message?: string; limitations?: string[] };
type Job = { job_id: string; status: string; completed_case_count?: number; total_case_count?: number; updated_at?: string; execution_mode?: string; parallel_workers?: number; message?: string; summary?: Summary };
type Summary = { status: string; candidate_case_count: number; case_count: number; effective_injection_count: number; baseline_failure_count: number; not_applicable_count: number; not_failure_count: number; confusion_matrix: Record<string, Record<string, number>>; bootstrap?: { status: string; point?: number; lower?: number; upper?: number; reason?: string }; limitations?: string[] };
type CaseRow = { case_id: string; scenario_id: string; source_label: string; fault_type: string; diagnosis: string; expected_diagnosis: string; injection_applied: boolean; original_valid: boolean; checks: Record<string, { valid: boolean; violation_reasons?: unknown[] }> };
type FormalMetric = { status: string; value?: number; lower?: number; upper?: number; reason?: string; numerator?: number; denominator?: number };
type FormalStratum = { failure_classification?: Classification; paired_intervention_patterns?: PairedAnalysis; topology_id: string; model_id: string; ground_truth_regime: string; fault_type: string; case_count: number; scored_case_count: number; rates: Record<string, FormalMetric>; bootstrap: Record<string, FormalMetric> };
type FormalEvaluation = { version?: string; needs_update?: boolean; update_state?: { status: string; message?: string }; status: string; candidate_case_count: number; bootstrap_parameters?: { seed: number; iterations: number; resampling_unit: string }; complete_result?: { definition: string; case_count: number }; conditional_failure_set?: { definition: string; case_count: number; diagnosis_accuracy?: FormalMetric; bootstrap?: FormalMetric }; overall?: { failure_classification?: Classification; paired_intervention_patterns?: PairedAnalysis; rates: Record<string, FormalMetric>; source_metrics?: Record<string, { case_count: number; original_failure_count: number; failure_scored_count: number; failure_diagnosis_match_count: number; rates: Record<string, FormalMetric> }> }; strata: FormalStratum[]; limitations?: string[] };
type EvidenceAudit = { status: string; readiness: string; case_count: number; candidate_case_count: number; formal_evaluation_available: boolean; formal_evaluation_strata_count: number; diagnosis_contract_test_status: string; diagnosis_contract_rows: number; diagnosis_contract_invalid_rows: number; label_counts: Record<string, number>; original_failure_counts: Record<string, number>; diagnosis_match_counts: Record<string, number>; failure_diagnosis_match_counts: Record<string, number>; unresolved_counts: Record<string, number>; effective_source_pair_counts: { requested_fault_pairs: number; perception_changed_pairs: number; decision_injection_pairs: number }; blind_diagnosis_contract: { source_label_in_diagnosis_inputs: boolean; injection_record_in_diagnosis_inputs: boolean; invariance_test_recorded: boolean; row_level_contract_complete: boolean }; evidence: Array<{ id: string; label: string; status: string; detail: string }>; missing_requirements: string[] };
type Props = { runId: string; topologyIds: string[]; modelIds: string[] };

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:18000/api/v1").replace(/\/$/, "");
const regimes = ["LOW", "MEDIUM", "HIGH"];
const faultTypes = [
  { id: "non_adjacent_destination", label: "非相鄰目的地" },
  { id: "destination_capacity_overflow", label: "目的地容量超限" }
];
const ACTIVE_JOB_STATUSES = ["QUEUED", "RUNNING", "FINALIZING"];
const jobStatusLabel = (status: string): string => tr(({
  QUEUED: "排隊中", RUNNING: "執行中", FINALIZING: "整理結果中（FINALIZING）",
  SUCCEEDED: "完成", FAILED: "失敗", CANCELLED: "已取消", INTERRUPTED_RESUMABLE: "已中斷，可重試"
} as Record<string, string>)[status] ?? status);
const metricText = (metric?: FormalMetric): string => metric?.status === "available" && typeof metric.value === "number" ? `${(metric.value * 100).toFixed(1)}%` : "unavailable";
const intervalText = (metric?: FormalMetric): string => metric?.status === "available" && typeof metric.lower === "number" && typeof metric.upper === "number" ? `${(metric.lower * 100).toFixed(1)}–${(metric.upper * 100).toFixed(1)}%` : "unavailable";
const metricWithDenominator = (metric?: FormalMetric): string => metric?.status === "available" && typeof metric.value === "number" ? `${(metric.value * 100).toFixed(1)}% (${metric.numerator ?? 0}/${metric.denominator ?? 0})` : "unavailable";

function getFormalEvaluationStatus(value: FormalEvaluation): string {
  const strata = value.strata.length;
  const complete = value.complete_result?.case_count.toLocaleString() ?? "-";
  const conditional = value.conditional_failure_set?.case_count.toLocaleString() ?? "-";
  return getLanguage() === "en"
    ? `Completed ${strata} strata; ${complete} complete cases, ${conditional} conditional failures.`
    : `已完成 ${strata} 個分層；完整案例 ${complete}，條件式失敗 ${conditional}。`;
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  if (!response.ok) throw new Error(await response.text() || `HTTP ${response.status}`);
  return response.json() as Promise<T>;
}

export default function FaultAttributionPanel({ runId, topologyIds, modelIds }: Props) {
  const [capability, setCapability] = useState<Capability | null>(null);
  const [selection, setSelection] = useState<Selection>({ topologyIds, modelIds, regimes, faultTypes: faultTypes.map((item) => item.id) });
  const [preflight, setPreflight] = useState<Record<string, unknown> | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [formalEvaluation, setFormalEvaluation] = useState<FormalEvaluation | null>(null);
  const [evaluationRefresh, setEvaluationRefresh] = useState(0);
  const identity = `${runId}/${job?.job_id ?? ""}`;
  const identityRef = useRef(identity);
  identityRef.current = identity;
  const [audit, setAudit] = useState<EvidenceAudit | null>(null);
  const [cases, setCases] = useState<CaseRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setSummary(null); setFormalEvaluation(null); setCases([]); setAudit(null); setJob(null); setPreflight(null); setError(null); setBusy(false);
    const encodedRunId = encodeURIComponent(runId);
    void Promise.all([
      api<Capability>(`/decoupled-2-stage-experiment/runs/${encodedRunId}/fault-attribution/capability`),
      api<Job[]>(`/decoupled-2-stage-experiment/runs/${encodedRunId}/fault-attribution/jobs`)
    ])
      .then(([value, jobs]) => {
        if (!active) return;
        setCapability(value);
        setSelection({ topologyIds: value.topology_ids ?? topologyIds, modelIds: value.model_ids ?? modelIds, regimes: value.regimes ?? regimes, faultTypes: value.fault_types ?? faultTypes.map((item) => item.id) });
        const latest = jobs.slice().sort((left, right) => String(right.updated_at ?? "").localeCompare(String(left.updated_at ?? "")))[0];
        if (latest) setJob(latest);
      })
      .catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : "無法讀取故障歸因能力"); });
    return () => { active = false; };
  }, [runId, topologyIds, modelIds]);

  useEffect(() => {
    if (!job || job.status !== "SUCCEEDED") return;
    let active = true;
    const encodedRunId = encodeURIComponent(runId);
    const encodedJobId = encodeURIComponent(job.job_id);
    void Promise.all([
      api<Summary>(`/decoupled-2-stage-experiment/runs/${encodedRunId}/fault-attribution/jobs/${encodedJobId}/summary`),
      api<{ cases: CaseRow[] }>(`/decoupled-2-stage-experiment/runs/${encodedRunId}/fault-attribution/jobs/${encodedJobId}/cases?offset=0&limit=12`)
    ])
      .then(([nextSummary, payload]) => {
        if (active) { setSummary(nextSummary); setCases(payload.cases); }
      })
      .catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : "無法讀取故障歸因結果"); });
    return () => { active = false; };
  }, [job, runId]);

  useEffect(() => {
    if (!job || !ACTIVE_JOB_STATUSES.includes(job.status)) return;
    let active = true;
    const timer = window.setInterval(() => {
      void api<Job>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}`)
        .then((value) => {
          if (active) setJob(value);
        })
        .catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : "無法讀取故障歸因工作狀態"); });
    }, 1200);
    return () => { active = false; window.clearInterval(timer); };
  }, [job, runId]);

  useEffect(() => {
    setFormalEvaluation(null);
    if (!job || job.status !== "SUCCEEDED") return;
    const controller = new AbortController();
    let active = true;
    let timer: number | undefined;
    const path = `/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}`;
    async function poll(): Promise<void> {
      try {
        const value = await api<FormalEvaluation>(`${path}/formal-evaluation`, { signal: controller.signal });
        if (!active) return;
        setFormalEvaluation(value);
        if (["QUEUED", "RUNNING", "FINALIZING"].includes(value.update_state?.status ?? "")) {
          timer = window.setTimeout(() => void poll(), 1500);
        } else if (value.update_state?.status === "SUCCEEDED") {
          const next = await api<Summary>(`${path}/summary`, { signal: controller.signal });
          if (active) setSummary(next);
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "無法讀取正式評估");
      }
    }
    void poll();
    return () => { active = false; controller.abort(); window.clearTimeout(timer); };
  }, [runId, job?.job_id, job?.status, evaluationRefresh]);

  const selectedCount = useMemo(() => selection.topologyIds.length * selection.modelIds.length * selection.regimes.length, [selection]);
  async function runPreflight(): Promise<void> {
    setBusy(true); setError(null);
    try {
      const value = await api<Record<string, unknown>>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/preflight`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ topology_ids: selection.topologyIds, model_ids: selection.modelIds, regimes: selection.regimes, fault_types: selection.faultTypes }) });
      setPreflight(value);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "預檢失敗"); } finally { setBusy(false); }
  }
  async function start(): Promise<void> {
    setBusy(true); setError(null);
    try {
      const value = await api<Job>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ topology_ids: selection.topologyIds, model_ids: selection.modelIds, regimes: selection.regimes, fault_types: selection.faultTypes }) });
      setJob(value); setSummary(null); setFormalEvaluation(null); setCases([]); setAudit(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "建立故障歸因工作失敗"); } finally { setBusy(false); }
  }
  async function cancel(): Promise<void> {
    if (!job) return;
    await api(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}/cancel`, { method: "POST" });
    setJob({ ...job, status: "CANCEL_REQUESTED" });
  }
  async function resume(): Promise<void> {
    if (!job) return;
    const value = await api<Job>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}/resume`, { method: "POST" });
    setJob(value);
  }
  async function runEvidenceAudit(): Promise<void> {
    if (!job || job.status !== "SUCCEEDED") return;
    setBusy(true); setError(null);
    try {
      const value = await api<EvidenceAudit>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}/evidence-audit`);
      setAudit(value);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not complete the evidence audit"); } finally { setBusy(false); }
  }
  async function runFormalEvaluation(): Promise<void> {
    if (!job || job.status !== "SUCCEEDED") return;
    const requestIdentity = identity;
    setBusy(true); setError(null);
    try {
      await api(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job.job_id)}/formal-evaluation`, { method: "POST" });
      if (identityRef.current === requestIdentity) setEvaluationRefresh(value => value + 1);
    } catch (reason) {
      if (identityRef.current === requestIdentity) setError(reason instanceof Error ? reason.message : "無法更新正式評估");
    } finally { if (identityRef.current === requestIdentity) setBusy(false); }
  }
  function toggle(key: "topologyIds" | "modelIds" | "regimes" | "faultTypes", value: string): void {
    setSelection((current) => ({ ...current, [key]: current[key].includes(value) ? current[key].filter((item) => item !== value) : [...current[key], value] }));
  }
  const progress = job?.total_case_count ? Math.min(100, ((job.completed_case_count ?? 0) / job.total_case_count) * 100) : 0;

  return (
    <Box className="section">
      <Stack spacing={1.5}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ md: "center" }} spacing={1}>
          <Box><Typography variant="h6">{tr("故障歸因實驗（Fault Attribution Experiment）")}</Typography><Typography variant="body2" color="text.secondary">Use a completed run for label-blind fault-source diagnosis with fixed human rules.</Typography></Box>
          <ScienceIcon color="primary" />
        </Stack>
        {!capability?.available && <Alert severity="warning">{tr("目前 Run 不具備故障歸因所需的 M3／M4／M5／M7 資料。")}{capability?.message ?? ""}</Alert>}
        {capability?.available && <>
          <Stack direction={{ xs: "column", md: "row" }} spacing={1} flexWrap="wrap">
            <FormControl size="small" sx={{ minWidth: 190 }}><InputLabel>{tr("拓樸")}</InputLabel><Select multiple label={tr("拓樸")} value={selection.topologyIds} renderValue={(values) => values.length === (capability.topology_ids?.length ?? 0) ? tr("全部") : values.map(tr).join(", ")}>{(capability.topology_ids ?? []).map((value) => <MenuItem key={value} value={value} onClick={() => toggle("topologyIds", value)}><Checkbox checked={selection.topologyIds.includes(value)} /><ListItemText primary={tr(value)} /></MenuItem>)}</Select></FormControl>
            <FormControl size="small" sx={{ minWidth: 190 }}><InputLabel>{tr("感知模型")}</InputLabel><Select multiple label={tr("感知模型")} value={selection.modelIds} renderValue={(values) => values.length === (capability.model_ids?.length ?? 0) ? tr("全部") : values.map(tr).join(", ")}>{(capability.model_ids ?? []).map((value) => <MenuItem key={value} value={value} onClick={() => toggle("modelIds", value)}><Checkbox checked={selection.modelIds.includes(value)} /><ListItemText primary={tr(value)} /></MenuItem>)}</Select></FormControl>
            <FormControl size="small" sx={{ minWidth: 150 }}><InputLabel>{tr("密度")}</InputLabel><Select multiple label={tr("密度")} value={selection.regimes} renderValue={(values) => values.join(", ")}>{regimes.map((value) => <MenuItem key={value} value={value} onClick={() => toggle("regimes", value)}><Checkbox checked={selection.regimes.includes(value)} /><ListItemText primary={value} /></MenuItem>)}</Select></FormControl>
            <FormControl size="small" sx={{ minWidth: 230 }}><InputLabel>{tr("決策故障")}</InputLabel><Select multiple label={tr("決策故障")} value={selection.faultTypes} renderValue={(values) => values.map((value) => tr(faultTypes.find((item) => item.id === value)?.label ?? value)).join(", ")}>{faultTypes.map((item) => <MenuItem key={item.id} value={item.id} onClick={() => toggle("faultTypes", item.id)}><Checkbox checked={selection.faultTypes.includes(item.id)} /><ListItemText primary={tr(item.label)} /></MenuItem>)}</Select></FormControl>
          </Stack>
          <Typography variant="caption" color="text.secondary">{tr("規則：人工規則（human_manual_v1） · 決策：rule-based · 選定條件數：")}{selectedCount}</Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap"><Button variant="outlined" onClick={() => void runPreflight()} disabled={busy || !selection.topologyIds.length || !selection.modelIds.length || !selection.regimes.length || !selection.faultTypes.length}>{tr("執行預檢")}</Button><Button variant="contained" onClick={() => void start()} disabled={busy || !preflight || Boolean(job && ACTIVE_JOB_STATUSES.includes(job.status))}>{tr("開始實驗")}</Button>{job && ACTIVE_JOB_STATUSES.includes(job.status) && <Button color="warning" onClick={() => void cancel()}>{tr("取消")}</Button>}{job && ["CANCELLED", "FAILED", "INTERRUPTED_RESUMABLE"].includes(job.status) && <Button onClick={() => void resume()}>{tr("續跑")}</Button>}</Stack>
          {preflight && <Alert severity="success">{tr("預檢通過：候選") + " "}{String(preflight.candidate_case_count)} {tr("筆，預估衍生案例") + " "}{String(preflight.estimated_case_count)} {tr("筆。")}</Alert>}
          {job && <Box><Typography variant="body2">{tr("工作狀態：")}{jobStatusLabel(job.status)} · {job.completed_case_count ?? 0}/{job.total_case_count ?? "?"}{job.execution_mode ? ` · ${job.execution_mode} · ${job.parallel_workers ?? "?"} workers` : ""}{job.message ? ` · ${tr(job.message)}` : ""}</Typography><LinearProgress variant="determinate" value={progress} /></Box>}
          {summary && <>
            <Alert severity="info">{tr("完整結果：候選") + " "}{summary.candidate_case_count}{tr("、案例") + " "}{summary.case_count}{tr("、不適用") + " "}{summary.not_applicable_count}{tr("、注入後仍通過") + " "}{summary.not_failure_count}。See the evidence audit for separate counts of effective injections and perception changes.</Alert>
            <Table size="small"><TableHead><TableRow><TableCell>{tr("已知來源")}</TableCell><TableCell>NO_FAILURE</TableCell><TableCell>P</TableCell><TableCell>D</TableCell><TableCell>PD</TableCell><TableCell>UNRESOLVED</TableCell></TableRow></TableHead><TableBody>{Object.entries(summary.confusion_matrix).map(([label, values]) => <TableRow key={label}><TableCell>{label}</TableCell>{["NO_FAILURE", "P", "D", "PD", "UNRESOLVED"].map((diagnosis) => <TableCell key={diagnosis}>{values[diagnosis] ?? 0}</TableCell>)}</TableRow>)}</TableBody></Table>
            <Typography variant="body2">{tr("診斷正確率 bootstrap：")}{summary.bootstrap?.status === "available" ? `${((summary.bootstrap.point ?? 0) * 100).toFixed(1)}%（95% CI ${(summary.bootstrap.lower! * 100).toFixed(1)}–${(summary.bootstrap.upper! * 100).toFixed(1)}%）` : getLanguage() === "en" ? `unavailable: ${tr(summary.bootstrap?.reason ?? "資料不足")}` : `unavailable：${summary.bootstrap?.reason ?? "資料不足"}`}</Typography>
            <Typography variant="subtitle2">{tr("個案診斷證據（前 12 筆）")}</Typography>
            <Table size="small"><TableHead><TableRow><TableCell>Scenario</TableCell><TableCell>{tr("來源標籤")}</TableCell><TableCell>{tr("故障")}</TableCell><TableCell>{tr("診斷")}</TableCell><TableCell>{tr("預期")}</TableCell><TableCell>{tr("原始")}</TableCell><TableCell>{tr("替換檢查")}</TableCell></TableRow></TableHead><TableBody>{cases.map((item) => <TableRow key={item.case_id}><TableCell>{item.scenario_id}</TableCell><TableCell>{tr(item.source_label)}</TableCell><TableCell>{tr(item.fault_type)}</TableCell><TableCell>{tr(item.diagnosis)}</TableCell><TableCell>{tr(item.expected_diagnosis)}</TableCell><TableCell>{item.original_valid ? tr("通過") : tr("失敗")}</TableCell><TableCell>{Object.entries(item.checks).map(([name, check]) => `${tr(name)}: ${check.valid ? tr("通過") : tr("失敗")}`).join(" · ")}</TableCell></TableRow>)}</TableBody></Table>
            <Stack direction="row" spacing={1}><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/download?format=csv`}>{tr("下載 CSV")}</Button><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/download?format=md`}>{tr("下載報告")}</Button><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/download?format=zip`}>{tr("下載 ZIP")}</Button></Stack>
            {summary.limitations?.map((limitation) => <Typography key={limitation} variant="caption" color="text.secondary">{tr("限制：")}{tr(limitation)}</Typography>)}
            <Box sx={{ border: "1px solid", borderColor: "divider", borderRadius: 1, p: 1.5, mt: 1 }}>
              <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ md: "center" }} spacing={1}>
                <Box><Typography variant="subtitle1">{tr("正式分層評估")}</Typography><Typography variant="caption" color="text.secondary">{tr("依拓樸、模型、密度與故障類型分層，包含完整案例、條件式失敗集合及場景群組 bootstrap。")}</Typography></Box>
                <Button size="small" variant="outlined" onClick={() => void runFormalEvaluation()} disabled={busy || ["QUEUED", "RUNNING", "FINALIZING"].includes(formalEvaluation?.update_state?.status ?? "")}>{tr("更新正式評估")}</Button>
              </Stack>
              {formalEvaluation?.needs_update && <Alert severity="warning">{tr("尚缺新版分類指標，可更新正式評估。舊版結果保留至新版完成。")}</Alert>}
            {formalEvaluation?.update_state && formalEvaluation.update_state.status !== "IDLE" && <Alert severity={["FAILED", "INTERRUPTED"].includes(formalEvaluation.update_state.status) ? "warning" : "info"}>{tr("評估更新：")}{tr(({ QUEUED: "排隊中", RUNNING: "計算中", FINALIZING: "整理產物中", SUCCEEDED: "完成", FAILED: "失敗", INTERRUPTED: "已中斷，可重試" } as Record<string, string>)[formalEvaluation.update_state.status] ?? formalEvaluation.update_state.status)} {tr(formalEvaluation.update_state.message ?? "")}</Alert>}
            {formalEvaluation?.overall?.failure_classification && <FailureClassification value={formalEvaluation.overall.failure_classification} />}
            {formalEvaluation?.overall?.paired_intervention_patterns && <PairedInterventionPatterns value={formalEvaluation.overall.paired_intervention_patterns} />}
            {formalEvaluation && <Stack spacing={1} sx={{ mt: 1 }}>
                <Alert severity={formalEvaluation.status === "available" ? "success" : "warning"}>{formalEvaluation.status === "available" ? getFormalEvaluationStatus(formalEvaluation) : tr("正式評估目前 unavailable。")}</Alert>
                {formalEvaluation.overall && <Typography variant="body2">{tr("完整集合診斷一致率：")}{metricWithDenominator(formalEvaluation.overall.rates.diagnosis_accuracy)}{tr("；原始失敗案例歸因率：")}{metricWithDenominator(formalEvaluation.overall.rates.failure_diagnosis_accuracy)}{tr("；無法判定率：")}{metricWithDenominator(formalEvaluation.overall.rates.unresolved_rate)}。</Typography>}
                <Table size="small"><TableHead><TableRow><TableCell>{tr("已知來源")}</TableCell><TableCell>{tr("案例")}</TableCell><TableCell>{tr("原始失敗")}</TableCell><TableCell>{tr("失敗歸因率")}</TableCell><TableCell>{tr("全部案例一致率")}</TableCell></TableRow></TableHead><TableBody>{Object.entries(formalEvaluation.overall?.source_metrics ?? {}).map(([label, item]) => <TableRow key={label}><TableCell>{label}</TableCell><TableCell>{item.case_count.toLocaleString()}</TableCell><TableCell>{item.original_failure_count.toLocaleString()}</TableCell><TableCell>{metricWithDenominator(item.rates.failure_diagnosis_accuracy)}</TableCell><TableCell>{metricWithDenominator(item.rates.diagnosis_accuracy)}</TableCell></TableRow>)}</TableBody></Table>
                <Table size="small"><TableHead><TableRow><TableCell>{tr("拓樸")}</TableCell><TableCell>{tr("模型")}</TableCell><TableCell>{tr("密度")}</TableCell><TableCell>{tr("故障")}</TableCell><TableCell>{tr("案例")}</TableCell><TableCell>{tr("辨識率")}</TableCell><TableCell>{tr("失敗歸因率")}</TableCell><TableCell>{tr("無法判定")}</TableCell><TableCell>95% CI</TableCell></TableRow></TableHead><TableBody>{formalEvaluation.strata.map((item) => <TableRow key={`${item.topology_id}-${item.model_id}-${item.ground_truth_regime}-${item.fault_type}`}><TableCell>{tr(item.topology_id)}</TableCell><TableCell>{tr(item.model_id)}</TableCell><TableCell>{tr(item.ground_truth_regime)}</TableCell><TableCell>{tr(item.fault_type)}</TableCell><TableCell>{item.case_count.toLocaleString()}</TableCell><TableCell>{metricWithDenominator(item.rates.diagnosis_accuracy)}</TableCell><TableCell>{metricWithDenominator(item.rates.failure_diagnosis_accuracy)}</TableCell><TableCell>{metricWithDenominator(item.rates.unresolved_rate)}</TableCell><TableCell>{intervalText(item.bootstrap.diagnosis_accuracy)}</TableCell></TableRow>)}</TableBody></Table>
                {formalEvaluation.strata.filter(item => item.failure_classification).map(item => <Box component="details" key={`classification-${item.topology_id}-${item.model_id}-${item.ground_truth_regime}-${item.fault_type}`}><Box component="summary" sx={{ cursor: "pointer" }}>{item.topology_id}／{item.model_id}／{item.ground_truth_regime}／{item.fault_type}{tr("：分類指標")}</Box><FailureClassification value={item.failure_classification!} /></Box>)}
                {formalEvaluation.strata.filter(item => item.paired_intervention_patterns).map(item => <Box component="details" key={`paired-${item.topology_id}-${item.model_id}-${item.ground_truth_regime}-${item.fault_type}`}><Box component="summary" sx={{ cursor: "pointer" }}>{item.topology_id}／{item.model_id}／{item.ground_truth_regime}／{item.fault_type}{tr("：四組配對模式")}</Box><PairedInterventionPatterns value={item.paired_intervention_patterns!} /></Box>)}
                <Typography variant="caption" color="text.secondary">bootstrap：seed {formalEvaluation.bootstrap_parameters?.seed ?? 114}、{formalEvaluation.bootstrap_parameters?.iterations ?? 2000} {tr("次、以 scenario_id 群組重抽；分母為零或場景群組不足時顯示 unavailable。")}</Typography>
                <Stack direction="row" spacing={1}><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/formal-evaluation/download?format=csv`}>{tr("下載正式 CSV")}</Button><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/formal-evaluation/download?format=md`}>{tr("下載正式報告")}</Button><Button size="small" href={`${API_BASE}/decoupled-2-stage-experiment/runs/${encodeURIComponent(runId)}/fault-attribution/jobs/${encodeURIComponent(job?.job_id ?? "")}/formal-evaluation/download?format=json`}>{tr("下載正式 JSON")}</Button></Stack>
              </Stack>}
            </Box>
            <Box sx={{ border: "1px solid", borderColor: "divider", borderRadius: 1, p: 1.5, mt: 1 }}>
              <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ md: "center" }} spacing={1}>
                <Box><Typography variant="subtitle1">Evidence audit</Typography><Typography variant="caption" color="text.secondary">Inspect available diagnostic evidence and remaining validation requirements.</Typography></Box>
                <Button size="small" variant="outlined" onClick={() => void runEvidenceAudit()} disabled={busy}>{tr("執行證據稽核")}</Button>
              </Stack>
              {audit && <Stack spacing={1} sx={{ mt: 1 }}>
                <Alert severity="warning">{tr(audit.readiness)}</Alert>
                <Typography variant="body2">{tr("稽核案例：")}{audit.case_count.toLocaleString()}{tr("；候選來源案例：")}{audit.candidate_case_count.toLocaleString()}{tr("；正式分層評估：")}{audit.formal_evaluation_available ? `已產生（${audit.formal_evaluation_strata_count} 層）` : "尚未產生"}{tr("；指定故障 pair：")}{audit.effective_source_pair_counts.requested_fault_pairs.toLocaleString()}{tr("；感知有變化：")}{audit.effective_source_pair_counts.perception_changed_pairs.toLocaleString()}{tr("；決策注入成立：")}{audit.effective_source_pair_counts.decision_injection_pairs.toLocaleString()}。</Typography>
                <Table size="small"><TableHead><TableRow><TableCell>{tr("證據項目")}</TableCell><TableCell>{tr("狀態")}</TableCell><TableCell>{tr("說明")}</TableCell></TableRow></TableHead><TableBody>{audit.evidence.map((item) => <TableRow key={item.id}><TableCell>{tr(item.label)}</TableCell><TableCell>{tr(item.status)}</TableCell><TableCell>{tr(item.detail)}</TableCell></TableRow>)}</TableBody></Table>
                <Typography variant="body2">{tr("盲診斷輸入含來源標籤：")}{audit.blind_diagnosis_contract.source_label_in_diagnosis_inputs ? tr("是") : tr("否")}{tr("；含注入紀錄：")}{audit.blind_diagnosis_contract.injection_record_in_diagnosis_inputs ? tr("是") : tr("否")}{tr("；契約測試：")}{audit.blind_diagnosis_contract.invariance_test_recorded ? tr("已記錄") : tr("尚未記錄")}{tr("；新版 DTO 案例：")}{audit.diagnosis_contract_rows.toLocaleString()}{tr("，舊版／不合格：")}{audit.diagnosis_contract_invalid_rows.toLocaleString()}。</Typography>
                <Typography variant="body2">{tr("各組案例數：")}{Object.entries(audit.label_counts).map(([label, count]) => `${label} ${count.toLocaleString()}`).join(" · ")}{tr("；原始失敗：")}{Object.entries(audit.original_failure_counts).map(([label, count]) => `${label} ${count.toLocaleString()}`).join(" · ")}。</Typography>
                {audit.missing_requirements.map((item) => <Typography key={item} variant="caption" color="text.secondary">{tr("尚缺：")}{item}</Typography>)}
              </Stack>}
            </Box>
          </>}
        </>}
        {error && <Alert severity="error">{tr(error)}</Alert>}
      </Stack>
    </Box>
  );
}
