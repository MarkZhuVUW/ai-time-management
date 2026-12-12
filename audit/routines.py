"""Model recurring needs from durable responsibilities, independently of chat counts."""
from __future__ import annotations
import argparse,csv,gzip,json,math,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
COSTS=('before_minutes','after_minutes','maintenance_minutes','setup_minutes','added_monthly_minutes','added_annual_minutes')

def validate(model,evidence):
    refs={r['message_ref'] for r in evidence['records']};seen=set()
    for r in model['routines']:
        if r['id'] in seen:raise ValueError('Duplicate routine')
        seen.add(r['id'])
        if not r['why_routine'] or not r['cadence_basis'] or not r['evidence_refs'] or not set(r['evidence_refs'])<=refs:raise ValueError('Routine needs evidence and cadence basis')
        if r.get('frequency_from_prompt_count') is not False:raise ValueError('Chat frequency must not set routine cadence')
        if not isinstance(r['cycles_per_year'],(int,float)) or not math.isfinite(r['cycles_per_year']) or r['cycles_per_year']<=0:raise ValueError('Invalid cadence')
        for key in COSTS:
            a=r[key]
            if len(a)!=3 or sorted(a)!=a or not all(isinstance(x,(int,float)) and math.isfinite(x) and x>=0 for x in a):raise ValueError('Invalid cost range')
    return model

def project(r,scenario='central',baseline='manual_equivalent'):
    if baseline not in ('manual_equivalent','new_coverage','already_covered'):raise ValueError('Unknown baseline state')
    if scenario=='central':old,new,maint,setup,monthly,annual=[r[k][1] for k in COSTS]
    elif scenario=='conservative':old=r['before_minutes'][0];new,maint,setup,monthly,annual=[r[k][2] for k in COSTS[1:]]
    elif scenario=='optimistic':old=r['before_minutes'][2];new,maint,setup,monthly,annual=[r[k][0] for k in COSTS[1:]]
    else:raise ValueError('Unknown scenario')
    n=r['cycles_per_year'];before=n*old if baseline=='manual_equivalent' else 0
    after=n*(new+maint)+12*monthly+annual
    if baseline=='already_covered':before=after=setup=0
    saved=before-after
    return {'baseline_state':baseline,'cycles_per_standard_year':n,'annual_before_min':before,'annual_after_min':after,'weekly_before_min':before/52,'weekly_after_min':after/52,'monthly_before_min':before/12,'monthly_after_min':after/12,'weekly_saved_min':saved/52,'monthly_saved_min':saved/12,'annual_saved_min':saved,'setup_min':setup,'first_year_net_min':saved-setup,'recurring_time_if_new_min_per_month':after/12,'time_is_measured':False}

def validate_cost_steps(model,cost_steps):
    if cost_steps.get('assumptions_only') is not True:raise ValueError('Step budgets are unmeasured assumptions')
    indexed={r['id']:r for r in cost_steps['routines']}
    if len(indexed)!=len(cost_steps['routines']) or set(indexed)!={r['id'] for r in model['routines']}:raise ValueError('Step budget routine mismatch')
    for r in model['routines']:
        detail=indexed[r['id']]
        for steps,key in [('before','before_minutes'),('after','after_minutes')]:
            if not detail[steps] or any(not s['step'] or not isinstance(s['minutes'],(int,float)) or not math.isfinite(s['minutes']) or s['minutes']<0 for s in detail[steps]):raise ValueError('Invalid step budget')
            if not math.isclose(sum(s['minutes'] for s in detail[steps]),r[key][1]):raise ValueError('Step budget does not match scenario')
        for key,target in [('maintenance_per_cycle','maintenance_minutes'),('added_monthly','added_monthly_minutes'),('added_annual','added_annual_minutes'),('setup','setup_minutes')]:
            if detail[key]!=r[target][1]:raise ValueError('Maintenance or setup mismatch')
    return indexed

def csvout(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');w.writeheader();w.writerows(rows)

def plots(model,rows,out):
    os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'private/.cache/matplotlib'))
    import matplotlib;matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.font_manager import FontProperties
    fp=Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
    if fp.exists():matplotlib.font_manager.fontManager.addfont(str(fp));plt.rcParams['font.family']=FontProperties(fname=str(fp)).get_name()
    plt.rcParams.update({'axes.unicode_minus':False,'font.size':10})
    names=[r['id']+' '+r['name'] for r in model['routines']];yy=list(range(len(rows)))
    fig,axes=plt.subplots(1,2,figsize=(14,6.7),sharey=True)
    for ax,unit,title in zip(axes,['weekly','monthly'],['每周等效预算','标准月等效预算']):
        ax.barh([y-.18 for y in yy],[r['central'][unit+'_before_min'] for r in rows],height=.34,color='#94a3b8',label='同等工作手工完成（假设）')
        ax.barh([y+.18 for y in yy],[r['central'][unit+'_after_min'] for r in rows],height=.34,color='#0f766e',label='方案后含输入/复核/维护（假设）')
        ax.set_title(title);ax.set_xlabel('分钟；不含一次设置');ax.grid(axis='x',alpha=.15)
    axes[0].set_yticks(yy,names);axes[0].invert_yaxis();axes[1].legend(loc='lower right',fontsize=8)
    fig.suptitle('Routine设计情景：按周度责任／月结／税年，不按聊天提问数',weight='bold');fig.text(.015,.02,'并非你的实测工时。若原本未做，则方案后时间是新增检查成本；若已被工具覆盖，新增收益为0。年度项按52周/12月摊开仅为预算等效。',fontsize=9);fig.tight_layout(rect=[0,.055,1,.94]);fig.savefig(out/'routine-week-month.png',dpi=170);plt.close(fig)
    fig,ax=plt.subplots(figsize=(12,6))
    for i,r in enumerate(rows):
        v=r['central']['first_year_net_min']/60;lo=r['conservative']['first_year_net_min']/60;hi=r['optimistic']['first_year_net_min']/60
        ax.barh(i,v,color='#0f766e' if v>=0 else '#dc2626');ax.plot([lo,hi],[i,i],color='#64748b',marker='|');ax.text(v+(0.1 if v>=0 else -.1),i,f'{v:.1f}h',ha='left' if v>=0 else 'right',va='center')
    ax.axvline(0,color='#64748b');ax.set_yticks(yy,names);ax.invert_yaxis();ax.set_xlabel('小时／标准年，扣一次设置；情景范围不是置信区间');ax.set_title('若目前用人工完成同等routine：首年净省时情景（不可跨行直接相加）');fig.tight_layout();fig.savefig(out/'routine-first-year.png',dpi=170);plt.close(fig)

def generate(model_path,evidence_path,out,cost_steps_path=None):
    model=json.loads(model_path.read_text())
    with gzip.open(evidence_path,'rt') as f:evidence=json.load(f)
    validate(model,evidence)
    cost_steps=json.loads((cost_steps_path or ROOT/'data/routine-cost-steps.json').read_text())
    step_index=validate_cost_steps(model,cost_steps);out.mkdir(parents=True,exist_ok=True)
    results=[];flat=[];states=[]
    for r in model['routines']:
        x={'id':r['id'],'name':r['name'],**{s:project(r,s) for s in ['central','conservative','optimistic']}};results.append(x)
        flat.append({'id':r['id'],'routine':r['name'],'evidence_level':r['evidence_level'],'cadence':r['cadence'],'cadence_basis':r['cadence_basis'],**x['central'],'current_manual_status':'unknown','scenario_not_observed_frequency':True})
        for state in ['manual_equivalent','new_coverage','already_covered']:states.append({'id':r['id'],'routine':r['name'],**project(r,baseline=state)})
    csvout(out/'routine-week-month.csv',flat);csvout(out/'baseline-state-comparison.csv',states)
    summary={'status':'routine_adoption_scenarios_not_measured_user_labour','selection_basis':model['selection_principle'],'results':results,'aggregate_savings':None,'no_sum_reason':model['no_aggregate_savings'],'evidence_references_verified':len(evidence['records'])}
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n');plots(model,results,out)
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment
    from openpyxl.utils import get_column_letter
    wb=Workbook();s=wb.active;s.title='先读口径';s.column_dimensions['A'].width=120
    for text in ['周期来自持续责任和建议安排，不来自聊天次数。只提一次也能有明确routine需要。','所有分钟均未测；表格比较的是人工完成同等工作的情景，不证明你现在花这些时间。','如果现在没有做同等检查：新流程是新增成本与覆盖；如果工具已完全覆盖：不重复建设，新增收益0。','标准年52周/12月；年度税务项月周数为等效预算，不是每周真的办理。','有共享输入与已有自动化，禁止直接加总承诺总收益。']:
        s.append([text]);s.cell(s.max_row,1).alignment=Alignment(wrap_text=True);s.row_dimensions[s.max_row].height=35
    for title,rs in [('Routine周月预算',flat),('三种当前基线情形',states)]:
        s=wb.create_sheet(title);s.append(list(rs[0]));
        for row in rs:s.append(list(row.values()))
        s.freeze_panes='C2';s.auto_filter.ref=s.dimensions;s.row_dimensions[1].height=40
        for c in s[1]:c.fill=PatternFill('solid',fgColor='0F766E');c.font=Font(bold=True,color='FFFFFF');c.alignment=Alignment(wrap_text=True)
        for i,key in enumerate(rs[0],1):s.column_dimensions[get_column_letter(i)].width=40 if key in ('routine','cadence_basis') else 24
    s=wb.create_sheet('未测步骤预算');s.append(['routine','口径','动作','分钟'])
    for r in model['routines']:
        d=step_index[r['id']]
        for side,label in [('before','同等人工/每周期'),('after','方案操作/每周期')]:
            for step in d[side]:s.append([r['id'],label,step['step'],step['minutes']])
        for key,label in [('maintenance_per_cycle','维护/每周期'),('added_monthly','附加/每月'),('added_annual','附加/每年'),('setup','一次设置')]:s.append([r['id'],label,label,d[key]])
    s.freeze_panes='A2';s.auto_filter.ref=s.dimensions
    for col,width in [('A',12),('B',25),('C',60),('D',12)]:s.column_dimensions[col].width=width
    wb.save(out/'routine-analysis.xlsx')
    report=['# Routine scenario report','','Input-dependent scenarios, not measured savings. Shared work must not be counted twice.','',
            '| Routine | Annual manual minutes | Annual operations | Setup | First-year net minutes |',
            '|---|---:|---:|---:|---:|']
    for r,x in zip(model['routines'],results):
        c=x['central']
        report.append(f"|{r['id']} {r['name']}|{c['annual_before_min']:g}|{c['annual_after_min']:g}|{c['setup_min']:g}|{c['first_year_net_min']:g}|")
    report+=['','![Routine budgets](routine-week-month.png)','![First year scenarios](routine-first-year.png)']
    (out/'REPORT.zh-CN.md').write_text('\n'.join(report)+'\n')
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',type=Path,default=ROOT/'data/routine-model.json');p.add_argument('--evidence',type=Path,default=ROOT/'history-data/routine-evidence-index.json.gz');p.add_argument('--cost-steps',type=Path,default=ROOT/'data/routine-cost-steps.json');p.add_argument('--out',type=Path,default=ROOT/'reports/routines');a=p.parse_args();s=generate(a.model,a.evidence,a.out,a.cost_steps);print(json.dumps({'routines':len(s['results']),'evidence_refs':s['evidence_references_verified'],'output':str(a.out)},ensure_ascii=False))
if __name__=='__main__':main()
