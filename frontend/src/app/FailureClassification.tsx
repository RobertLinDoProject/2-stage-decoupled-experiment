import { getLanguage, tr } from "../i18n";
import { Alert, Box, Table, TableBody, TableCell, TableHead, TableRow, Typography } from "@mui/material";

type Interval = { status: string; lower: number | null; upper: number | null; valid_iterations: number; iterations: number; reason?: string; degenerate?: boolean };
type Metric = { status: string; value: number | null; numerator?: number; denominator?: number; reason?: string; confidence_interval: Interval };
export type Classification = {
  definition: string; case_count: number; macro_f1: Metric;
  classes: Record<string, { support: number; predicted_count: number; tp: number; fp: number; fn: number; precision: Metric; recall: Metric; f1: Metric }>;
};
const percent = (n: number): string => `${(n * 100).toFixed(2)}%`;
function MetricView({ metric }: { metric: Metric }) {
  const ci = metric.confidence_interval;
  return <Box>
    <Typography variant="body2">{metric.value == null ? `${getLanguage() === "en" ? "Unavailable: " : "unavailable："}${tr(metric.reason ?? "")}` : percent(metric.value)}{metric.denominator != null && ` (${metric.numerator}/${metric.denominator})`}</Typography>
    <Typography variant="caption" display="block">95% CI：{ci.status === "available" && ci.lower != null && ci.upper != null ? `${percent(ci.lower)}–${percent(ci.upper)}` : `${getLanguage() === "en" ? "Unavailable: " : "unavailable："}${tr(ci.reason ?? "")}`}{tr("；有效重抽") + " "}{ci.valid_iterations}/{ci.iterations}</Typography>
    {ci.degenerate && <Typography variant="caption" color="warning.main">{tr("退化區間，不代表沒有不確定性")}</Typography>}
  </Box>;
}
export default function FailureClassification({ value }: { value: Classification }) {
  return <Box sx={{ mt: 1, overflowX: "auto" }}>
    <Typography variant="subtitle1">{tr("失敗案例來源分類評估")}</Typography>
    <Typography variant="body2">{tr(value.definition)} {tr("計分案例：")}{value.case_count.toLocaleString()}。</Typography>
    <Typography variant="subtitle2">{tr("Macro-F1（固定平均 P／D／PD）")}</Typography><MetricView metric={value.macro_f1} />
    <Table size="small"><TableHead><TableRow>{["來源", "真實／預測筆數", "TP／FP／FN", "Precision", "Recall", "F1"].map(label => <TableCell key={label}>{tr(label)}</TableCell>)}</TableRow></TableHead>
      <TableBody>{Object.entries(value.classes).map(([label, item]) => <TableRow key={label}>
        <TableCell>{label}</TableCell><TableCell>{item.support}／{item.predicted_count}</TableCell><TableCell>{item.tp}／{item.fp}／{item.fn}</TableCell>
        <TableCell><MetricView metric={item.precision} /></TableCell><TableCell><MetricView metric={item.recall} /></TableCell><TableCell><MetricView metric={item.f1} /></TableCell>
      </TableRow>)}</TableBody></Table>
    <Alert severity="info" sx={{ mt: 1 }}>{tr("這是故障來源分類指標，與 Risk Precision／Recall 不同。100% recall 不代表零誤判；PD 判為 P 或 D 仍屬完整來源辨識錯誤。Macro-F1 任一類分母為零即 unavailable，不省略類別。單一來源的高辨識率受受控實驗結構影響。")}</Alert>
  </Box>;
}
