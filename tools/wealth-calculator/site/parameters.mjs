import {logDiagnostic} from "./diagnostics.mjs";
import { sp500HistoricalReturn, defaultAuCitizenshipMonths, defaultCurrentAge, annualInflation } from "./model.mjs";

// 字段格式：[参数键、显示名称、示例值、最小值、输入步长、最大值（可选）]。
export const groups = [
  [
    "初始资产与时间",
    "现金、KiwiSaver 和澳洲 Super 余额可留空，按零计。起始年份和模拟期限可改。",
    [
      ["stock", "IBKR / 股票起始年底余额（NZD）", null, 0, 1000],
      ["cash", "其他可投资现金（NZD）", null, 0, 1000],
      ["ks", "KiwiSaver 起始年底余额（NZD）", null, 0, 1000],
      ["ausuper", "澳洲 Super 起始年底余额（AUD）", null, 0, 1000],
      ["home", "奥克兰房产起始年底市值（NZD）", null, 0, 10000],
      ["loan", "起始年底剩余房贷本金（NZD）", null, 0, 1000],
      ["currentAge", "起始年底年龄（Super 领取条件）", null, 18, 1, 120],
      ["years", "模拟年限（年）", 30, 1, 1, 100],
      ["start", "起始年份（年底资产基准）", new Date().getFullYear(), 2000, 1, 2100],
    ],
  ],
  [
    "中国资产 · 压力情景",
    "可选。仅计入你明确认为最终可动用的中国资产；父母名下资产不自动计入。填写起始年底可出售净值（万本币，市值扣贷款及预计费用；250 代表 250 万本币）。底层参数和 JSON 仍按人民币元保存。名义人民币第1–10年每年−6%，第11–20年每年−3%，之后0%；使用最近可用参考汇率，单次模拟固定。第N年末一次性出售并转入IBKR，出售前不产生可用现金；假定可合法汇出且不另扣出售税费，非房价预测。",
    [
      ["chinaAsset", "中国资产起始年底总净市值（万 RMB）", null, 0, 10000],
      ["chinaSellYear", "中国资产卖出年份（0 = 不卖）", null, 0, 1, 100],
    ],
  ],
  [
    "工资、福利、父母资助",
    "奖金、税后福利和父母资助可留空，按零计。",
    [
      ["base", "新西兰基本年薪（NZD）", null, 0, 1000],
      ["bonus", "奖金及其他应税现金收入 / 年（NZD）", null, 0, 1000],
      ["other", "其他税后现金福利 / 年（NZD）", null, 0, 100],
      ["auuplift", "澳洲现金薪资提升（%，同币种比较）", null, -90, 1, 300],
      ["gift", "父母每年资助（RMB，固定20年）", null, 0, 10000],
    ],
  ],
  [
    "房贷与持房",
    "新西兰房贷全程使用同一个年利率；定期还款按真实期数模拟，不额外提前还贷，剩余现金按投资计划分配。年持房预算填三项合计，旧设置自动加总。无房贷时跳过还款设置。周租金留空按零计；固定10%空置，每年涨1%。自己租房全年付租，同样每年涨1%。情景假设：租金不缴税，亦不计入FIF边际税率；不代表实际税法免税。",
    [
      ["rate", "新西兰房贷年利率（全程固定，%）", null, 0, 0.01, 30],
      ["pay", "每期房贷还款（含本息，NZD）", null, 0, 10],
      ["freq", "新西兰房贷还款频率", null, 1, 1, 365],
      ["housegrowth", "新西兰房价年增长率 (%)", null, -30, 0.1, 30],
      ["rentIn", "自住期间满租周租金（NZD）", null, 0, 10],
      ["holdingCost", "地税、房屋保险和维护合计 / 年（NZD）", null, 0, 100, 3e12],
    ],
  ],
  [
    "卖房、租房与移居",
    "C、D 共用卖奥克兰房和赴澳的时间。两条卖房时间留空跟随赴澳月份，可分别覆盖。搬家费和额外出售比例留空按零计。",
    [
      ["move", "赴澳时间（从起始年底起月数）", null, 0, 1, 1200],
      ["saleFixed", "出售固定成本（NZD）", null, 0, 1000],
      ["relocate", "搬家及安置成本（AUD）", null, 0, 100],
      ["gap", "赴澳后无工资月数", null, 0, 1, 1200],
      ["nzRent", "奥克兰自租周租金（NZD）", null, 0, 10],
      ["auRent", "澳洲自租周租金（AUD）", null, 0, 10],
      ["nzLife", "新西兰每月非住房生活费（NZD）", null, 0, 100],
      ["auLife", "澳洲每月非住房生活费（AUD）", null, 0, 100],
    ],
  ],
  [
    "投资与收益",
    `IBKR 与 KiwiSaver／澳洲 Super 的收益率可分别调整，留空时 IBKR 采用历史参考，退休金跟随 IBKR。参考标普500历史复合年化 ${sp500HistoricalReturn.toFixed(1)}%（1928年初至2025年底，共98年；NYU Stern 数据：100美元增至1,157,599.0美元，含股息再投资，税前、美元名义收益，不代表未来保证收益）。长期通胀默认2%（可改）；用于实际购买力、生活费增长及通胀指数化。澳洲工作阶段生活费增长另加0.5个百分点，工资、租金和其他持房成本增长假设不变。澳洲路径定投买入并持有，不自动换仓或卖股补工作期缺口。购房资金先从新西兰卖房回款留出，不够则不买。财务自由先用股息及已解锁退休金，缺口才卖股；总回报已含股息。财务自由路径在60岁且已退休后才首次转入澳洲退休收入账户（默认起始年龄30，可改），免税转入上限以2026年 A$210万按 CPI 估算，超额留积累账户按15%计股息税。法定最低养老金按月领，缺口再从解锁的Super取；积累账户必要卖出按长期利得估算税。默认抵澳第48个月结束临时居民待遇（满4年即获批的最早情景，并非法律上的自动入籍）；新西兰 FIF 不变。`,
    [
      ["return", "IBKR 税前年化总回报（含股息，%）", null, -95, 0.01, 100],
      ["dividendYield", "IBKR 税前股息率 (%)", null, 0, 0.1, 30],
      ["inflation", "长期年通胀率 (%)", null, -5, 0.1, 20],
    ],
  ],
  [
    "新西兰 · KiwiSaver",
    "奖金固定100%计入供款基数；赴澳默认转入澳洲 Super，PIR 自动判断。澳洲雇主 Super 默认按现行法定比例 12% 供款，无需手动设置。",
    [
      ["ksEmp", "本人总供款 (%)", null, 0, 0.1, 100],
      ["ksEmployer", "雇主总供款 (%)", null, 0, 0.1, 100],
    ],
  ],
  [
    "可选 · 单独调整情景",
    "卖房时间默认跟随赴澳月，退休金收益跟随 IBKR。清空单项即可恢复跟随。雇主 Super 供款按现行法定 SG 比例12%计算，不可手动修改；仍受法定 SG 基数上限约束。自动供款：雇主供款后优先使用当年 CC，再按最早到期顺序使用过去5年未用 CC（上一财年末澳洲 Super 低于 A$50万才可用；无澳洲 Super 初始余额假设历史未用）。自动保留财年应税工资至少 A$45,000，避免低税档无效供款，并保留生活现金；税后可投资现金优先进入 Super，按上一财年末余额与 bring-forward 周期自动限额（2026–27：普通 A$130,000；余额低于 A$184万可用 A$39万/3年，A$184万至197万以下可用 A$26万/2年，A$197万至210万以下 A$13万/年，A$210万起为0）。首次 KiwiSaver 转入占额度；NZ 来源本金仍锁至65岁。预支周期内不能重复取得年度额度；到期重新判断。剩余现金留 IBKR，不主动卖出已有持仓或将卖房本金强制转入。未模拟供款年龄限制或未公布税表。初始澳洲 Super 非零时保守假定无已知历史额度。",
    [
      ["sellNZ", "B 路线卖房时间（从起始年底起月数）", null, 0, 1, 1200],
      ["sellAU", "C、D 卖奥克兰房时间（从起始年底起月数）", null, 0, 1, 1200],
      ["salePct", "额外出售成本 (% 房价)", null, 0, 0.1, 100],
      ["pensionReturn", "KiwiSaver / 澳洲 Super 税前年化总回报（含股息，%）", null, -95, 0.01, 100],
      ["superDividendYield", "澳洲 Super 税前股息率 (%)", null, 0, 0.1, 30],
    ],
  ],

];

export const retirementFields = [
  ["fiRoute","基础路线",2,0,1,3],
  ["fiWorkYears","计划辞职年份（1月）",10,0,1,100],
  ["fiYears","辞职后模拟年限（年）",30,1,1,100],
  ["fiLife","辞职后每月开支（NZD 等值）",null,0,100],
];

const integerFields = new Set([
  "years", "currentAge",
  "chinaSellYear",
  "auCitizenshipMonths",
  "start",
  "fiWorkYears","fiYears","fiRoute",
  "freq",
  "sellNZ",
  "sellAU",
  "move",
  "gap",
  "investmentTax", "officialTax", "hospitalCover", "aptWait", "aptFreq",
]);

// Legacy FX fields are never editable.
const rateFields=[
["fx", "1 AUD = NZD（自动 / 备用）", null, 0.01, 0.001],
["rmbfx", "1 NZD = RMB（自动 / 备用）", null, 0.01, 0.01],
["usdfx", "1 NZD = USD（自动 / 备用）", null, 0.001, 0.001],
];
// Fixed AUD housing estimates; ignore legacy overrides.
export const automaticParameters=Object.freeze({
 aptPrice:390000,aptWait:0,aptDeposit:100,aptRate:0,aptFreq:12,aptPay:0,
 aptFees:2500,aptDutyOverride:-1,aptOC:2000,aptHolding:3000,aptGrowth:0,
 auCitizenshipMonths:defaultAuCitizenshipMonths,nzBonusBasis:100,
 investmentTax:1,officialTax:1,hospitalCover:0,
 auEmployer:12,auLowTax:15,auMedicare:2,auMLS:0,auContribTax:15,auCap:32500,
 auDivThreshold:250000,auDivRate:15,auTaxIndex:0,
});
// Hidden legacy backup schema.
const automaticFields=Object.entries(automaticParameters).map(([key,value])=>
 [key,key,value,key==="aptDutyOverride"?-1:0,1]);
const legacyCosts=["rates","insurance","repair"];
const legacyFields=legacyCosts.map(k=>[k,k,null,0,100]);
const automaticKeys=new Set(Object.keys(automaticParameters));
const fields = Object.fromEntries(
  groups.flatMap(([, , definitions]) =>
    definitions.map((field) => [field[0], field]),
  ).concat(legacyFields.map(field=>[field[0],field]),automaticFields.map(field=>[field[0],field]),rateFields.map(field=>[field[0],field]),retirementFields.map(field=>[field[0],field])),
);
export const defaults = Object.fromEntries(
  Object.values(fields).map(([key, , value]) => [key, automaticKeys.has(key)?automaticParameters[key]:value]),
);

// Calendar-year presentation only. The saved model retains the existing
// work-years value so old databases/backups and all calculation rules remain compatible.
export function retirementYearBounds(p){
 const first=(validValue("start",p.start)?p.start:defaults.start)+1;
 return {min:first,max:first+100};
}
export function retirementCalendarYear(p){
 return retirementYearBounds(p).min+(validValue("fiWorkYears",p.fiWorkYears)?p.fiWorkYears:defaults.fiWorkYears);
}
export function retirementWorkYears(text,p){
 if(!/^\d{4}$/.test(String(text)))return NaN;
 const n=Number(text)-retirementYearBounds(p).min;
 return validValue("fiWorkYears",n)?n:NaN;
}
export function calculationReadiness(parameters,{retirement=false}={}){
 const active=groups.flatMap(([, ,defs])=>defs.map(d=>d[0])).concat(rateFields.map(d=>d[0]));
 if(retirement)active.push(...retirementFields.map(d=>d[0]));
 const effective={...parameters,...automaticParameters,...roundedFx(parameters)};
 const fallback={
   cash:0,ks:0,ausuper:0,bonus:0,other:0,gift:0,rentIn:0,relocate:0,salePct:0,
   chinaAsset:0,chinaSellYear:0,return:sp500HistoricalReturn,inflation:annualInflation,
   currentAge:defaultCurrentAge,
   superDividendYield:parameters.dividendYield,pensionReturn:parameters.return??sp500HistoricalReturn,sellNZ:parameters.move,sellAU:parameters.move,
 };
 for(const [key,value] of Object.entries(fallback))effective[key]??=value;
 const inactive=[];
 if(effective.loan===0)inactive.push("rate","pay","freq");
 if(!effective.chinaAsset)inactive.push("chinaSellYear");
 for(const key of inactive)effective[key]=key==="freq"?12:0;
 if(effective.holdingCost==null&&legacyCosts.every(k=>validValue(k,parameters[k])))
   effective.holdingCost=legacyCosts.reduce((total,k)=>total+parameters[k],0);
 const manual=active.filter(k=>{
   if(k==="fiLife"&&effective.fiLife==null)return false;
   if(k==="superDividendYield"&&effective[k]==null)return false;
   if((k==="sellNZ"||k==="sellAU")&&effective[k]==null&&parameters.move==null)return false;
   return true;
 });
 const missing=manual.filter(k=>!validValue(k,effective[k]));
 return {ready:missing.length===0,missing,inactive,parameters:effective};
}
export function validValue(key, value) {
  if (!Object.hasOwn(fields, key)) return false;
  const [, , , min, , max = 1e12] = fields[key];
  return (
    Number.isFinite(value) &&
    value >= min &&
    value <= max &&
    (!integerFields.has(key) || Number.isInteger(value))
  );
}


/** Monetary input presentation. Persistent parameters retain their historical native units.
 * No assumed exchange rate: a missing cross-rate prevents editing that field. */
export const monetaryInputs=Object.freeze({
  stock:"NZD",cash:"NZD",ks:"NZD",home:"NZD",loan:"NZD",base:"NZD",bonus:"NZD",other:"NZD",
  holdingCost:"NZD",pay:"NZD",rentIn:"NZD",rates:"NZD",insurance:"NZD",repair:"NZD",saleFixed:"NZD",nzRent:"NZD",nzLife:"NZD",fiLife:"NZD",
  ausuper:"AUD",relocate:"AUD",auRent:"AUD",auLife:"AUD",aptPrice:"AUD",aptPay:"AUD",aptFees:"AUD",
  aptDutyOverride:"AUD",aptOC:"AUD",aptHolding:"AUD",auCap:"AUD",auDivThreshold:"AUD",
  chinaAsset:"RMB",gift:"RMB"
});
export function inputMoneyFactor(key,p,cur) {
  const native=monetaryInputs[key];
  if(!native)return 1;
  const rates={NZD:1,AUD:validValue("fx",p.fx)?1/p.fx:null,RMB:validValue("rmbfx",p.rmbfx)?p.rmbfx:null,USD:validValue("usdfx",p.usdfx)?p.usdfx:null};
  const factor=cur===native?1:rates[cur]&&rates[native]?rates[cur]/rates[native]:null;
  return factor===null?null:factor/(key==="chinaAsset"?10000:1);
}
const inputFormat=new Intl.NumberFormat("en-NZ",{useGrouping:false,maximumFractionDigits:1});
export const oneDecimal=value=>inputFormat.format(Object.is(value,-0)?0:value);
export function displayInputValue(key,value,p,cur) {
  const anchor=p.fxAnchor;
  if(value!=null&&value!==-1&&anchor?.currency===cur&&Number.isFinite(anchor.values?.[key]))return oneDecimal(anchor.values[key]);
  if(value==null)return "";
  if(key==="aptDutyOverride"&&value===-1)return "-1";
  const factor=inputMoneyFactor(key,p,cur);
  if(factor===null)return "";
  // Formatting preserves stored precision.
  return oneDecimal(value*factor);
}
export function parseInputValue(key,text,p,cur) {
  if(text==="")return null;
  // Signed percentage fields use a text keyboard so mobile users can type a minus.
  // Reject incomplete/invalid drafts rather than coercing them to zero.
  if(fields[key]?.[3]<0&&!monetaryInputs[key]&&!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(text))return NaN;
  const value=Number(text);
  if(text===displayInputValue(key,p[key],p,cur))return p[key];
  if(!monetaryInputs[key])return value;
  const factor=inputMoneyFactor(key,p,cur);
  if(factor===null)return NaN;
  if(key==="aptDutyOverride"&&value<0)return value===-1?-1:NaN;
  // Keep precision at statutory boundaries.
  const converted=Number((value/factor).toPrecision(15));
  const [,,,min,,max=1e12]=fields[key];
  if(Math.abs(converted-min)<=1e-10*Math.max(1,Math.abs(min)))return min;
  if(Math.abs(converted-max)<=1e-14*Math.max(1,Math.abs(max)))return max;
  return converted;
}
export function refreshMoneyInput(input,key,p,cur) {
  const native=monetaryInputs[key];
  if(!native)return;
  const label=input.closest("label");
  const unit=key==="chinaAsset"?"万 "+cur:cur;
  const title=fields[key][1].replace(/万 RMB|NZD 等值|NZD|AUD|RMB/g,unit);
  label.querySelector(".field-label").textContent=title;
  const factor=inputMoneyFactor(key,p,cur);
  const [,,,min,,max=1e12]=fields[key];
  input.disabled=factor===null;
  input.min=String(key==="aptDutyOverride"?-1:factor===null?0:min*factor);
  input.max=String(factor===null?max:max*factor);
  input.step="any";
  input.value=displayInputValue(key,p[key],p,cur);
  input.removeAttribute("aria-invalid");
  const hint=label.querySelector(".money-input-help");
  if(hint){
    const value=p[key];
    hint.textContent=factor===null?"等待有效汇率；请联网关闭并重新打开网页，或导入含汇率的旧备份。原有金额仍保留。":
      key==="aptDutyOverride"&&value===-1?"−1 = 自动采用维州印花税税表，不参与换算。":
      key==="fiLife"?"不含住房，按起始年底购买力；留空跟随所在国生活费。":"";
    hint.hidden=!hint.textContent;
  }
}

export function mergeParameters(input, previous, { strict = false } = {}) {
  if(input && input.fiWorkYears==null && Number.isInteger(input.fiYear) && input.fiYear>0) input={...input,fiWorkYears:Math.min(100,Math.max(0,input.fiYear-(input.start??previous.start)-1))};
  const valid = Object.entries(input ?? {}).map(([key,value])=>[key,fxRateKeys.includes(key)&&Number.isFinite(value)?roundFxRate(value):value]).filter(([key, value]) => {
    if (!Object.hasOwn(fields, key) || automaticKeys.has(key)) return false;
    if (value === null || validValue(key, value)) return true;
    if (strict) throw new Error("Invalid parameter: " + key);
    return false;
  });
  if (strict && !valid.length) throw new Error("No known parameters");
  const merged={ ...previous, ...Object.fromEntries(valid), ...automaticParameters };
  delete merged.fiYear;
  for(const key of ["auSacrifice","auNcc","auTemporary","auAfterTax"])delete merged[key];
  for(const k of ["start","years","fiWorkYears","fiYears","fiRoute"])merged[k]??=defaults[k];
  const source=input?.fxAnchor;
  if(source&&["NZD","AUD","RMB","USD"].includes(source.currency)&&source.values&&typeof source.values==="object"){
    merged.fxAnchor={currency:source.currency,values:Object.fromEntries(Object.entries(source.values).filter(([k,v])=>monetaryInputs[k]&&!automaticKeys.has(k)&&Number.isFinite(v)&&v>=0&&merged[k]!=null&&merged[k]!==-1))};
  }else if(previous?.fxAnchor){
    const values=Object.fromEntries(Object.entries(previous.fxAnchor.values).filter(([k])=>!automaticKeys.has(k)));
    for(const key of Object.keys(input??{}))if(monetaryInputs[key])delete values[key];
    merged.fxAnchor={currency:previous.fxAnchor.currency,values};
  }
  if(merged.fxAnchor&&fxRateKeys.some(k=>Number.isFinite(input?.[k])&&input[k]!==merged[k])){
    for(const [key,value] of Object.entries(merged.fxAnchor.values)){
      const factor=inputMoneyFactor(key,merged,merged.fxAnchor.currency);
      if(factor!==null){const v=Number((value/factor).toPrecision(15));if(validValue(key,v))merged[key]=v;}
    }
  }
  return merged;
}

// Stable storage key and legacy JSON fields.
export const storageKey = "ai-time-management:wealth-calculator:parameters";
const themeKey="wealth-calculator:theme";

const frequencies = [[52,"每周"],[26,"每两周"],[12,"每月"]];
export const fieldChoices = {
  freq: frequencies,
  fiRoute:[[0,"A · 奥克兰持房自住"],[1,"B · 卖房留奥克兰租房"],[2,"C · 卖房赴澳租房"],[3,"D · 卖房赴澳买公寓"]],

};

// null year = follow the last year of the current simulation.
export const viewDefaults=Object.freeze({
  currency:"NZD",baseCurrency:"NZD",real:false,metric:"total",snapshotYear:null,cashYear:2,detailRoute:0,
  overviewYear:null,fiCurrency:"NZD",fiReal:false,theme:"wuxia"
});
const currencies=["NZD","AUD","RMB","USD"];
const choices={currency:currencies,baseCurrency:currencies,fiCurrency:currencies,metric:["total","stock","super","avgDca","debt","equity","china"],theme:["dark","wuxia"]};
const record=x=>x!==null&&typeof x==="object"&&!Array.isArray(x);
export function normalizeViews(input,parameters=defaults,previous=viewDefaults,{strict=false}={}){
  if(input!==undefined&&input!==null&&!record(input)){if(strict)throw Error("Invalid display settings");input={};}
  const merged={...viewDefaults};
  // An untouched legacy backup keeps its exact shape and cache signature.
  for(const key of [...Object.keys(viewDefaults),"monthlyTarget"]){
    const valid=x=>choices[key]?choices[key].includes(x):
      key==="monthlyTarget"?x===null||record(x)&&Object.keys(x).length===2&&currencies.includes(x.currency)&&x.amount>0&&x.amount<=1e15&&Number.isFinite(x.amount):
      key==="real"||key==="fiReal"?typeof x==="boolean":
      key==="snapshotYear"||key==="overviewYear"?x===null||Number.isInteger(x)&&x>=0&&x<=200:
      key==="cashYear"?Number.isInteger(x)&&x>=0&&x<=100:
      Number.isInteger(x)&&x>=0&&x<=3;
    if(valid(previous?.[key]))merged[key]=previous[key];
    if(Object.hasOwn(input??{},key)){
      // Retired display modes in old backups migrate without losing financial settings.
      if(key==="theme"&&["light","system","dark","wuxia"].includes(input[key]))merged[key]="wuxia";
      else if(valid(input[key]))merged[key]=input[key];
      else if(strict)throw Error("Invalid display setting: "+key);
    }
  }
  // real is the canonical global preference; fiReal is a legacy backup alias.
  const validReal=typeof input?.real==="boolean";
  if(!Object.hasOwn(input??{},"real")&&typeof input?.fiReal==="boolean")merged.real=input.fiReal;
  if(!validReal&&Object.hasOwn(input??{},"real"))merged.real=typeof previous?.real==="boolean"?previous.real:false;
  merged.fiReal=merged.real;
  // Canonical cross-page selections; main page wins conflicts in old backups.
  if(!Object.hasOwn(input??{},"currency")&&currencies.includes(input?.fiCurrency))merged.currency=input.fiCurrency;
  if(!Object.hasOwn(input??{},"snapshotYear")&&Object.hasOwn(input??{},"overviewYear")&&(input.overviewYear===null||Number.isInteger(input.overviewYear)&&input.overviewYear>=0&&input.overviewYear<=200))merged.snapshotYear=input.overviewYear;
  const years=parameters.years, horizon=(parameters.fiWorkYears??defaults.fiWorkYears)+(parameters.fiYears??defaults.fiYears);
  if(Number.isInteger(horizon)&&merged.snapshotYear!==null&&merged.snapshotYear>horizon)merged.snapshotYear=null;
  if(Number.isInteger(years)&&years>=1)merged.cashYear=Math.min(merged.cashYear,years);
  merged.theme="wuxia";
  merged.overviewYear=merged.snapshotYear;
  merged.fiCurrency=merged.currency;
  return merged;
}

export const fxCacheKey="wealth-calculator:fx-reference-v1";
export const fxEndpoint="https://api.frankfurter.dev/v2/rates?base=NZD&quotes=AUD,CNY,USD&providers=ecb";
export const fxRateKeys=["fx","rmbfx","usdfx"];
export const roundFxRate=value=>Number((value+Number.EPSILON).toFixed(2));
const roundedFx=p=>Object.fromEntries(fxRateKeys.filter(k=>Number.isFinite(p[k])).map(k=>[k,roundFxRate(p[k])]));
export function validFxQuote(q){
 return q!=null&&typeof q.date==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(q.date)&&Number.isFinite(Date.parse(q.date))&&fxRateKeys.every(k=>validValue(k,q[k])&&q[k]>0)&&Number.isFinite(q.fetchedAt);
}
export function parseFxQuote(rows,now=Date.now()){
 if(!Array.isArray(rows))throw Error("Invalid FX response");
 const rates={};
 for(const code of ["AUD","CNY","USD"]){
   const matches=rows.filter(x=>x?.base==="NZD"&&x?.quote===code);
   const row=matches[0];
   if(matches.length!==1||!row||!Number.isFinite(row.rate)||row.rate<=0)throw Error("Missing FX rate "+code);
   rates[code]=row;
 }
 if(new Set(Object.values(rates).map(x=>x.date)).size!==1)throw Error("Inconsistent quote dates");
 const quote={date:rates.AUD.date,fx:roundFxRate(1/rates.AUD.rate),rmbfx:roundFxRate(rates.CNY.rate),usdfx:roundFxRate(rates.USD.rate),fetchedAt:now};
 if(!validFxQuote(quote))throw Error("Invalid FX quote");
 return quote;
}
export function readFxCache(){
 try{const raw=JSON.parse(localStorage.getItem(fxCacheKey));if(!validFxQuote(raw))return null;const quote={...raw,...roundedFx(raw)};return validFxQuote(quote)?quote:null;}catch{return null;}
}
// Anchors use input units; missing FX defers repricing.
export function anchorParameters(p,base){
 const values=p.fxAnchor?.currency===base?Object.fromEntries(Object.entries(p.fxAnchor.values).filter(([k])=>!automaticKeys.has(k))):{};
 for(const key of Object.keys(monetaryInputs)){
   if(automaticKeys.has(key)||p[key]==null||p[key]===-1){delete values[key];continue;}
   if(Number.isFinite(values[key]))continue;
   const f=inputMoneyFactor(key,p,base);
   if(f!==null)values[key]=Number((p[key]*f).toPrecision(15));
 }
 return {...p,fxAnchor:{currency:base,values}};
}
export function applyFxQuote(p,base,quote){
 if(!validFxQuote(quote))return p;
 quote={...quote,...roundedFx(quote)};
 if(!validFxQuote(quote))return p;
 const anchored=anchorParameters(p,base);
 const next={...anchored,fx:quote.fx,rmbfx:quote.rmbfx,usdfx:quote.usdfx};
 for(const [key,value] of Object.entries(anchored.fxAnchor.values)){
   const f=inputMoneyFactor(key,next,base);
   const v=f===null?NaN:Number((value/f).toPrecision(15));
   if(!validValue(key,v))throw Error("FX conversion outside allowed range: "+key);
   next[key]=v;
 }
 return anchorParameters(next,base);
}
export function recordMoneyEdit(p,key,value,text,cur,base){
 if(key==="holdingCost"){
   if(p.fxAnchor)p.fxAnchor={...p.fxAnchor,values:{...p.fxAnchor.values}};
   for(const cost of legacyCosts){p[cost]=null;if(p.fxAnchor)delete p.fxAnchor.values[cost];}
 }
 const previous=p[key];
 p[key]=value;
 if(!monetaryInputs[key])return;
 if(previous===value&&p.fxAnchor?.currency===base&&Number.isFinite(p.fxAnchor.values?.[key]))return;
 if(p.fxAnchor?.currency!==base)p.fxAnchor=anchorParameters(p,base).fxAnchor;
 const values={...p.fxAnchor.values};
 delete values[key];
 if(value!=null&&value!==-1){
   const f=inputMoneyFactor(key,p,base);
   if(f!==null)values[key]=cur===base?Number(text):Number((value*f).toPrecision(15));
 }
 p.fxAnchor={currency:base,values};
}
export function reconcileFxSettings(s,quote=readFxCache()){
 if(!quote)return s;
 try{
   return {...s,parameters:applyFxQuote(s.parameters,s.views.baseCurrency,quote),baseline:s.baseline?applyFxQuote(s.baseline,s.baselineViews?.baseCurrency??s.views.baseCurrency,quote):null};
 }catch{return s;}
}
export function setBaseCurrency(s,base){
 if(!currencies.includes(base)||base===s.views.baseCurrency)return s;
 // Keep the exact entered numbers; changing the input unit reinterprets them.
 // Retain pending anchors when a cross-rate is missing, for the next valid quote.
 const prior=anchorParameters(s.parameters,s.views.baseCurrency);
 const values={...prior.fxAnchor.values};
 const parameters={...prior,fxAnchor:{currency:base,values}};
 for(const [key,value] of Object.entries(values)){
   const factor=inputMoneyFactor(key,parameters,base);
   if(factor===null)continue;
   const converted=Number((value/factor).toPrecision(15));
   if(!validValue(key,converted))throw Error("Currency change outside allowed range: "+key);
   parameters[key]=converted;
 }
 return {...s,parameters:anchorParameters(parameters,base),views:normalizeViews({baseCurrency:base},parameters,s.views)};
}

export function loadSettings(){
  try{
    const saved=JSON.parse(localStorage.getItem(storageKey));
    const baseline=saved?.baseline?mergeParameters(saved.baseline,defaults):null;
    const parameters=mergeParameters(saved?.parameters??saved,baseline??defaults);
    const theme=localStorage.getItem(themeKey);
    const views=normalizeViews(saved?.views??{theme},parameters);
    const baselineViews=baseline?normalizeViews(saved?.baselineViews,baseline):null;
    return reconcileFxSettings({parameters,baseline,views,baselineViews});
  }catch{logDiagnostic("storage-read");return {parameters:{...defaults},baseline:null,views:{...viewDefaults},baselineViews:null};}
}
export function serializeSettings(settings){
  const parameters=mergeParameters(settings.parameters,defaults);
  const baseline=settings.baseline?mergeParameters(settings.baseline,defaults):null;
  return {kind:"wealth-calculator-backup",version:2,parameters,baseline,
    views:normalizeViews(settings.views,parameters),baselineViews:baseline?normalizeViews(settings.baselineViews,baseline):null};
}
export function storeSettings(settings){
  try{
    const backup=serializeSettings(settings),json=JSON.stringify(backup);
    if(localStorage.getItem(storageKey)!==json)localStorage.setItem(storageKey,json);
    if(localStorage.getItem(themeKey)!==backup.views.theme)localStorage.setItem(themeKey,backup.views.theme);
    if(typeof window!=="undefined")window.dispatchEvent(new CustomEvent("wealth-settings-changed"));
    return true;
  }catch{logDiagnostic("storage-write");return false;}
}
export function importSettings(input,current){
  if(!record(input))throw Error("Invalid JSON settings");
  if(input.kind==="wealth-calculator-backup"&&input.version!==2)throw Error("Unsupported backup version");
  // Accept full backup, legacy storage envelope, and old flat parameter JSON.
  if(Object.hasOwn(input,"parameters")){
    if(!record(input.parameters))throw Error("Invalid parameters");
    const parameters=mergeParameters(input.parameters,defaults,{strict:true});
    if(input.baseline!=null&&!record(input.baseline))throw Error("Invalid baseline");
    const baseline=record(input.baseline)?mergeParameters(input.baseline,defaults,{strict:true}):null;
    const views=normalizeViews(input.views,parameters,viewDefaults,{strict:true});
    const baselineViews=baseline?normalizeViews(input.baselineViews,baseline,viewDefaults,{strict:true}):null;
    return reconcileFxSettings({parameters,baseline,views,baselineViews});
  }
  if(input.kind==="wealth-calculator-backup")throw Error("Missing parameters");
  const isBaseline=input.kind==="personal-defaults";
  const parameters=mergeParameters(input,isBaseline?defaults:current.parameters,{strict:true});
  const views=normalizeViews(input.views,parameters,current.views,{strict:true});
  const baseline=isBaseline?{...parameters}:current.baseline;
  const baselineViews=isBaseline?{...views}:current.baselineViews??(baseline?normalizeViews(undefined,baseline):null);
  return reconcileFxSettings({parameters,baseline,views,baselineViews});
}
