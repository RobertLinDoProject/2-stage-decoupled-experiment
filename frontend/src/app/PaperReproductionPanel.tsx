import { useCallback, useEffect, useState } from "react";
import ArrowForwardIcon from "@mui/icons-material/ArrowForward";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import {
  Alert,
  Box,
  Button,
  Chip,
  LinearProgress,
  Paper,
  Stack,
  Typography
} from "@mui/material";
import { tr } from "../i18n";

type ExperimentProgress = {
  status?: string;
  stage_id?: string;
  message?: string;
};

type PaperRunProgress = {
  directory_id: string;
  run_id?: string;
  status: string;
  current_stage?: string | null;
  completed_stages: string[];
  stage_count: number;
  progress_percent: number;
  error?: string | null;
  experiment_progress?: ExperimentProgress | null;
};

type StartResponse = {
  directory_id: string;
  run_id: string;
  status: string;
  message?: string;
};

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:18000/api/v1").replace(/\/$/, "");
const ACTIVE_PAPER_RUN_KEY = "two-stage-active-paper-reproduction";
const ACTIVE_STATUSES = new Set(["queued", "running"]);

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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  if (!response.ok) {
    let message = await response.text();
    try {
      const payload = JSON.parse(message) as { detail?: unknown };
      if (typeof payload.detail === "string") message = payload.detail;
    } catch {
      // Keep the server response text for non-JSON errors.
    }
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response.json() as Promise<T>;
}

function statusSeverity(status: string): "info" | "success" | "warning" | "error" {
  if (status === "completed") return "success";
  if (status === "failed") return "error";
  return "info";
}

export default function PaperReproductionPanel() {
  const [progress, setProgress] = useState<PaperRunProgress | null>(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  const pollRun = useCallback(async (directoryId: string, isActive: () => boolean) => {
    while (isActive()) {
      try {
        const current = await request<PaperRunProgress>(`/paper-results/runs/${encodeURIComponent(directoryId)}`);
        if (!isActive()) return;
        setProgress(current);
        if (!ACTIVE_STATUSES.has(current.status)) {
          window.localStorage.removeItem(ACTIVE_PAPER_RUN_KEY);
          return;
        }
      } catch (error) {
        if (!isActive()) return;
        setStartError(error instanceof Error ? error.message : "無法讀取完整論文實驗進度，將持續重試。");
      }
      await new Promise((resolve) => window.setTimeout(resolve, 2500));
    }
  }, []);

  useEffect(() => {
    if (!progress?.directory_id || !ACTIVE_STATUSES.has(progress.status)) return;
    let active = true;
    void pollRun(progress.directory_id, () => active);
    return () => { active = false; };
  }, [pollRun, progress?.directory_id, progress?.status]);

  useEffect(() => {
    let mounted = true;
    const savedDirectoryId = window.localStorage.getItem(ACTIVE_PAPER_RUN_KEY);
    if (savedDirectoryId) {
      setProgress({
        directory_id: savedDirectoryId,
        status: "queued",
        completed_stages: [],
        stage_count: 13,
        progress_percent: 0,
        current_stage: "queued"
      });
    } else {
      void request<PaperRunProgress[]>("/paper-results/runs")
        .then((runs) => {
          const activeRun = runs.find((item) => ACTIVE_STATUSES.has(item.status));
          if (!mounted || !activeRun) return;
          window.localStorage.setItem(ACTIVE_PAPER_RUN_KEY, activeRun.directory_id);
          setProgress(activeRun);
        })
        .catch(() => undefined);
    }
    return () => { mounted = false; };
  }, []);

  async function startPaperRun() {
    setStarting(true);
    setStartError(null);
    try {
      const created = await request<StartResponse>("/paper-results/runs", { method: "POST" });
      window.localStorage.setItem(ACTIVE_PAPER_RUN_KEY, created.directory_id);
      setProgress({
        directory_id: created.directory_id,
        run_id: created.run_id,
        status: created.status,
        completed_stages: [],
        stage_count: 13,
        progress_percent: 0,
        current_stage: "queued"
      });
    } catch (error) {
      setStartError(error instanceof Error ? error.message : "無法啟動完整論文實驗。");
    } finally {
      setStarting(false);
    }
  }

  const active = Boolean(progress && ACTIVE_STATUSES.has(progress.status));
  const currentStage = progress?.current_stage
    ? tr(PAPER_STAGE_LABELS[progress.current_stage] ?? progress.current_stage)
    : "—";
  const experimentStage = progress?.experiment_progress?.stage_id;

  return (
    <Paper variant="outlined" sx={{ p: 2, borderColor: "#c8d6e5", backgroundColor: "#f8fbff" }}>
      <Stack spacing={1.25}>
        <Box>
          <Typography variant="h6">{tr("完整論文實驗與 Paper Results")}</Typography>
          <Typography variant="body2" color="text.secondary">
            {tr("使用正式登錄的完整設定（每條件 300 次試驗），依序執行 M0–M9、基線比較、故障分析、統計分析與表格匯出。執行時間較長，進度會在此更新；需要可連線的 Ollama 與 Mistral 模型。")}
          </Typography>
        </Box>
        <Stack direction={{ xs: "column", sm: "row" }} spacing={1} alignItems={{ sm: "center" }}>
          <Button
            variant="contained"
            startIcon={<PlayArrowIcon />}
            onClick={() => void startPaperRun()}
            disabled={starting || active}
          >
            {starting ? tr("正在啟動…") : active ? tr("完整論文實驗執行中") : tr("執行完整論文實驗")}
          </Button>
          {progress?.status === "completed" && (
            <Button
              component="a"
              href={`/paper-results?run=${encodeURIComponent(progress.directory_id)}`}
              variant="outlined"
              endIcon={<ArrowForwardIcon />}
            >
              {tr("開啟本次 Paper Results")}
            </Button>
          )}
          {progress && <Chip size="small" label={`${progress.directory_id} · ${progress.status}`} />}
        </Stack>
        {startError && <Alert severity={active ? "warning" : "error"}>{startError}</Alert>}
        {progress && (
          <Box>
            <Stack direction={{ xs: "column", sm: "row" }} spacing={1} justifyContent="space-between">
              <Typography variant="body2">
                <strong>{tr("目前階段：")}</strong>{currentStage}
                {experimentStage ? ` · ${experimentStage}` : ""}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {progress.completed_stages.length}/{progress.stage_count} {tr("階段完成")}
                {progress.progress_percent != null ? ` · ${progress.progress_percent}%` : ""}
              </Typography>
            </Stack>
            <LinearProgress
              variant="determinate"
              value={progress.progress_percent ?? 0}
              sx={{ mt: 0.75, mb: 0.5, height: 8, borderRadius: 4 }}
            />
            {active && <LinearProgress variant="indeterminate" sx={{ mb: 0.75 }} />}
            {progress.experiment_progress?.message && (
              <Typography variant="caption" color="text.secondary">
                {tr("主實驗進度：")}{tr(progress.experiment_progress.message)}
              </Typography>
            )}
            {progress.error && <Alert severity="error" sx={{ mt: 1 }}>{progress.error}</Alert>}
            {progress.completed_stages.length > 0 && (
              <Typography variant="caption" display="block" color="text.secondary" sx={{ mt: 0.5 }}>
                {tr("已完成階段：")}{progress.completed_stages.map((stage) => tr(PAPER_STAGE_LABELS[stage] ?? stage)).join("、")}
              </Typography>
            )}
            {progress.status === "failed" && (
              <Alert severity={statusSeverity(progress.status)} sx={{ mt: 1 }}>
                {tr("流程失敗；已完成的階段與錯誤原因已保留在 Paper Results 執行紀錄。")}
              </Alert>
            )}
          </Box>
        )}
      </Stack>
    </Paper>
  );
}
