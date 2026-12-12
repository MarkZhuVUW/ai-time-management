"""Replay audited historical work events with explicit, unmeasured time scenarios."""
from __future__ import annotations
import argparse,csv,gzip,json,math,os
from collections import Counter
from datetime import date,timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
FIELDS=('baseline_minutes','new_minutes_when_covered','replaceable_fraction','maintenance_minutes_per_event','setup_minutes')

def load(model_path:Path,events_path:Path):
    model=json.loads(model_path.read_text())
    with gzip.open(events_path,'rt',encoding='utf-8') as f: ledger=json.load(f)
    plans=model['plans'];events=ledger['events'];ids=[p['id'] for p in plans]
    if len(set(ids))!=len(ids):raise ValueError('Duplicate plan IDs')
    seen=set();message_owner={}
    for e in events:
        if e['event_id'] in seen or e['plan_id'] not in ids:raise ValueError('Duplicate or unknown event')
        seen.add(e['event_id']);date.fromisoformat(e['date_local'])
        if e['measured_minutes'] is not None:raise ValueError('This model expects explicitly unmeasured events')
        for ref in e['evidence']:
            owner=message_owner.setdefault(ref['message_ref'],e['event_id'])
            if owner!=e['event_id']:raise ValueError('Evidence message assigned to multiple modeled events')
    for p in plans:
        for k in FIELDS:
            v=p[k]
            if len(v)!=3 or not all(isinstance(x,(int,float)) and math.isfinite(x) and x>=0 for x in v) or v!=sorted(v):raise ValueError('Invalid cost range')
        if max(p['replaceable_fraction'])>1:raise ValueError('Coverage exceeds one')
    return model,ledger

def scenario(p:dict,count:int,kind='central')->dict:
    if count<0 or int(count)!=count:raise ValueError('Count must be a nonnegative integer')
    if kind=='central':old,new,cov,over,setup=(p[k][1] for k in FIELDS)
    elif kind=='conservative':old,new,cov,over,setup=p[FIELDS[0]][0],p[FIELDS[1]][2],p[FIELDS[2]][0],p[FIELDS[3]][2],p[FIELDS[4]][2]
    elif kind=='optimistic':old,new,cov,over,setup=p[FIELDS[0]][2],p[FIELDS[1]][0],p[FIELDS[2]][2],p[FIELDS[3]][0],p[FIELDS[4]][0]
    else:raise ValueError('Unknown scenario')
    before=count*old
    per_after=(1-cov)*old+cov*new+over
    operations=count*per_after
    charged_setup=setup if count else 0
    delta=old-per_after
    return dict(count=count,before_minutes=round(before,4),after_operations_minutes=round(operations,4),setup_minutes=charged_setup,after_with_setup_minutes=round(operations+charged_setup,4),net_minutes=round(before-operations-charged_setup,4),per_event_before_minutes=old,per_event_after_minutes=round(per_after,4),per_event_net_minutes=round(delta,4),break_even_events=math.ceil(setup/delta-1e-10) if delta>0 else None)

def periods(events,plans,unit):
    if unit not in ('week','month'):raise ValueError('Unknown period')
    first=min(date.fromisoformat(e['date_local']) for e in events);last=max(date.fromisoformat(e['date_local']) for e in events)
    def start(d):return d-timedelta(days=d.weekday()) if unit=='week' else d.replace(day=1)
    begins=[];d=start(first)
    while d<=last:
        begins.append(d)
        d=d+timedelta(days=7) if unit=='week' else (d.replace(year=d.year+1,month=1) if d.month==12 else d.replace(month=d.month+1))
    count=Counter((e['plan_id'],start(date.fromisoformat(e['date_local']))) for e in events)
    first_by={p['id']:min((start(date.fromisoformat(e['date_local'])) for e in events if e['plan_id']==p['id']),default=None) for p in plans}
    rows=[]
    for d in begins:
        for p in plans:
            n=count[p['id'],d];s=scenario(p,n);setup=p['setup_minutes'][1] if first_by[p['id']]==d else 0
            rows.append(dict(period_start=d.isoformat(),plan_id=p['id'],plan=p['name'],audited_events=n,before_minutes_assumed=s['before_minutes'],after_operations_minutes_assumed=s['after_operations_minutes'],setup_minutes_assumed=setup,net_after_setup_minutes_assumed=round(s['before_minutes']-s['after_operations_minutes']-setup,4),data_status='historical_audited_lower_bound_times_unmeasured',not_future_frequency=True))
    return rows

def write_csv(path,rows):
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');w.writeheader();w.writerows(rows)

def figures(plans,results,weekly,monthly,out):
    os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'private/.cache/matplotlib'))
    import matplotlib;matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.font_manager import FontProperties
    font=Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
    if font.exists():plt.rcParams['font.family']=FontProperties(fname=font).get_name();matplotlib.font_manager.fontManager.addfont(str(font))
    plt.rcParams.update({'axes.unicode_minus':False,'font.size':10})
    labels=[p['id']+' '+p['short'] for p in plans];ys=list(range(len(plans)))
    fig,ax=plt.subplots(figsize=(11,6))
    ax.barh([y-.18 for y in ys],[r['central']['per_event_before_minutes'] for r in results],height=.34,label='原流程（假设）',color='#94a3b8')
    ax.barh([y+.18 for y in ys],[r['central']['per_event_after_minutes'] for r in results],height=.34,label='优化后含每次维护（假设）',color='#0f766e')
    ax.set_yticks(ys,labels);ax.invert_yaxis();ax.set_xlabel('分钟／一次同类事件；不是实测，不代表每周发生');ax.set_title('单次操作耗时对比：明确的未测步骤预算');ax.legend();ax.grid(axis='x',alpha=.15)
    fig.tight_layout();fig.savefig(out/'per-event-before-after.png',dpi=180);plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,6))
    ax.barh([y-.18 for y in ys],[r['central']['before_minutes'] for r in results],height=.34,label='已核实事件 × 原耗时假设',color='#94a3b8')
    ax.barh([y+.18 for y in ys],[r['central']['after_operations_minutes'] for r in results],height=.34,label='优化后操作/维护假设',color='#0f766e')
    ax.barh([y+.18 for y in ys],[r['central']['setup_minutes'] for r in results],left=[r['central']['after_operations_minutes'] for r in results],height=.34,label='一次建设成本假设',color='#f59e0b')
    ax.set_yticks(ys,labels);ax.invert_yaxis();ax.set_xlabel('整个已审阅历史样本的分钟情景；不可外推为未来周/月收益');ax.set_title('把设置成本也算进去：并非每个方案现在都回本');ax.legend(fontsize=9);ax.grid(axis='x',alpha=.15)
    fig.tight_layout();fig.savefig(out/'historical-before-after.png',dpi=180);plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,6));vals=[r['central']['net_minutes'] for r in results]
    for y,r in enumerate(results):
        lo=r['conservative']['net_minutes'];hi=r['optimistic']['net_minutes'];v=r['central']['net_minutes']
        ax.barh(y,v,color='#0f766e' if v>=0 else '#dc2626');ax.plot([lo,hi],[y,y],color='#475569',marker='|');ax.text(v+(2 if v>=0 else -2),y,f'{v:g}',ha='left' if v>=0 else 'right',va='center')
    ax.axvline(0,color='#64748b');ax.set_yticks(ys,labels);ax.invert_yaxis();ax.set_xlabel('历史回放：扣一次建设后的净分钟（未测）');ax.set_title('投入门槛：横线是参数情景范围，不是统计置信区间');fig.tight_layout();fig.savefig(out/'historical-net-scenarios.png',dpi=180);plt.close(fig)
    for unit,rows in [('weekly',weekly),('monthly',monthly)]:
        fig,axes=plt.subplots(2,1,figsize=(13,7),sharex=True)
        keys=sorted(set(x['period_start'] for x in rows));x=list(range(len(keys)))
        for p in plans:
            rr=[r for r in rows if r['plan_id']==p['id']]
            axes[0].plot(x,[r['audited_events'] for r in rr],marker='o',markersize=3,label=p['id']+' '+p['short'])
            axes[1].plot(x,[r['before_minutes_assumed']-r['after_operations_minutes_assumed'] for r in rr],marker='o',markersize=3,label=p['id'])
        axes[0].set_ylabel('已审阅工作事件（下限）');axes[0].set_title(('逐周' if unit=='weekly' else '逐月')+'历史记录；零只表示没有纳入本次事件台账')
        axes[1].set_ylabel('操作净省分钟（假设）');axes[1].set_xlabel('日期以Pacific/Auckland归期；多日同事件只计开始期；本图未扣一次设置成本')
        step=max(1,len(keys)//10);axes[1].set_xticks(x[::step],[keys[i] for i in x[::step]],rotation=35,ha='right');axes[0].legend(ncol=4,fontsize=8);axes[1].axhline(0,color='#64748b')
        for ax in axes:ax.grid(alpha=.15)
        fig.tight_layout();fig.savefig(out/f'{unit}-audited-events-and-time.png',dpi=180);plt.close(fig)

def generate(model_path,events_path,out):
    model,ledger=load(model_path,events_path);plans=model['plans'];events=ledger['events'];out.mkdir(parents=True,exist_ok=True)
    results=[];flat=[]
    for p in plans:
        n=sum(e['plan_id']==p['id'] for e in events);r={'id':p['id'],'name':p['name'],**{kind:scenario(p,n,kind) for kind in ['conservative','central','optimistic']}};results.append(r)
        flat.append({'plan_id':p['id'],'plan':p['name'],'audited_historical_events':n,**{k:v for k,v in r['central'].items() if k!='count'},'net_minutes_conservative':r['conservative']['net_minutes'],'net_minutes_optimistic':r['optimistic']['net_minutes'],'time_status':'unmeasured_assumption','future_frequency':'unknown_not_extrapolated'})
    weekly=periods(events,plans,'week');monthly=periods(events,plans,'month')
    write_csv(out/'plans-and-time.csv',flat);write_csv(out/'audited-weekly.csv',weekly);write_csv(out/'audited-monthly.csv',monthly)
    with gzip.open(ROOT/'history-data/history-analysis.json.gz','rt',encoding='utf-8') as source: history=json.load(source)
    chats_monthly=[{'period':k,'observed_user_messages':v,'inferred_sessions':history['metrics']['monthly_inferred_sessions'].get(k,0)} for k,v in history['metrics']['monthly_counts'].items()]
    chats_weekly=[{'period':k,'observed_user_messages':v,'inferred_sessions':history['metrics']['weekly_inferred_sessions'].get(k,0)} for k,v in history['metrics']['weekly_counts'].items()]
    write_csv(out/'all-history-monthly-counts.csv',chats_monthly);write_csv(out/'all-history-weekly-counts.csv',chats_weekly)
    summary={'schema_version':1,'status':'historical_event_replay_with_unmeasured_time_assumptions','audited_events':len(events),'plans':results,'future_weekly_or_monthly_time_savings':'unknown_no_extrapolation','combined_portfolio_savings':None,'reason_no_sum':'Shared setup, related projects and historical repairs may overlap; no prospective frequency established.'}
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    figures(plans,results,weekly,monthly,out)
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    fig,axes=plt.subplots(2,1,figsize=(13,7))
    for ax,rows,title in zip(axes,[chats_monthly,chats_weekly],['全部历史：按月用户消息量','全部历史：按ISO周用户消息量']):
        moments=[date.fromisoformat(r['period']+'-01') if len(r['period'])==7 else date.fromisocalendar(int(r['period'][:4]),int(r['period'][-2:]),1) for r in rows]
        ax.bar(moments,[r['observed_user_messages'] for r in rows],width=20 if rows is chats_monthly else 5,color='#0f766e');ax.set_title(title);ax.set_ylabel('消息数量，非任务数或工时');ax.xaxis.set_major_locator(mdates.MonthLocator(interval=4));ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'));ax.tick_params(axis='x',labelrotation=30);ax.grid(axis='y',alpha=.15)
    fig.suptitle('导出中的可观测活动；只反映实际提供的输入',fontsize=11);fig.tight_layout();fig.savefig(out/'all-history-activity.png',dpi=170);plt.close(fig)
    try:
        from openpyxl import Workbook
        wb=Workbook();wb.remove(wb.active)
        headers={'plan_id':'方案ID','plan':'方案','audited_historical_events':'已核实历史事件数','before_minutes':'原总分钟（估）','after_operations_minutes':'优化操作总分钟（估）','setup_minutes':'一次设置分钟（估）','after_with_setup_minutes':'优化含设置总分钟（估）','net_minutes':'扣设置净省分钟（估）','per_event_before_minutes':'原分钟每次（估）','per_event_after_minutes':'优化含维护每次（估）','per_event_net_minutes':'每次净省（估）','break_even_events':'回本事件门槛','net_minutes_conservative':'保守净分钟（估）','net_minutes_optimistic':'乐观净分钟（估）','time_status':'耗时性质','future_frequency':'未来频率','period_start':'归期开始日','audited_events':'已审阅事件数','before_minutes_assumed':'原分钟（假设）','after_operations_minutes_assumed':'优化操作分钟（假设）','setup_minutes_assumed':'设置分钟（假设）','net_after_setup_minutes_assumed':'扣设置净省（假设）','data_status':'数据性质','not_future_frequency':'不可外推未来频率','period':'观测周期','observed_user_messages':'用户消息数','inferred_sessions':'推断交互会话数'}
        for name,rows in [('方案耗时假设',flat),('逐周台账情景',weekly),('逐月台账情景',monthly),('聊天每月数量',chats_monthly),('聊天每周数量',chats_weekly)]:
            s=wb.create_sheet(name);s.append([headers.get(k,k) for k in rows[0]]);
            for r in rows:s.append(list(r.values()))
            s.freeze_panes='C2';s.auto_filter.ref=s.dimensions
            from openpyxl.styles import Alignment,Font,PatternFill
            from openpyxl.utils import get_column_letter
            for cell in s[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='0F766E');cell.alignment=Alignment(wrap_text=True)
            s.row_dimensions[1].height=34
            for i,key in enumerate(rows[0],1):s.column_dimensions[get_column_letter(i)].width=32 if key=='plan' else 21
        notes=wb.create_sheet('先读说明',0);notes.column_dimensions['A'].width=115;notes.append(['次数是已审阅历史事件下限；分钟全部是未测步骤预算；不是未来频率或已实现省时。']);notes.append(['设置成本只在每方案首次历史事件归期；负数表示初期多花时间。']);notes.append(['不同方案不可相加宣称总收益；数据覆盖及方案详情见REPORT.zh-CN.md。'])
        wb.save(out/'time-audit.xlsx')
    except ImportError:pass
    report=['# Historical workflow scenarios','','Counts come only from supplied records. Time estimates are assumptions, not measured savings.','',
            '| Plan | Audited events | Before minutes | After with setup | Net minutes |',
            '|---|---:|---:|---:|---:|']
    for r in results:
        c=r['central']
        report.append(f"|{r['id']}|{c['count']}|{c['before_minutes']:g}|{c['after_with_setup_minutes']:g}|{c['net_minutes']:g}|")
    report+=['','![Historical activity](all-history-activity.png)','Do not extrapolate historical events into a guaranteed future frequency.']
    (out/'REPORT.zh-CN.md').write_text('\n'.join(report)+'\n')
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--model',type=Path,default=ROOT/'data/opportunity-plans.json');p.add_argument('--events',type=Path,default=ROOT/'history-data/opportunity-events.json.gz');p.add_argument('--out',type=Path,default=ROOT/'reports/opportunities');a=p.parse_args();s=generate(a.model,a.events,a.out);print(json.dumps({'audited_events':s['audited_events'],'plans':len(s['plans']),'output':str(a.out)},ensure_ascii=False))
if __name__=='__main__':main()
