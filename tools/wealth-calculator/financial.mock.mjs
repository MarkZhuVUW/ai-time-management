import {defaults} from "./site/parameters.mjs";
// Deliberately independent, fictional cases; not derived from any account, user
// backup, salary, property, holdings, or other personal financial inputs.
export const fictional=Object.freeze({
 ...defaults,start:2025,years:7,currentAge:37,
 stock:41000,cash:7300,ks:17500,ausuper:0,home:445000,loan:163000,
 base:83200,bonus:3700,other:240,auuplift:17,gift:0,
 rate:4.4,pay:880,freq:26,housegrowth:1.7,rentIn:125,holdingCost:4800,
 move:8,sellNZ:5,sellAU:11,saleFixed:9200,salePct:1.3,relocate:4600,gap:2,
 nzRent:280,auRent:370,nzLife:1650,auLife:1840,
 return:7.4,dividendYield:1.2,pensionReturn:6.8,superDividendYield:2.6,
 ksEmp:4,ksEmployer:4,fx:1.23,rmbfx:4.7,usdfx:.57,
 fiRoute:2,fiWorkYears:3,fiYears:7,fiLife:2100,
});
export const simple=Object.freeze({...fictional,years:3,stock:0,cash:0,ks:0,ausuper:0,home:0,loan:0,
 base:0,bonus:0,other:0,gift:0,rentIn:0,holdingCost:0,rate:0,pay:0,
 nzRent:0,auRent:0,nzLife:0,auLife:0,saleFixed:0,salePct:0,relocate:0,
 move:0,sellNZ:0,sellAU:0,gap:0,return:0,pensionReturn:0,dividendYield:0,superDividendYield:0,
 chinaAsset:0,chinaSellYear:0,fiWorkYears:0,fiLife:0,
});
export const scenarios=[
 ["all zero / no funding",{...simple,fiYears:2}],
 ["small balance, no income, retirement at 64",{...simple,currentAge:64,stock:2500,ks:11100,fiLife:720,fiYears:3}],
 ["high income and large employer base",{base:285000,bonus:42000,home:735000,loan:0,stock:260000,ausuper:90000,ks:58000,move:0,sellAU:0,fiWorkYears:5}],
 ["negative equity, zero mortgage payments",{home:185000,loan:234000,pay:0,rate:7.3,base:0,bonus:0,cash:0,stock:2400}],
 ["interest-only payment and delayed sale",{home:680000,loan:210000,rate:6,pay:1050,freq:12,move:4,sellAU:17,sellNZ:8}],
 ["sell before migration, jobless gap",{stock:24000,home:880000,loan:125000,move:20,sellAU:3,gap:12,years:5,fiWorkYears:1}],
 ["migrate before sale",{move:0,sellAU:18,gap:5,fiWorkYears:1,years:4}],
 ["sell or move beyond horizon",{move:1200,sellNZ:1200,sellAU:1200,years:1,fiWorkYears:0,fiYears:1}],
 ["minus 95% equities and home decline",{return:-95,pensionReturn:-45,housegrowth:-30,dividendYield:0,superDividendYield:0,years:2,fiYears:2}],
 ["strong returns, high dividend setting, FX variation",{return:32,pensionReturn:19,dividendYield:8,superDividendYield:5,fx:.83,usdfx:.71,rmbfx:5.6,years:12}],
 ["zero investment returns, very low salary",{return:0,pensionReturn:0,dividendYield:0,superDividendYield:0,base:18000,bonus:0,fiWorkYears:2}],
 ["Chinese property settlement after retirement",{chinaAsset:830000,chinaSellYear:3,home:0,loan:0,fiWorkYears:1,fiYears:6,years:5}],
 ["large retirement accounts including transfer above NCC",{ks:700000,ausuper:2350000,move:0,sellAU:0,currentAge:59,fiWorkYears:0,fiYears:8,years:6}],
 ["age 95, annual pension minimum and depleted liquid portfolio",{currentAge:95,stock:10000,ks:38000,ausuper:880000,fiWorkYears:0,fiYears:6,fiLife:3000,years:3}],
 ["long horizon and pension return inheritance",{years:50,fiWorkYears:7,fiYears:50,pensionReturn:null,superDividendYield:null,housegrowth:-1.2}],
 ["full supported planning horizon and falling wages relative to NZ",{years:100,fiWorkYears:12,fiYears:100,auuplift:-55,return:2.1,pensionReturn:1.4,housegrowth:0}],
 ["family gift ends after 20 years and no recurring salary",{...simple,years:23,fiYears:23,gift:38400,fiLife:900}],
 ["lost principal in transferred NZ savings",{...simple,currentAge:60,ks:36000,ausuper:4300,pensionReturn:-55,fiYears:6,fiLife:1300}],
 ["weekly repayments, no dividends, high currency variation",{freq:52,pay:410,rate:8.15,fx:2.17,usdfx:.32,rmbfx:6.41,return:0,dividendYield:0,superDividendYield:0,years:8}],
 ["high but finite asset stress",{stock:1e9,home:910000,loan:350000,base:375000,years:15,return:35,pensionReturn:27,fiWorkYears:0,fiYears:15}],
];
