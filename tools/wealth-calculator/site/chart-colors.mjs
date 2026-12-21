// Diverging scale for signed sensitivity matrices only. Values are unchanged.
// Each ramp runs from small to large. Both ends clear 3:1 against their theme's surface.
const neutral = "#767676";
const ramps = [
  [[234,87,94], [93,4,22], [255,209,206], [208,51,64]],
  [[29,155,90], [0,47,26], [183,249,202], [0,127,75]],
];

function shade(positive, depth) {
  const [light, dark, nightLight, nightDark] = ramps[Number(positive)];
  const mix = (a,b) => "#" + a.map((channel,i) =>
    Math.round(channel+(b[i]-channel)*depth).toString(16).padStart(2,"0")).join("");
  return `light-dark(${mix(light,dark)},${mix(nightLight,nightDark)})`;
}

// Equal amounts share a shade. Use distinct ranks so a large outlier cannot wash out
// the remaining categories. Zero is neutral and takes no space on either ramp.
export function amountScale(values) {
  const colors = new Map([[0,neutral]]);
  for (const sign of [-1,1]) {
    const sorted = [...new Set(values.filter(v => v*sign>0))].sort((a,b) => (a-b)*sign);
    sorted.forEach((v,i) => colors.set(v, shade(sign>0, sorted.length===1 ? .75 : i/(sorted.length-1))));
  }
  return value => colors.get(value);
}


// Categorical colours never change with year, magnitude, rank, sign or selection.
// A darker ink on light surfaces and a brighter ink on dark surfaces meet 3:1.
const palette = [
 ["#2458B8","#80B4FF"], // blue
 ["#A75504","#FFB45B"], // amber
 ["#007F79","#5BDAC8"], // teal
 ["#7243BA","#BD9BFF"], // violet
 ["#287A3E","#7EDB8F"], // green
 ["#AD3156","#FF8FAE"], // rose
 ["#52657B","#A6B8D0"], // slate
 ["#B22B2D","#FF8B86"], // red
 ["#00779B","#79D6F3"], // cyan
 ["#707817","#C8D771"], // olive
 ["#9D5C27","#E4AD80"], // ochre
 ["#B14612","#FFA178"], // orange
 ["#844184","#E6A0E3"], // plum
 ["#526389","#B2AFFF"], // periwinkle
 ["#016D49","#60D7A0"], // jade
 ["#705627","#E2CA8C"], // sand
];
const category = [
 [["A","IBKR","IBKR / 股票","IBKR 定投","股票投资税（FIF / CGT / 股息）","净资产"],0],
 [["B","当地房产","房贷还款","AU Super 供款税"],1],
 [["C","KiwiSaver","NZ 退休金投资税","可动用金融资产","可动用资产"],2],
 [["D","AU Super","AU Super 投资税"],3],
 [["税前工资","税后供款"],4],
 [["中国资产","生活及一次性支出","Division 293"],5],
 [["购房预留现金","未融资缺口（非收入）","净投资合计"],6],
 [["税费","工资税及 ACC","投资税","未融资缺口"],7],
 [["房租收入"],8],
 [["其他收入"],9],
 [["Division 296"],10],
 [["房租及持房成本"],11],
 [["回补缺口"],12],
 [["IBKR 提款"],13],
 [["雇主退休金供款"],14],
 [["税费退回"],15],
];
const indices = new Map(category.flatMap(([names,index])=>names.map(name=>[name,index])));
export function seriesColor(name,index=0) {
 const [light,dark]=palette[indices.get(name)??index%palette.length];
 return `light-dark(${light},${dark})`;
}
export function plotColors(sets) {
 const colors=sets.map((s,i)=>seriesColor(s.name,i));
 return sets[0].values.map(()=>colors);
}
// For a waterfall or tornado, length encodes size; hue encodes only direction.
export const signedColor=value=>value===0?neutral:seriesColor(value>0?"税前工资":"投资税");
