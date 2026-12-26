"""Generate an honest, shareable audit. Raw conversations never enter the report."""

from __future__ import annotations

import argparse
import csv
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from audit.economics import load_scenarios

ROOT = Path(__file__).resolve().parents[1]


def render_chart(candidates: list[dict], results: list[dict], out: Path) -> None:
    os.environ.setdefault("MPLCONFIGDIR", str(ROOT / "private/.cache/matplotlib"))
    os.environ.setdefault("XDG_CACHE_HOME", str(ROOT / "private/.cache"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "svg.fonttype": "none"})
    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    fig.patch.set_facecolor("#f8fafc")
    ax.set_facecolor("#f8fafc")
    for index, (candidate, result) in enumerate(zip(candidates, results)):
        values = result["net_minutes_per_week"]
        ax.barh(index, values["central"], height=0.42, color="#2563eb")
        ax.plot([values["low"], values["high"]], [index, index], color="#0f172a", lw=1.4)
        ax.plot([values["low"], values["high"]], [index, index], "|", color="#0f172a", ms=9)
        ax.scatter([values["central"]], [index], color="#fff", edgecolors="#0f172a", s=36, zorder=3)
        ax.annotate(f" {values['central']:g} min/wk", (values["central"], index),
                    xytext=(0, 17), textcoords="offset points", color="#1e3a8a", fontsize=9)
    ax.set_yticks(range(len(candidates)), [c["name_chart"] for c in candidates])
    ax.invert_yaxis()
    ax.axvline(0, color="#64748b", linewidth=1)
    ax.set_xlabel("Incremental net minutes saved per week (assumed inputs)")
    ax.set_title("WHAT-IF SCENARIOS — ASSUMED INPUTS, NOT MEASURED USER TIME", loc="left", pad=25, weight="bold", fontsize=12)
    ax.grid(axis="x", alpha=0.18)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    fig.text(0.015, 0.05, "Bars = central assumption; whiskers = low/high scenarios, NOT confidence intervals.", fontsize=9)
    fig.text(0.015, 0.015, "Existing automation is excluded. Projects overlap: do not sum bars. Negative values mean extra work.", fontsize=8)
    fig.tight_layout(rect=(0, 0.1, 1, 1))
    fig.savefig(out / "scenario-savings.svg")
    fig.savefig(out / "scenario-savings.png", dpi=180)
    plt.close(fig)


def observed_summary(history: dict | None) -> dict:
    """Allowlist aggregate statistics, keeping per-message evidence private."""
    if history is None:
        return {"loaded": False, "status": "not_provided", "counts": None, "window": None}
    result = {"loaded": True}
    for key in ("status", "counts", "window", "quality", "categories", "recent_90_days", "older", "limitations"):
        result[key] = history.get(key)
    result["metrics"] = {key: value for key, value in history.get("metrics", {}).items()
                         if key not in ("daily_counts", "weekly_counts", "weekly_inferred_sessions",
                                        "monthly_counts", "monthly_inferred_sessions")}
    result["coverage"] = "Only supplied exports; complete account/workspace coverage unknown"
    return result


def render_observed_chart(history: dict, out: Path) -> bool:
    if history.get("status") != "analyzed":
        return False
    import matplotlib.pyplot as plt

    categories = history.get("categories", {})
    pairs = sorted(((name, row["primary_user_messages"]) for name, row in categories.items()),
                   key=lambda item: item[1], reverse=True)
    pairs = [(name, count) for name, count in pairs if count > 0]
    if not pairs:
        return False
    fig, ax = plt.subplots(figsize=(11, max(4.5, len(pairs) * .4 + 2)))
    ax.barh([name for name, _ in pairs], [count for _, count in pairs], color="#0f766e")
    ax.invert_yaxis()
    ax.set_xlabel("Observed user messages (primary rule-based category; not task count)")
    ax.set_title("SUPPLIED EXPORTS ONLY — TOPIC COUNTS, NOT INEFFICIENCY", loc="left", fontsize=12, pad=20)
    ax.grid(axis="x", alpha=.2)
    ax.set_axisbelow(True)
    fig.text(.02, .025, "Classification needs review. More questions do not establish wasted time or automation suitability.", fontsize=8)
    fig.tight_layout(rect=(0, .06, 1, 1))
    fig.savefig(out / "observed-topic-counts.svg")
    fig.savefig(out / "observed-topic-counts.png", dpi=180)
    plt.close(fig)
    return True


def write_dashboard(candidates: list[dict], out: Path) -> None:
    # Candidate fields are from versioned local assumptions, serialized as data only.
    encoded = json.dumps(candidates, ensure_ascii=False).replace("<", "\\u003c")
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>自动化收益：假设计算器</title>
<style>body{font:16px/1.7 system-ui,sans-serif;background:#f8fafc;color:#0f172a;max-width:1000px;margin:32px auto;padding:0 22px}h1{font-size:28px}.notice{border-left:5px solid #f59e0b;background:#fffbeb;padding:16px}section{background:white;border:1px solid #cbd5e1;border-radius:12px;padding:20px;margin:20px 0}label{display:block}input{width:90px;font:inherit;margin:5px}input[aria-invalid=true]{outline:2px solid #b91c1c}svg{display:block;width:100%;height:42px}small{display:block;color:#475569}output{display:block;margin-top:12px;font-weight:bold}output[data-error=true]{color:#991b1b}</style>
<h1>哪些重复工作值得自动化？</h1>
<p class="notice">这是收益情景计算器，不是你的历史行为统计。默认数字全部是假设，不能当成已经节省的时间；接入真实历史和短期计时后再替换。已有自动化收益不计入，项目之间可能重叠，不能相加。</p>
<p>净省时 = 每周增量人工核查次数 × 能替代的比例 ×（原耗时 − 审核耗时）− 维护 − 异常处理。提问消息数不能直接代替人工核查次数。</p>
<main id="cards"></main><p>请只输入仍在手工完成的动作；不用填写账户、代码或聊天内容。输入保存在当前页面内存中，刷新即恢复默认，不联网。</p>
<script>const candidates=__DATA__;
const fields=[['freq','仍需人工核查次数 / 周'],['manual','原来每次分钟'],['review','自动化后每次审核分钟'],['coverage','能替代的比例（0—1）'],['maintenance','每周维护分钟'],['exceptions','每周异常分钟'],['build','一次性建设分钟']];
for(const c of candidates){const s=document.createElement('section');const title=document.createElement('h2');title.textContent=c.name_zh;s.append(title);const defaults={freq:c.checks_per_week.central,manual:c.manual_minutes_per_check,review:c.review_minutes_per_check,coverage:c.automation_fraction.central,maintenance:c.maintenance_minutes_per_week,exceptions:c.exception_minutes_per_week,build:c.build_minutes.central};
const inputs={};for(const [key,label]of fields){const el=document.createElement('label');el.textContent=label+' ';const input=document.createElement('input');input.type='number';input.min=0;input.step='any';if(key==='coverage')input.max=1;input.value=defaults[key];el.append(input);s.append(el);inputs[key]=input;}
const output=document.createElement('output');output.setAttribute('aria-live','polite');s.append(output);const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 800 100');svg.setAttribute('preserveAspectRatio','none');svg.setAttribute('role','img');svg.setAttribute('aria-label','净省时情景柱状图');s.append(svg);const scale=document.createElement('small');s.append(scale);const gate=document.createElement('p');gate.textContent='验收前提：'+c.validation_gate;s.append(gate);
function update(){
 const v={};let problem='';
 for(const [key,label] of fields){
  const input=inputs[key],value=input.valueAsNumber;
  const invalid=!Number.isFinite(value)||value<0||(key==='coverage'&&value>1);
  input.setAttribute('aria-invalid',String(invalid));
  if(invalid&&!problem)problem=key==='coverage'?'能替代的比例请输入 0 到 1 之间的数字。':label+'请输入非负数字。';
  v[key]=value;
 }
 const net=v.freq*v.coverage*(v.manual-v.review)-v.maintenance-v.exceptions;
 const annual=(net*52-v.build)/60;
 const payback=net>0?v.build/net:null;
 if(!problem&&(!Number.isFinite(annual)||(payback!==null&&!Number.isFinite(payback))))problem='数值超出计算范围，请减小输入值。';
 output.dataset.error=String(Boolean(problem));
 svg.replaceChildren();svg.style.display=problem?'none':'block';
 scale.textContent='';
 if(problem){output.textContent=problem;return;}
 const weekly=net<0?'多用 '+(-net).toFixed(1):'净省 '+net.toFixed(1);
 const yearly=annual<0?'多用 '+(-annual).toFixed(1):'净省 '+annual.toFixed(1);
 const recovery=payback===null?'无法回本':'约 '+payback.toFixed(1)+' 周回本';
 output.textContent=`${weekly} 分钟/周，首年扣除建设时间后${yearly} 小时，${recovery}。`;
 scale.textContent='左侧多用，右侧净省。每侧最多显示 75 分钟。'+(Math.abs(net)>75?'柱长已截断，以上方数值为准。':'');
 const ns='http://www.w3.org/2000/svg';const baseline=document.createElementNS(ns,'line');baseline.setAttribute('x1',400);baseline.setAttribute('x2',400);baseline.setAttribute('y1',10);baseline.setAttribute('y2',90);baseline.setAttribute('stroke','#64748b');svg.append(baseline);const rect=document.createElementNS(ns,'rect');const width=Math.min(375,Math.abs(net)*5);rect.setAttribute('x',net>=0?400:400-width);rect.setAttribute('y',25);rect.setAttribute('width',width);rect.setAttribute('height',35);rect.setAttribute('fill',net>=0?'#2563eb':'#dc2626');svg.append(rect);}
for(const i of Object.values(inputs))i.addEventListener('input',update);document.getElementById('cards').append(s);update();}
</script></html>""".replace("__DATA__", encoded)
    (out / "calculator.html").write_text(page, encoding="utf-8")


def generate(scenario_path: Path, out: Path, history_path: Path | None = None) -> None:
    data, results = load_scenarios(scenario_path)
    # Explicit allowlist: do not copy per-message evidence_index/source paths to GitHub.
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path else None
    generated_names = ("summary.json", "scenarios.csv", "REPORT.zh-CN.md", "scenario-savings.svg",
                       "scenario-savings.png", "calculator.html", "observed-topic-counts.svg", "observed-topic-counts.png")
    if history_path and any(history_path.resolve() == (out / name).resolve() for name in generated_names):
        raise ValueError("Report output must not overwrite the source history analysis")
    if history is not None and (not isinstance(history, dict) or history.get("schema_version") != 1
                                or history.get("status") not in ("analyzed", "no_user_messages", "no_dated_user_messages")):
        raise ValueError("Expected an audit.history schema_version=1 analysis, not a raw export")
    out.mkdir(parents=True, exist_ok=True)
    # Remove only our own stale observed plots, never arbitrary files in the directory.
    if not history or history.get("status") != "analyzed":
        for name in ("observed-topic-counts.svg", "observed-topic-counts.png"):
            (out / name).unlink(missing_ok=True)
    summary = {
        "generated_date": datetime.now(ZoneInfo("Pacific/Auckland")).date().isoformat(),
        "history": observed_summary(history),
        "scenario_status": data["status"], "scenarios": results,
        "no_combined_savings_total": "candidate scopes may overlap",
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (out / "scenarios.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["候选", "数据性质", "假设人工核查/周", "原分钟/次", "审核分钟/次", "覆盖率", "维护及异常/周", "净分钟低", "净分钟中", "净分钟高", "建设分钟中", "回本周中", "首年净小时中"])
        for c, r in zip(data["candidates"], results):
            writer.writerow([c["name_zh"], "纯情景假设_非历史实测", c["checks_per_week"]["central"],
                             c["manual_minutes_per_check"], c["review_minutes_per_check"],
                             c["automation_fraction"]["central"], c["maintenance_minutes_per_week"] + c["exception_minutes_per_week"],
                             *[r["net_minutes_per_week"][s] for s in ("low", "central", "high")],
                             r["build_minutes_central"], r["central_payback_weeks"], r["central_annual_net_hours_after_build"]])
    rows = []
    for c, r in zip(data["candidates"], results):
        net = r["net_minutes_per_week"]
        rows.append(f"| {c['name_zh']} | {c['checks_per_week']['central']:g} | {net['low']:g} / {net['central']:g} / {net['high']:g} | {r['build_minutes_central']} | {r['central_payback_weeks']} | {r['central_annual_net_hours_after_build']} |")
    payback_examples = "；".join(f"{r['name_zh']}约{r['central_payback_weeks']}周回本" if r["central_payback_weeks"] is not None
                                 else f"{r['name_zh']}无法回本" for r in results)
    history_note = "未提供；没有真实历史问题总数、重复次数、平均每周次数，也没有实测时间。"
    observed_section = ""
    if history:
        history_note = (f"已导入，状态 `{history.get('status')}`；匿名汇总见 summary.json。"
                        "分类仍需人工核对；有数据不等于任务识别和耗时测量已经完成。")
        counts = history.get("counts", {})
        metrics = history.get("metrics", {})
        recent, older = history.get("recent_90_days", {}), history.get("older", {})
        category_rows = "\n".join(
            f"| {name} | {row['primary_user_messages']} | {row['inferred_sessions']} | {row['prompts_per_calendar_week']} |"
            for name, row in sorted(history.get("categories", {}).items(), key=lambda item: item[1]["primary_user_messages"], reverse=True))
        observed_section = f"""
## 已提供导出中的实际统计（主题初筛，非低效排名）

用户消息 {counts.get('user_messages')}；有效日期消息 {counts.get('dated_user_messages')}；每个日历周 {metrics.get('prompts_per_calendar_week')} 条；推断交互会话 {metrics.get('inferred_sessions')} 段。会话不等于实际工作次数。

最近90天：{recent.get('user_messages')} 条 / {recent.get('calendar_days')} 天，{recent.get('prompts_per_calendar_week')} 条/周。更早：{older.get('user_messages')} 条 / {older.get('calendar_days')} 天，{older.get('prompts_per_calendar_week')} 条/周。

| 初筛标签 | 实际主标签消息数 | 推断交互会话 | 消息/日历周 |
| --- | ---: | ---: | ---: |
{category_rows}

记录覆盖只代表实际提供的导出。质量计数见 `summary.json`；未分类内容、规则误判和跨次工作需要私有原文复核，不能用主题热度推断浪费时间。
"""
    report = ("# Workflow scenario report\n\n"
              + history_note + "\n\n" + observed_section + "\n\n"
              + "All time estimates are assumptions, not measured user labour.\n\n"
              + "| Candidate | Weekly checks | Low / central / high minutes | Setup | Payback weeks | First year hours |\n"
              + "|---|---:|---:|---:|---:|---:|\n" + "\n".join(rows)
              + "\n\nScopes may overlap; do not sum scenarios. Validate inputs before automation.\n")
    (out / "REPORT.zh-CN.md").write_text(report, encoding="utf-8")
    render_chart(data["candidates"], results, out)
    if history:
        render_observed_chart(history, out)
    write_dashboard(data["candidates"], out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", type=Path, default=ROOT / "examples/scenarios.synthetic.json")
    parser.add_argument("--out", type=Path, default=ROOT / "reports")
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    generate(args.scenarios, args.out, args.history)


if __name__ == "__main__":
    main()
