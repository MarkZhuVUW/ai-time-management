// Signed display amounts only. The ledger and the values read out by the plots stay unchanged.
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

// Composition charts compare parts at one date. Trends compare every plotted date.
export function plotColors(sets, composition=false) {
  const rows = sets[0].values.map((_,i) => sets.map(s => s.values[i]*(s.direction??1)));
  const scale = composition ? null : amountScale(rows.flat());
  return rows.map(row => row.map(scale ?? amountScale(row)));
}

// User-space coordinates also work for a horizontal line and irregular sample spacing.
export function gradients(name, colors, x, sets) {
  const key = "shade-" + name.replace(/[^\p{L}\d]/gu,"");
  const last = colors.length-1, span=x(last)-x(0);
  const defs = colors[0].map((_,j) => {
    const offset = i => span ? (x(i)-x(0))/span : 0;
    const values = sets[j].values;
    const stops = colors.map((row,i) => {
      const start=values[i-1], end=values[i];
      // Change hue where the segment actually crosses zero, even on a steep loss.
      const zero = start*end<0
        ? `<stop data-zero="" offset="${offset(i-1)+(offset(i)-offset(i-1))*start/(start-end)}" stop-color="${neutral}"/>`
        : "";
      return zero+`<stop offset="${offset(i)}" stop-color="${row[j]}"/>`;
    }).join("");
    return `<linearGradient id="${key}-${j}" gradientUnits="userSpaceOnUse" x1="${x(0)}" x2="${x(0)+(span||1)}">${stops}</linearGradient>`;
  });
  return {defs:"<defs>"+defs.join("")+"</defs>", paint:j => `url(#${key}-${j})`};
}
