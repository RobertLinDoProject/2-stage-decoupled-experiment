import { getLanguage, tr } from "../i18n";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import ScienceIcon from "@mui/icons-material/Science";
import {
  Alert,
  Box,
  Button,
  Container,
  FormControl,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Typography
} from "@mui/material";
import { useEffect, useMemo, useState } from "react";
import FaultAttributionPanel from "./FaultAttributionPanel";

type Topology = { id: string; name: string };
type Model = { model_id: string; model_name: string; paradigm: string };
type RunSummary = {
  run_id: string;
  status: string;
  topologies: Topology[];
  models: Model[];
};
type RunHistoryItem = {
  run_id: string;
  status: string;
  created_at?: string;
  config?: { root_seed?: number; trial_count_per_condition?: number; scenarios_per_regime?: number };
};

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:18000/api/v1").replace(/\/$/, "");
const COMPLETED_STATUSES = new Set(["SUCCEEDED", "PARTIAL_QUOTA_EXHAUSTED"]);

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

function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    SUCCEEDED: "已完成",
    PARTIAL_QUOTA_EXHAUSTED: "部分完成",
    FAILED: "失敗",
    CANCELLED: "已取消",
    INTERRUPTED_RESUMABLE: "中斷，可恢復"
  };
  if (getLanguage() === "en") {
    return ({ SUCCEEDED: "Completed", PARTIAL_QUOTA_EXHAUSTED: "Partially complete", FAILED: "Failed", CANCELLED: "Cancelled", INTERRUPTED_RESUMABLE: "Interrupted; resumable" } as Record<string, string>)[status] ?? status;
  }
  return labels[status] ?? status;
}

export default function FaultAttributionPage() {
  const initialRunId = useMemo(() => new URLSearchParams(window.location.search).get("run_id") ?? "", []);
  const [history, setHistory] = useState<RunHistoryItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState(initialRunId);
  const [run, setRun] = useState<RunSummary | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [loadingRun, setLoadingRun] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoadingHistory(true);
    void api<RunHistoryItem[]>("/decoupled-2-stage-experiment/runs?limit=50")
      .then((items) => {
        if (!active) return;
        const completed = items.filter((item) => COMPLETED_STATUSES.has(item.status));
        setHistory(completed);
        if (!selectedRunId && completed.length > 0) setSelectedRunId(completed[0].run_id);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "無法讀取 Run history");
      })
      .finally(() => {
        if (active) setLoadingHistory(false);
      });
    return () => { active = false; };
  }, [selectedRunId]);

  useEffect(() => {
    if (!selectedRunId) {
      setRun(null);
      return;
    }
    let active = true;
    setLoadingRun(true);
    setError(null);
    void api<RunSummary>(`/decoupled-2-stage-experiment/runs/${encodeURIComponent(selectedRunId)}`)
      .then((value) => {
        if (!active) return;
        setRun(value);
        const url = new URL(window.location.href);
        url.searchParams.set("run_id", value.run_id);
        window.history.replaceState(null, "", `${url.pathname}${url.search}`);
      })
      .catch((reason: unknown) => {
        if (active) {
          setRun(null);
          setError(reason instanceof Error ? reason.message : "無法載入指定 Run");
        }
      })
      .finally(() => {
        if (active) setLoadingRun(false);
      });
    return () => { active = false; };
  }, [selectedRunId]);

  return (
    <Box className="app-shell">
      <Container maxWidth="xl" className="main-content">
        <Stack spacing={2.5}>
          <Box className="title-band">
            <Stack direction={{ xs: "column", md: "row" }} spacing={1.5} alignItems={{ md: "center" }} justifyContent="space-between">
              <Stack direction="row" spacing={1} alignItems="center">
                <ScienceIcon color="primary" />
                <Box>
                  <Typography variant="h4" component="h1">{tr("故障歸因實驗")}</Typography>
                  <Typography color="text.secondary">Controlled fault-source diagnosis, formal evaluation, and stagewise evidence.</Typography>
                </Box>
              </Stack>
              <Button component="a" href="/" startIcon={<ArrowBackIcon />} variant="outlined">{tr("返回 Decoupled 2-Stage Experiment")}</Button>
            </Stack>
          </Box>

          <Box className="run-panel">
            <Stack spacing={1.25}>
              <Typography variant="subtitle1" fontWeight={700}>{tr("選擇來源 Run")}</Typography>
              <Typography variant="body2" color="text.secondary">
                {tr("故障歸因會沿用該 Run 的歷史拓樸、場景、M4 真值、M5 觀測與 M7 驗證資料，不會改寫原 Run 的 M0–M9。") + " "}</Typography>
              <FormControl fullWidth size="small" disabled={loadingHistory || history.length === 0}>
                <InputLabel id="fault-attribution-run-label">{tr("來源 Run")}</InputLabel>
                <Select
                  labelId="fault-attribution-run-label"
                  label={tr("來源 Run")}
                  value={selectedRunId}
                  onChange={(event) => setSelectedRunId(event.target.value)}
                >
                  <MenuItem value=""><em>{tr("請選擇已完成的 Run")}</em></MenuItem>
                  {history.map((item) => (
                    <MenuItem key={item.run_id} value={item.run_id}>
                      {item.run_id} · {formatDate(item.created_at)} · {statusLabel(item.status)} · seed {item.config?.root_seed ?? "?"}
                    </MenuItem>
                  ))}
                </Select>
              </FormControl>
              {loadingHistory && <LinearProgress />}
              {loadingRun && <LinearProgress color="secondary" />}
              {!loadingHistory && history.length === 0 && <Alert severity="info">{tr("目前沒有可執行故障歸因的歷史 Run。")}</Alert>}
              {run && run.status !== "SUCCEEDED" && <Alert severity="warning">{tr("目前 Run 狀態為") + " "}{statusLabel(run.status)}{tr("。故障歸因正式執行只接受完整成功的 Run。")}</Alert>}
            </Stack>
          </Box>

          {error && <Alert severity="error">{tr(error)}</Alert>}
          {run?.status === "SUCCEEDED" && (
            <FaultAttributionPanel
              runId={run.run_id}
              topologyIds={run.topologies.map((item) => item.id)}
              modelIds={run.models.map((item) => item.model_id)}
            />
          )}
        </Stack>
      </Container>
    </Box>
  );
}
