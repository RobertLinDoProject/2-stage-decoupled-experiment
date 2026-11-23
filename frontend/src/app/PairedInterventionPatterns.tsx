import { getLanguage, tr } from "../i18n";
import { Alert, Box, Chip, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Typography } from "@mui/material";

type Rate = { status: string; value?: number; numerator?: number; denominator?: number; confidence_interval?: { status: string; lower?: number; upper?: number; reason?: string; degenerate?: boolean } };
export type PairedPattern = { pattern: string; count: number; rate?: Rate };
type SourceEffectiveness = { effective_count: number; rate: Rate };
type ApplicabilityRow = {
  topology_id: string;
  ground_truth_regime: string;
  fault_type: string;
  candidate_group_count: number;
  complete_group_count: number;
  eligible_group_count: number;
  ineligible_group_count: number;
  eligible_rate: Rate;
  source_effectiveness?: Record<string, SourceEffectiveness>;
  exclusion_categories?: Record<string, number>;
};
export type PairedAnalysis = {
  definition: string;
  candidate_group_count: number;
  complete_group_count: number;
  eligible_group_count: number;
  ineligible_group_count: number;
  ineligible_reasons?: Record<string, number>;
  exclusion_categories?: Record<string, number>;
  source_effectiveness?: Record<string, SourceEffectiveness>;
  applicability_breakdown?: ApplicabilityRow[];
  pattern_counts: PairedPattern[];
};

const faultLabel = (value: string): string => tr(({
  non_adjacent_destination: "非相鄰目的地",
  destination_capacity_overflow: "目的地容量超限",
}[value] ?? value));

const labels = ["NONE", "P", "D", "PD"] as const;
const sourceLabels: Record<string, string> = { NONE: "無故障 NONE", P: "僅感知故障 P", D: "僅決策故障 D", PD: "雙重故障 PD" };
const reasonLabel = (value: string): string => {
  if (value === "incomplete_source_groups") return "四組結果不完整";
  if (value === "source_injection_not_effective") return "至少一個故障組的注入未完成";
  const matched = value.match(/^(p|d|pd)(?:_(only|and_[a-z_]+))?_not_effective$/);
  if (!matched) return value;
  const affected = value.replace(/_not_effective$/, "").replace(/_only$/, "").split("_and_");
  if (getLanguage() === "en") {
    return `${affected.map((label) => tr(sourceLabels[label.toUpperCase()] ?? label)).join(" + ")} injection incomplete`;
  }
  return `${affected.map((label) => sourceLabels[label.toUpperCase()] ?? label).join("、")}的注入未完成`;
};

const patternStates = (pattern: string): Record<string, string> => Object.fromEntries(pattern.split("|").map((part) => part.split("=")));

const patternMeaning = (pattern: string): string => {
  const states = patternStates(pattern);
  if (labels.some((label) => !["PASS", "FAIL"].includes(states[label]))) return "結果資訊不完整，無法解讀";
  if (states.NONE === "FAIL") return "無故障控制組也失敗，不能直接將失敗歸因於新增故障";
  const pFail = states.P === "FAIL";
  const dFail = states.D === "FAIL";
  const pdFail = states.PD === "FAIL";
  if (pFail && dFail && pdFail) return "P、D 各自都足以造成失敗";
  if (pFail && !dFail && pdFail) return "P 主導：P 單獨即可造成失敗";
  if (!pFail && dFail && pdFail) return "D 主導：D 單獨即可造成失敗";
  if (pFail && !dFail && !pdFail) return "加入 D 後通過：可能有遮蔽或抵消";
  if (!pFail && dFail && !pdFail) return "加入 P 後通過：可能有遮蔽或抵消";
  if (!pFail && !dFail && pdFail) return "共同觸發：兩者單獨通過但一起失敗";
  if (pFail && dFail && !pdFail) return "兩個單獨失敗，合併後通過";
  if (!pFail && !dFail && !pdFail) return "故障已成立，但未觀察到驗證失敗";
  return "觀察到的配對結果";
};

const percent = (value?: number): string => typeof value === "number" && Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : tr("無法計算");
const proportion = (numerator: number, denominator: number): string => percent(denominator > 0 ? numerator / denominator : undefined);
const rateText = (rate: Rate | undefined, fallbackDenominator: number): string => {
  if (!rate || rate.status !== "available" || typeof rate.value !== "number" || (rate.denominator ?? fallbackDenominator) <= 0) return tr("尚無可用統計");
  const ci = rate.confidence_interval;
  if (getLanguage() === "en") {
    const denominator = rate.denominator ?? fallbackDenominator;
    const interval = ci?.status === "available" && typeof ci.lower === "number" && typeof ci.upper === "number"
      ? `; 95% CI ${percent(ci.lower)}–${percent(ci.upper)}${ci.degenerate ? " (degenerate interval; uncertainty is not absent)" : ""}`
      : `; confidence interval unavailable${ci?.reason ? ` (${tr(ci.reason)})` : ""}`;
    return `${percent(rate.value)} (${rate.numerator ?? "-"}/${denominator})${interval}`;
  }
  const interval = ci?.status === "available" && typeof ci.lower === "number" && typeof ci.upper === "number"
    ? `；95% 信賴區間 ${percent(ci.lower)}–${percent(ci.upper)}${ci.degenerate ? "（區間退化，不代表沒有不確定性）" : ""}`
    : `；未提供信賴區間${ci?.reason ? `（${ci.reason}）` : ""}`;
  return `${percent(rate.value)}（${rate.numerator ?? "-"}/${rate.denominator ?? fallbackDenominator}）${interval}`;
};

export default function PairedInterventionPatterns({ value }: { value: PairedAnalysis }) {
  const sources = value.source_effectiveness ?? {};
  const incompleteCount = value.candidate_group_count - value.complete_group_count;
  const injectionIncompleteCount = value.complete_group_count - value.eligible_group_count;
  const exclusions = Object.entries(value.exclusion_categories ?? {}).filter(([key, count]) => key !== "incomplete_source_groups" && count > 0).sort((a, b) => b[1] - a[1]);
  const hasExclusionDetails = value.exclusion_categories !== undefined;
  const exclusionsMatch = hasExclusionDetails && exclusions.reduce((sum, [, count]) => sum + count, 0) === injectionIncompleteCount;
  const countsMatch = incompleteCount >= 0 && injectionIncompleteCount >= 0 && value.candidate_group_count === value.eligible_group_count + value.ineligible_group_count;
  const detailsStyle = { mt: 2, border: "1px solid", borderColor: "divider", borderRadius: 1, p: 1.5 };
  return <>
    <Typography variant="h6" sx={{ mt: 2 }}>{tr("四組配對比較")}</Typography>
    <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
      {tr("一組配對，是同一來源場景／觀測及指定決策故障下的四組結果：無故障 NONE、僅感知故障 P、僅決策故障 D、雙重故障 PD。以下數量以「組配對」計算，一組包含四筆實驗結果。") + " "}</Typography>
    <Box sx={{ mt: 2, p: 2, border: "1px solid", borderColor: "divider", borderRadius: 1 }}>
      <Typography variant="subtitle2">{tr("這次有多少組配對？")}</Typography>
      <Typography sx={{ mt: 1 }}>{tr("預定配對總數：")}<strong>{value.candidate_group_count.toLocaleString()} {tr("組")}</strong></Typography>
      <Typography color="text.secondary" aria-hidden="true">↓</Typography>
      <Typography>{tr("四組結果完整：")}<strong>{value.complete_group_count.toLocaleString()} {tr("組")}</strong>{tr("；資料不完整：")}{incompleteCount >= 0 ? incompleteCount.toLocaleString() : tr("尚無可用統計")} {tr("組")}</Typography>
      <Typography color="text.secondary" aria-hidden="true">↓</Typography>
      <Stack direction={{ xs: "column", sm: "row" }} spacing={2}>
        <Box sx={{ flex: 1, p: 1.5, bgcolor: "action.hover", borderRadius: 1 }}>
          <Typography variant="subtitle2">{tr("可進行四組比較")}</Typography>
          <Typography variant="h6">{value.eligible_group_count.toLocaleString()} {tr("組（")}{proportion(value.eligible_group_count, value.candidate_group_count)}）</Typography>
          <Typography variant="body2">{tr("四組結果完整，且 P、D、PD 三組的預定注入全部完成。")}</Typography>
        </Box>
        <Box sx={{ flex: 1, p: 1.5, bgcolor: "action.hover", borderRadius: 1 }}>
          <Typography variant="subtitle2">{tr("未納入四組比較")}</Typography>
          <Typography variant="h6">{value.ineligible_group_count.toLocaleString()} {tr("組（")}{proportion(value.ineligible_group_count, value.candidate_group_count)}）</Typography>
          <Typography variant="body2">{tr("包含注入未完成") + " "}{injectionIncompleteCount >= 0 ? injectionIncompleteCount.toLocaleString() : tr("尚無可用統計")} {tr("組、資料不完整") + " "}{incompleteCount >= 0 ? incompleteCount.toLocaleString() : tr("尚無可用統計")} {tr("組。")}</Typography>
        </Box>
      </Stack>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>{tr("上方兩項百分比皆以預定配對總數") + " "}{value.candidate_group_count.toLocaleString()} {tr("組為分母。")}</Typography>
    </Box>
    {!countsMatch && <Alert severity="warning" sx={{ mt: 1 }}>{tr("保存的配對總數尚未對齊，請更新正式評估後再解讀數量流向。")}</Alert>}

    <Typography variant="subtitle2" sx={{ mt: 2 }}>{tr("其餘配對為什麼未納入？")}</Typography>
    {hasExclusionDetails ? <TableContainer><Table size="small" aria-label={tr("未納入四組比較的互斥原因")}>
      <TableHead><TableRow><TableCell>{tr("未納入原因")}</TableCell><TableCell align="right">{tr("配對數（組）")}</TableCell></TableRow></TableHead>
      <TableBody>
        {exclusions.map(([key, count]) => <TableRow key={key}><TableCell>{tr(reasonLabel(key))}</TableCell><TableCell align="right">{count.toLocaleString()}</TableCell></TableRow>)}
        {incompleteCount > 0 && <TableRow><TableCell>{tr("四組結果不完整")}</TableCell><TableCell align="right">{incompleteCount.toLocaleString()}</TableCell></TableRow>}
        <TableRow><TableCell sx={{ fontWeight: 600 }}>{tr("未納入合計")}</TableCell><TableCell align="right" sx={{ fontWeight: 600 }}>{value.ineligible_group_count.toLocaleString()}</TableCell></TableRow>
      </TableBody>
    </Table></TableContainer> : <Alert severity="info" sx={{ mt: 1 }}>{tr("此評估尚未保存互斥原因明細，請更新正式評估。上方總數仍可讀取。")}</Alert>}
    {hasExclusionDetails && !exclusionsMatch && <Alert severity="warning" sx={{ mt: 1 }}>{tr("保存的注入未完成明細與總數不一致，請更新正式評估；不要直接以明細推論全部原因。")}</Alert>}
    <Typography variant="body2" sx={{ mt: 1 }}>{tr("每組配對只計入一個未納入原因，可直接加總。這些紀錄仍保留；此處只說明未納入四組比較，不代表從全部實驗資料刪除。")}</Typography>
    <Alert severity="info" sx={{ mt: 1 }}>{tr("注入完成後仍通過，或診斷錯誤，都不是此處未納入的理由。")}</Alert>

    <Box component="details" sx={detailsStyle}>
      <Box component="summary" sx={{ cursor: "pointer", fontWeight: 600 }}>{tr("查看注入條件與未納入判定（通用規則）")}</Box>
      <Typography variant="body2" sx={{ mt: 1 }}>
        {tr("僅感知故障 P：觀測人口必須與真值不同，才算有實際感知誤差。若兩者相同，就沒有完成預定感知干預。") + " "}</Typography>
      <Typography variant="body2" sx={{ mt: 1 }}>
        {tr("決策故障：「非相鄰目的地」需要可修改的搬移動作與存在、非自身且不相鄰的允許節點；「目的地容量超限」需要合法相鄰、非出口目的地，增加搬移量後要超過目的地可容納量，且不能超過來源人口。找不到符合條件的操作，就記為注入未完成。") + " "}</Typography>
      <Typography variant="body2" sx={{ mt: 1 }}>
        {tr("雙重故障 PD：感知誤差與決策修改都必須完成。D 使用真值人口產生決策，PD 使用觀測人口產生決策，因此可能產生不同的動作，必須各自檢查是否能注入，不能以 D 的結果代替 PD。") + " "}</Typography>
      <Typography variant="body2" sx={{ mt: 1 }}>
        {tr("四組比較要求上述 P、D、PD 三組都完成預定注入。任一組未完成，就不能把這個配對當成完整四組干預來比較。資料缺組時，也會另外列為「四組結果不完整」。規則適用於目前支援故障類型的所有來源 Run；數量隨選定工作改變。") + " "}</Typography>
    </Box>

    <Box component="details" sx={detailsStyle}>
      <Box component="summary" sx={{ cursor: "pointer", fontWeight: 600 }}>{tr("查看各故障組的注入完成情況")}</Box>
      <Typography variant="body2" sx={{ mt: 1 }}>{tr("每列分別檢查同一批四組結果完整的") + " "}{value.complete_group_count.toLocaleString()} {tr("組配對，並以此為分母。完成比例＝該組注入完成數 ÷ 四組結果完整數；這是注入成立率，不是失敗率或診斷正確率。")}</Typography>
      {value.source_effectiveness ? <TableContainer><Table size="small" aria-label={tr("各故障組的注入完成情況")}>
        <TableHead><TableRow><TableCell>{tr("實驗組")}</TableCell><TableCell align="right">{tr("注入完成（組）")}</TableCell><TableCell align="right">{tr("注入未完成（組）")}</TableCell><TableCell align="right">{tr("完成比例")}</TableCell></TableRow></TableHead>
        <TableBody>{["P", "D", "PD"].map((label) => {
          const count = sources[label]?.effective_count;
          const available = typeof count === "number" && count >= 0 && count <= value.complete_group_count;
          return <TableRow key={label}><TableCell>{tr(sourceLabels[label])}</TableCell><TableCell align="right">{available ? count.toLocaleString() : tr("尚無資料")}</TableCell><TableCell align="right">{available ? (value.complete_group_count - count).toLocaleString() : tr("尚無資料")}</TableCell><TableCell align="right">{available ? proportion(count, value.complete_group_count) : tr("尚無資料")}</TableCell></TableRow>;
        })}</TableBody>
      </Table></TableContainer> : <Alert severity="info" sx={{ mt: 1 }}>{tr("此評估尚未保存各故障組的注入統計，請更新正式評估；缺少資料不代表零。")}</Alert>}
      <Typography variant="body2" sx={{ mt: 1 }}>{tr("各列可能重疊，不能相加。「可進行四組比較」要求同一配對的三列都完成，也不能用三列比例取平均或相乘得到。注入完成後仍通過，同樣計入完成數。")}</Typography>
      {value.source_effectiveness && <Box component="details" sx={{ mt: 1 }}>
        <Box component="summary" sx={{ cursor: "pointer" }}>{tr("查看完成比例的信賴區間")}</Box>
        {["P", "D", "PD"].map((label) => <Typography key={label} variant="body2" sx={{ mt: 1 }}>{sourceLabels[label]}：{rateText(sources[label]?.rate, value.complete_group_count)}</Typography>)}
      </Box>}
    </Box>

    <Typography variant="subtitle2" sx={{ mt: 2 }}>{tr("可比較配對的四組通過／失敗結果")}</Typography>
    <Typography variant="body2" sx={{ mt: 1 }}>{tr("以下只分析可進行四組比較的") + " "}<strong>{value.eligible_group_count.toLocaleString()} {tr("組")}</strong>{tr("；本表比例皆以此為分母。")}</Typography>
    {value.eligible_group_count > 0 ? <TableContainer><Table size="small" aria-label={tr("四組通過失敗模式")}>
      <TableHead><TableRow>{labels.map((label) => <TableCell key={label}>{tr(sourceLabels[label])}</TableCell>)}<TableCell align="right">{tr("配對數（組）")}</TableCell><TableCell align="right">{tr("比例")}</TableCell><TableCell>{tr("觀察說明")}</TableCell></TableRow></TableHead>
      <TableBody>{value.pattern_counts.map((item) => {
        const states = patternStates(item.pattern);
        return <TableRow key={item.pattern}>{labels.map((label) => <TableCell key={label}><Chip size="small" variant="outlined" color={states[label] === "PASS" ? "success" : states[label] === "FAIL" ? "error" : "default"} label={states[label] === "PASS" ? tr("通過") : states[label] === "FAIL" ? tr("失敗") : tr("尚無資料")} /></TableCell>)}<TableCell align="right">{item.count.toLocaleString()}</TableCell><TableCell align="right">{proportion(item.count, value.eligible_group_count)}</TableCell><TableCell>{tr(patternMeaning(item.pattern))}</TableCell></TableRow>;
      })}</TableBody>
    </Table></TableContainer> : <Alert severity="info" sx={{ mt: 1 }}>{tr("目前沒有可進行四組比較的配對，因此不提供模式比例。請查看上方未納入原因。")}</Alert>}
    <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
      {tr("本表回答四組驗證結果如何改變；觀察說明不是額外的因果交互作用檢定。來源診斷的 Precision／Recall 使用正式評估定義的計分集合，不能把上方可比較比例當成診斷表現。") + " "}</Typography>
    {value.eligible_group_count > 0 && <Box component="details" sx={detailsStyle}>
      <Box component="summary" sx={{ cursor: "pointer" }}>{tr("查看通過／失敗模式的信賴區間")}</Box>
      {value.pattern_counts.map((item) => <Typography key={item.pattern} variant="body2" sx={{ mt: 1 }}>{labels.map((label) => `${tr(sourceLabels[label])}${getLanguage() === "en" ? ": " : "："}${patternStates(item.pattern)[label] === "PASS" ? tr("通過") : patternStates(item.pattern)[label] === "FAIL" ? tr("失敗") : tr("尚無資料")}`).join(getLanguage() === "en" ? "; " : "；")} — {tr(rateText(item.rate, value.eligible_group_count))}</Typography>)}
    </Box>}

    {value.applicability_breakdown && value.applicability_breakdown.length > 0 && <Box component="details" sx={detailsStyle}>
      <Box component="summary" sx={{ cursor: "pointer", fontWeight: 600 }}>{tr("查看不同拓樸／密度／故障下的配對數量（")}{value.applicability_breakdown.length} {tr("個條件）")}</Box>
      <Typography variant="body2" sx={{ mt: 1 }}>{tr("此表彙整模型與觀測配對。每列「可比較比例」以該列預定配對數為分母；未納入數包含注入未完成與資料不完整。")}</Typography>
      <TableContainer><Table size="small"><TableHead><TableRow><TableCell>{tr("拓樸")}</TableCell><TableCell>{tr("密度")}</TableCell><TableCell>{tr("故障")}</TableCell><TableCell>{tr("預定配對（組）")}</TableCell><TableCell>{tr("可比較（組）")}</TableCell><TableCell>{tr("未納入（組）")}</TableCell><TableCell>{tr("可比較比例與區間")}</TableCell></TableRow></TableHead>
        <TableBody>{value.applicability_breakdown.map((item) => <TableRow key={`${item.topology_id}-${item.ground_truth_regime}-${item.fault_type}`}><TableCell>{item.topology_id}</TableCell><TableCell>{item.ground_truth_regime}</TableCell><TableCell>{faultLabel(item.fault_type)}</TableCell><TableCell>{item.candidate_group_count.toLocaleString()}</TableCell><TableCell>{item.eligible_group_count.toLocaleString()}</TableCell><TableCell>{item.ineligible_group_count.toLocaleString()}</TableCell><TableCell>{rateText(item.eligible_rate, item.candidate_group_count)}</TableCell></TableRow>)}</TableBody>
      </Table></TableContainer>
    </Box>}
  </>;
}
