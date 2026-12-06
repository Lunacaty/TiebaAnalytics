import React from 'react';
import type { ActiveThemeId } from './registry';

interface ThemeStageProps {
  theme: ActiveThemeId;
}

/**
 * Helper: renders a lush double-layered 6-petal jasmine blossom with green calyx
 * anchored strictly at (cx, cy) so it aligns seamlessly with branch tips.
 */
function jasmineBlossom(cx: number, cy: number, scale = 1, rot = 0): string {
  const outer = [0, 60, 120, 180, 240, 300]
    .map(
      (a) =>
        `<path d="M0,0 C-9,-9 -11,-24 0,-34 C11,-24 9,-9 0,0 Z" fill="url(#jasPetal)" stroke="#84c4a2" stroke-width="1.15" transform="rotate(${a})"/>`,
    )
    .join('');
  const inner = [30, 90, 150, 210, 270, 330]
    .map(
      (a) =>
        `<path d="M0,0 C-5.5,-6 -6.5,-15 0,-21 C6.5,-15 5.5,-6 0,0 Z" fill="#ffffff" stroke="#a6d8bc" stroke-width="0.9" transform="rotate(${a})"/>`,
    )
    .join('');
  const calyx = [15, 87, 159, 231, 303]
    .map((a) => `<path d="M0,0 C-2.2,-5 -1.8,-11 0,-15 C1.8,-11 2.2,-5 0,0 Z" fill="#3b8f66" opacity="0.72" transform="rotate(${a})"/>`)
    .join('');
  return `<g transform="translate(${cx},${cy}) rotate(${rot}) scale(${scale})">
    ${calyx}
    ${outer}
    ${inner}
    <circle cx="0" cy="0" r="6.4" fill="#f3e696" stroke="#c8bc62" stroke-width="0.9"/>
    <circle cx="-1.8" cy="-1.6" r="1.4" fill="#fffbe0"/>
    <circle cx="2.1" cy="1.2" r="1.2" fill="#d9c660"/>
    <circle cx="0.6" cy="-2.2" r="1.1" fill="#d9c660"/>
  </g>`;
}

/**
 * Helper: renders a pointed white-green jasmine bud anchored at (cx, cy).
 */
function jasmineBud(cx: number, cy: number, rot = 0, scale = 1): string {
  return `<g transform="translate(${cx},${cy}) rotate(${rot}) scale(${scale})">
    <path d="M0,0 C-6,-8 -5,-22 0,-30 C5,-22 6,-8 0,0 Z" fill="#ffffff" stroke="#8bc8a7" stroke-width="1.2"/>
    <path d="M0,0 C-4,-4 -5,-10 -2,-14 C-1,-8 1,-8 2,-14 C5,-10 4,-4 0,0 Z" fill="#3a8c64"/>
  </g>`;
}

/**
 * Helper: renders a single 4-petal hydrangea floret centered at (x, y).
 */
function hydrangeaFloret(x: number, y: number, r: number, rot: number, fill: string, stroke: string): string {
  const petals = [0, 90, 180, 270]
    .map(
      (a) =>
        `<path d="M0,0 C${(-r * 0.62).toFixed(1)},${(-r * 0.25).toFixed(1)} ${(-r * 0.72).toFixed(1)},${(-r * 1.12).toFixed(1)} 0,${(-r * 1.18).toFixed(1)} C${(r * 0.72).toFixed(1)},${(-r * 1.12).toFixed(1)} ${(r * 0.62).toFixed(1)},${(-r * 0.25).toFixed(1)} 0,0 Z" fill="${fill}" stroke="${stroke}" stroke-width="0.95" transform="rotate(${a})"/>`,
    )
    .join('');
  return `<g transform="translate(${x.toFixed(1)},${y.toFixed(1)}) rotate(${rot})">
    ${petals}
    <circle cx="0" cy="0" r="${(r * 0.22).toFixed(1)}" fill="#fefcf4" stroke="${stroke}" stroke-width="0.6"/>
  </g>`;
}

/**
 * Helper: builds an authentic multi-floret hydrangea flower dome (绣球花团)
 * using phyllotaxis-inspired rings of 4-petal florets in layered blue/periwinkle/white tones.
 */
function hydrangeaCluster(cx: number, cy: number, radius: number, phase = 0): string {
  const palette: Array<[string, string]> = [
    ['#d7ebff', '#7cb2eb'],
    ['#a8d1fc', '#5c96db'],
    ['#86bbf5', '#4c82c9'],
    ['#b7c9fa', '#6e84cc'],
    ['#eef6ff', '#8dbef2'],
    ['#9ac4f7', '#558cd1'],
  ];
  const florets: string[] = [];
  for (let i = 0; i < 12; i++) {
    const ang = ((i / 12) * Math.PI * 2) + phase;
    const dist = radius * (0.72 + (i % 2) * 0.11);
    const fx = cx + Math.cos(ang) * dist;
    const fy = cy + Math.sin(ang) * dist;
    const [fill, stroke] = palette[(i + Math.round(phase * 10)) % palette.length];
    florets.push(hydrangeaFloret(fx, fy, radius * 0.21, (i * 31 + 14) % 90, fill, stroke));
  }
  for (let i = 0; i < 8; i++) {
    const ang = ((i / 8) * Math.PI * 2) + phase + 0.35;
    const dist = radius * 0.42;
    const fx = cx + Math.cos(ang) * dist;
    const fy = cy + Math.sin(ang) * dist;
    const [fill, stroke] = palette[(i + 2) % palette.length];
    florets.push(hydrangeaFloret(fx, fy, radius * 0.23, (i * 43 + 22) % 90, fill, stroke));
  }
  const crownOffsets: Array<[number, number, number, number]> = [
    [-radius * 0.14, -radius * 0.10, 0, 0],
    [radius * 0.15, -radius * 0.04, 28, 4],
    [0, radius * 0.14, 52, 1],
  ];
  for (const [dx, dy, rot, idx] of crownOffsets) {
    const [fill, stroke] = palette[idx];
    florets.push(hydrangeaFloret(cx + dx, cy + dy, radius * 0.24, rot, fill, stroke));
  }
  return `<g>
    <circle cx="${cx}" cy="${cy}" r="${(radius * 0.94).toFixed(1)}" fill="url(#hydCore)" opacity="0.62"/>
    ${florets.join('')}
  </g>`;
}

/**
 * Helper: renders a 6-pointed crystal snowflake for snow-night (negative delay for continuous flow).
 */
function crystalSnowflake(cx: number, cy: number, r: number, dur: number, delay: number): string {
  const arms = [0, 60, 120]
    .map(
      (a) =>
        `<g transform="rotate(${a})">
          <line x1="0" y1="${-r}" x2="0" y2="${r}"/>
          <polyline points="${(-r * 0.34).toFixed(1)},${(-r * 0.62).toFixed(1)} 0,${(-r * 0.42).toFixed(1)} ${(r * 0.34).toFixed(1)},${(-r * 0.62).toFixed(1)}" fill="none"/>
          <polyline points="${(-r * 0.34).toFixed(1)},${(r * 0.62).toFixed(1)} 0,${(r * 0.42).toFixed(1)} ${(r * 0.34).toFixed(1)},${(r * 0.62).toFixed(1)}" fill="none"/>
        </g>`,
    )
    .join('');
  return `<g transform="translate(${cx},${cy})"><g stroke="#e8f4ff" stroke-width="1.25" stroke-linecap="round" style="animation:snowFall ${dur}s linear -${delay}s infinite">${arms}</g></g>`;
}

/**
 * Helper: crisp 4-point anime sparkle star.
 */
function fourPointStar(cx: number, cy: number, r: number, fill: string, dur: number, delay: number): string {
  const s = (r * 0.24).toFixed(1);
  return `<g transform="translate(${cx},${cy})"><path d="M0,${-r} Q${s},${-s} ${r},0 Q${s},${s} 0,${r} Q${-s},${s} ${-r},0 Q${-s},${-s} 0,${-r} Z" fill="${fill}" style="animation:starTwinkle ${dur}s ease-in-out -${delay}s infinite"/></g>`;
}

/**
 * Helper: 8-bit pixel cloud built from crisp rectangles.
 */
function pixelCloud(x: number, y: number, u: number, fill = '#ffffff', shade = '#dce6df'): string {
  return `<g transform="translate(${x},${y})">
    <rect x="${u * 2}" y="0" width="${u * 4}" height="${u}" fill="${fill}"/>
    <rect x="${u}" y="${u}" width="${u * 7}" height="${u}" fill="${fill}"/>
    <rect x="0" y="${u * 2}" width="${u * 9}" height="${u}" fill="${fill}"/>
    <rect x="${u}" y="${u * 3}" width="${u * 7}" height="${u * 0.6}" fill="${shade}"/>
  </g>`;
}

/**
 * Helper: upward-rising golden "The Storm" reverse raindrop for 1999 theme.
 * Uses a self-contained <g> with negative animation-delay so raindrops stream continuously without blinking out.
 */
function reverseRainStreak(x: number, y: number, len: number, dur: number, delay: number): string {
  return `<g transform="translate(${x},${y})">
    <g style="animation:reverseRain ${dur}s linear -${delay}s infinite">
      <polygon points="0,0 1.4,0 0.4,${len} -1.0,${len}" fill="url(#r99Rain)"/>
      <circle cx="0.7" cy="-1.5" r="2.2" fill="#f5d58c"/>
    </g>
  </g>`;
}

/**
 * Full-canvas, multi-zone animated SVG ambient stage for ALL 20 themes.
 * IMPORTANT: Positioning `transform` attributes are ALWAYS placed on an outer <g>
 * separate from CSS `animation` on an inner <g>, so CSS transforms never override SVG coordinates.
 */
const STAGE_SVG: Record<ActiveThemeId, string> = {
  /* ------------------------------------------------------------------------
     1. 白绿茉莉 (White-Green Jasmine)
     ------------------------------------------------------------------------ */
  jasmine: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="jasG1" cx="84%" cy="16%" r="54%"><stop offset="0%" stop-color="#c0e8cc" stop-opacity="0.62"/><stop offset="100%" stop-color="#f3f8f1" stop-opacity="0"/></radialGradient>
      <radialGradient id="jasG2" cx="15%" cy="86%" r="52%"><stop offset="0%" stop-color="#cdeed8" stop-opacity="0.62"/><stop offset="100%" stop-color="#f3f8f1" stop-opacity="0"/></radialGradient>
      <linearGradient id="jasLeaf" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#60b589"/><stop offset="100%" stop-color="#1e6344"/></linearGradient>
      <linearGradient id="jasLeafSoft" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#87cfa8"/><stop offset="100%" stop-color="#378560"/></linearGradient>
      <linearGradient id="jasPetal" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#ffffff"/><stop offset="100%" stop-color="#eef9f1"/></linearGradient>
    </defs>
    <rect width="1440" height="900" fill="url(#jasG1)"/>
    <rect width="1440" height="900" fill="url(#jasG2)"/>
    <g opacity="0.11" fill="#236e4b">
      <path d="M-20,160 C55,110 135,115 185,172 C118,204 42,202 -20,160 Z"/>
      <path d="M25,225 C95,195 162,212 195,268 C126,282 68,266 25,225 Z"/>
      <path d="M1260,720 C1325,668 1405,672 1460,730 C1392,762 1318,760 1260,720 Z"/>
    </g>
    <path d="M0,782 Q340,694 690,768 T1440,728 L1440,900 L0,900 Z" fill="#2d7a57" opacity="0.09"/>
    <path d="M0,836 Q430,758 890,824 T1440,792 L1440,900 L0,900 Z" fill="#1e5c40" opacity="0.11"/>

    <!-- Bottom-left lush jasmine vine: exact endpoints (344,638), (242,726), (178,772) -->
    <g style="transform-origin:20px 885px;animation:gentleSway 9.5s ease-in-out infinite" opacity="0.88">
      <path d="M-12,892 C115,826 218,730 344,638" fill="none" stroke="#28704e" stroke-width="4" stroke-linecap="round"/>
      <path d="M168,782 C198,754 220,738 242,726" fill="none" stroke="#2f7d58" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M118,818 C142,796 158,782 178,772" fill="none" stroke="#2f7d58" stroke-width="2.2" stroke-linecap="round"/>
      <g>
        <path d="M98,828 C62,764 102,718 152,756 C144,798 124,818 98,828 Z" fill="url(#jasLeaf)"/>
        <path d="M98,826 Q116,784 140,762" fill="none" stroke="#bce8ce" stroke-width="1" opacity="0.65"/>
        <path d="M188,762 C164,704 206,668 248,702 C238,738 214,756 188,762 Z" fill="url(#jasLeafSoft)"/>
        <path d="M189,760 Q209,724 236,706" fill="none" stroke="#d5f3e1" stroke-width="1" opacity="0.65"/>
        <path d="M254,708 C294,712 328,742 308,778 C272,766 254,738 254,708 Z" fill="url(#jasLeaf)" opacity="0.9"/>
        <path d="M256,710 Q282,734 300,768" fill="none" stroke="#bce8ce" stroke-width="1" opacity="0.6"/>
        <path d="M138,808 C178,818 206,848 184,882 C152,866 138,838 138,808 Z" fill="url(#jasLeafSoft)" opacity="0.86"/>
      </g>
      ${jasmineBud(178, 772, 42, 0.95)}
      ${jasmineBlossom(242, 726, 0.78, 18)}
      ${jasmineBlossom(344, 638, 1.05, -14)}
    </g>

    <!-- Top-right drooping jasmine branch: exact endpoints (1076,258), (1216,170), (1176,288) -->
    <g style="transform-origin:1430px 24px;animation:gentleSwayAlt 8.6s ease-in-out infinite" opacity="0.90">
      <path d="M1452,16 C1312,62 1196,148 1076,258" fill="none" stroke="#28704e" stroke-width="4.2" stroke-linecap="round"/>
      <path d="M1288,92 C1256,120 1236,144 1216,170" fill="none" stroke="#2f7d58" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M1198,176 C1190,222 1184,254 1176,288" fill="none" stroke="#2f7d58" stroke-width="2.2" stroke-linecap="round"/>
      <g>
        <path d="M1324,78 C1268,26 1216,36 1198,86 C1252,102 1292,98 1324,78 Z" fill="url(#jasLeaf)"/>
        <path d="M1320,76 Q1264,66 1208,82" fill="none" stroke="#bce8ce" stroke-width="1" opacity="0.65"/>
        <path d="M1248,136 C1288,154 1318,188 1292,226 C1256,208 1244,172 1248,136 Z" fill="url(#jasLeafSoft)"/>
        <path d="M1250,140 Q1272,174 1286,214" fill="none" stroke="#d5f3e1" stroke-width="1" opacity="0.6"/>
        <path d="M1168,186 C1114,148 1072,162 1062,204 C1108,214 1142,204 1168,186 Z" fill="url(#jasLeaf)" opacity="0.9"/>
        <path d="M1165,186 Q1118,182 1072,198" fill="none" stroke="#bce8ce" stroke-width="1" opacity="0.6"/>
      </g>
      ${jasmineBud(1176, 288, 172, 1.0)}
      ${jasmineBlossom(1216, 170, 0.84, 24)}
      ${jasmineBlossom(1076, 258, 1.12, -22)}
    </g>

    <!-- Drifting jasmine petals (negative delays for seamless flow from t=0) -->
    <g>
      <path d="M220,70 C230,57 248,66 240,80 C232,88 216,82 220,70 Z" fill="#ffffff" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 11.5s ease-in-out -1.2s infinite"/>
      <path d="M450,115 C462,102 480,112 471,126 C463,134 446,128 450,115 Z" fill="#f7fcf8" stroke="#9cd3b4" stroke-width="1.1" style="animation:petalFloat 13.8s ease-in-out -4.1s infinite"/>
      <path d="M685,48 C695,36 713,45 705,59 C698,66 682,61 685,48 Z" fill="#ffffff" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 10.4s ease-in-out -6.5s infinite"/>
      <path d="M905,98 C917,85 934,94 925,108 C918,116 902,110 905,98 Z" fill="#ffffff" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 12.6s ease-in-out -2.8s infinite"/>
      <path d="M1060,210 C1070,198 1087,207 1079,220 C1071,228 1056,222 1060,210 Z" fill="#f7fcf8" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 9.8s ease-in-out -5.3s infinite"/>
      <path d="M1290,285 C1301,273 1317,282 1309,295 C1302,302 1287,297 1290,285 Z" fill="#ffffff" stroke="#9cd3b4" stroke-width="1.1" style="animation:petalFloat 14.2s ease-in-out -8.3s infinite"/>
      <path d="M350,340 C360,328 377,337 369,350 C362,358 346,352 350,340 Z" fill="#ffffff" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 11.8s ease-in-out -9.1s infinite"/>
      <path d="M800,295 C810,283 827,292 819,305 C812,313 796,307 800,295 Z" fill="#f7fcf8" stroke="#8cc9a8" stroke-width="1.1" style="animation:petalFloat 12.4s ease-in-out -0.7s infinite"/>
      <path d="M560,220 C570,208 586,217 578,230 C571,238 556,232 560,220 Z" fill="#ffffff" stroke="#9cd3b4" stroke-width="1" style="animation:petalFloat 13.0s ease-in-out -7.7s infinite"/>
      <path d="M1180,430 C1190,418 1206,427 1198,440 C1191,447 1176,442 1180,430 Z" fill="#ffffff" stroke="#8cc9a8" stroke-width="1" style="animation:petalFloat 10.9s ease-in-out -3.6s infinite"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     2. 蓝白绣球 (Blue-White Hydrangea)
     ------------------------------------------------------------------------ */
  hydrangea: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="hydH1" cx="85%" cy="18%" r="50%"><stop offset="0%" stop-color="#b4d6fc" stop-opacity="0.65"/><stop offset="100%" stop-color="#eef5fc" stop-opacity="0"/></radialGradient>
      <radialGradient id="hydH2" cx="16%" cy="84%" r="50%"><stop offset="0%" stop-color="#c3defc" stop-opacity="0.64"/><stop offset="100%" stop-color="#eef5fc" stop-opacity="0"/></radialGradient>
      <radialGradient id="hydCore" cx="50%" cy="50%" r="50%"><stop offset="0%" stop-color="#6ca6e8" stop-opacity="0.58"/><stop offset="100%" stop-color="#b8d8fc" stop-opacity="0"/></radialGradient>
      <linearGradient id="hydLeaf" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#4e948c"/><stop offset="100%" stop-color="#225663"/></linearGradient>
    </defs>
    <rect width="1440" height="900" fill="url(#hydH1)"/>
    <rect width="1440" height="900" fill="url(#hydH2)"/>
    <path d="M0,784 Q360,722 720,778 T1440,742 L1440,900 L0,900 Z" fill="#4d8ed6" opacity="0.11"/>
    <path d="M0,836 Q440,790 920,838 T1440,812 L1440,900 L0,900 Z" fill="#2b6cb0" opacity="0.09"/>

    <g fill="none" stroke="#4f8ed6" stroke-width="1.3">
      <ellipse cx="620" cy="842" rx="46" ry="12" style="transform-origin:620px 842px;animation:dewRipple 5.2s ease-out -0.5s infinite"/>
      <ellipse cx="620" cy="842" rx="46" ry="12" style="transform-origin:620px 842px;animation:dewRipple 5.2s ease-out -3.1s infinite"/>
      <ellipse cx="1060" cy="828" rx="38" ry="10" style="transform-origin:1060px 828px;animation:dewRipple 6.0s ease-out -1.2s infinite"/>
      <ellipse cx="1060" cy="828" rx="38" ry="10" style="transform-origin:1060px 828px;animation:dewRipple 6.0s ease-out -4.2s infinite"/>
    </g>

    <g style="transform-origin:1390px 40px;animation:gentleSwayAlt 10.2s ease-in-out infinite" opacity="0.88">
      <path d="M1448,38 C1370,74 1318,122 1272,174" fill="none" stroke="#31686e" stroke-width="4.5" stroke-linecap="round"/>
      <path d="M1265,154 C1196,94 1138,108 1126,162 C1176,192 1230,184 1265,154 Z" fill="url(#hydLeaf)" opacity="0.80"/>
      <path d="M1260,154 Q1196,144 1136,160" fill="none" stroke="#a6d6d2" stroke-width="1.1" opacity="0.65"/>
      <path d="M1284,204 C1336,234 1368,284 1334,328 C1288,304 1270,256 1284,204 Z" fill="url(#hydLeaf)" opacity="0.76"/>
      <path d="M1286,208 Q1312,262 1328,314" fill="none" stroke="#a6d6d2" stroke-width="1.1" opacity="0.6"/>
      <path d="M1320,108 C1356,56 1408,58 1432,102 C1392,130 1352,132 1320,108 Z" fill="url(#hydLeaf)" opacity="0.72"/>
      ${hydrangeaCluster(1254, 178, 92, 0.2)}
      ${hydrangeaCluster(1358, 128, 56, 1.1)}
    </g>

    <g style="transform-origin:90px 890px;animation:gentleSway 11.4s ease-in-out infinite" opacity="0.90">
      <path d="M40,910 C86,846 132,796 184,748" fill="none" stroke="#31686e" stroke-width="5" stroke-linecap="round"/>
      <path d="M150,872 C202,836 254,812 310,794" fill="none" stroke="#31686e" stroke-width="3.6" stroke-linecap="round"/>
      <path d="M116,742 C58,684 32,626 78,596 C126,626 144,686 116,742 Z" fill="url(#hydLeaf)" opacity="0.78"/>
      <path d="M114,736 Q92,668 82,608" fill="none" stroke="#a6d6d2" stroke-width="1.1" opacity="0.65"/>
      <path d="M236,758 C272,698 334,692 356,742 C312,776 268,778 236,758 Z" fill="url(#hydLeaf)" opacity="0.74"/>
      <path d="M242,756 Q296,736 346,742" fill="none" stroke="#a6d6d2" stroke-width="1.1" opacity="0.6"/>
      <path d="M312,824 C368,808 416,834 406,884 C358,886 322,860 312,824 Z" fill="url(#hydLeaf)" opacity="0.72"/>
      ${hydrangeaCluster(186, 754, 96, 0.5)}
      ${hydrangeaCluster(308, 816, 68, 1.8)}
    </g>

    <g opacity="0.46" style="transform-origin:1360px 880px;animation:gentleSway 13s ease-in-out infinite">
      ${hydrangeaCluster(1348, 818, 72, 2.4)}
    </g>

    <g stroke="#5b96d6" stroke-width="1.25" stroke-linecap="round">
      <line x1="210" y1="30" x2="192" y2="96" style="animation:rainDrop 4.4s linear -0.5s infinite"/>
      <line x1="420" y1="70" x2="402" y2="136" style="animation:rainDrop 5.1s linear -1.8s infinite"/>
      <line x1="650" y1="15" x2="632" y2="82" style="animation:rainDrop 4.2s linear -2.9s infinite"/>
      <line x1="880" y1="55" x2="862" y2="122" style="animation:rainDrop 5.4s linear -0.9s infinite"/>
      <line x1="1090" y1="35" x2="1072" y2="102" style="animation:rainDrop 4.7s linear -3.4s infinite"/>
      <line x1="1320" y1="85" x2="1302" y2="152" style="animation:rainDrop 5.0s linear -2.1s infinite"/>
      <line x1="540" y1="240" x2="522" y2="306" style="animation:rainDrop 4.8s linear -4.0s infinite"/>
      <line x1="980" y1="220" x2="962" y2="286" style="animation:rainDrop 5.2s linear -1.4s infinite"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     3. 水墨国风 (Chinese Ink Wash)
     ------------------------------------------------------------------------ */
  'ink-wash': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="inkFar" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#6b6359" stop-opacity="0.18"/><stop offset="100%" stop-color="#f4efe6" stop-opacity="0"/></linearGradient>
      <linearGradient id="inkMid" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#3f3a34" stop-opacity="0.30"/><stop offset="85%" stop-color="#f4efe6" stop-opacity="0.03"/></linearGradient>
      <linearGradient id="inkNear" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#26221e" stop-opacity="0.28"/><stop offset="100%" stop-color="#26221e" stop-opacity="0.06"/></linearGradient>
      <radialGradient id="inkMist" cx="50%" cy="50%" r="50%"><stop offset="0%" stop-color="#4a433b" stop-opacity="0.16"/><stop offset="100%" stop-color="#f4efe6" stop-opacity="0"/></radialGradient>
    </defs>
    <ellipse cx="320" cy="610" rx="340" ry="90" fill="url(#inkMist)" style="transform-origin:320px 610px;animation:inkRipple 12s ease-in-out infinite"/>
    <ellipse cx="1140" cy="540" rx="310" ry="85" fill="url(#inkMist)" style="transform-origin:1140px 540px;animation:inkRipple 14s ease-in-out -3s infinite"/>

    <path d="M-20,660 Q160,460 360,595 Q540,480 760,585 Q990,450 1210,575 Q1340,515 1460,590 L1460,900 L-20,900 Z" fill="url(#inkFar)"/>
    <path d="M-20,735 Q220,560 470,675 Q710,590 950,690 Q1180,555 1460,675 L1460,900 L-20,900 Z" fill="url(#inkMid)"/>
    <path d="M-20,825 Q310,730 640,802 T1460,762 L1460,900 L-20,900 Z" fill="url(#inkNear)"/>

    <g style="transform-origin:1440px 85px;animation:gentleSwayAlt 11s ease-in-out infinite" opacity="0.62">
      <path d="M1450,76 C1355,95 1295,148 1222,136 C1162,126 1126,162 1068,184" fill="none" stroke="#2c2722" stroke-width="7.5" stroke-linecap="round"/>
      <path d="M1268,136 C1232,175 1196,198 1152,216" fill="none" stroke="#2c2722" stroke-width="4" stroke-linecap="round"/>
      <path d="M1340,104 C1312,146 1284,168 1244,186" fill="none" stroke="#38322c" stroke-width="3.2" stroke-linecap="round"/>
      <g fill="#2e2a25" opacity="0.72">
        <path d="M1068,184 L1036,168 M1068,184 L1042,158 M1068,184 L1056,152 M1068,184 L1072,152 M1068,184 L1086,158" stroke="#2e2a25" stroke-width="2.2" stroke-linecap="round"/>
        <ellipse cx="1064" cy="166" rx="34" ry="12" opacity="0.34"/>
        <path d="M1152,216 L1122,202 M1152,216 L1132,190 M1152,216 L1150,186 M1152,216 L1168,190 M1152,216 L1182,202" stroke="#2e2a25" stroke-width="2.2" stroke-linecap="round"/>
        <ellipse cx="1152" cy="200" rx="38" ry="13" opacity="0.32"/>
        <path d="M1244,186 L1214,170 M1244,186 L1226,158 M1244,186 L1246,154 M1244,186 L1264,160 M1244,186 L1278,172" stroke="#2e2a25" stroke-width="2.4" stroke-linecap="round"/>
        <ellipse cx="1246" cy="170" rx="42" ry="14" opacity="0.34"/>
        <path d="M1336,118 L1306,100 M1336,118 L1322,90 M1336,118 L1342,88 M1336,118 L1360,94 M1336,118 L1374,108" stroke="#2e2a25" stroke-width="2.4" stroke-linecap="round"/>
        <ellipse cx="1340" cy="102" rx="44" ry="14" opacity="0.30"/>
      </g>
    </g>

    <g fill="none" stroke="#3b352e" stroke-width="2" stroke-linecap="round" opacity="0.52" style="animation:birdGlide 14s ease-in-out infinite">
      <path d="M310,220 Q320,210 330,218 Q340,210 350,220"/>
      <path d="M368,196 Q376,188 384,194 Q392,188 400,196"/>
      <path d="M418,228 Q425,221 432,226 Q439,221 446,228"/>
      <path d="M262,246 Q269,239 276,244 Q283,239 290,246"/>
    </g>

    <!-- Lone sampan boat: outer transform separated from inner CSS animation -->
    <g transform="translate(990,816)" opacity="0.48">
      <g style="animation:waveDriftSlow 11s ease-in-out infinite">
        <path d="M-38,0 Q0,12 42,-2 Q28,8 -32,7 Z" fill="#2c2722"/>
        <path d="M-6,1 L-6,-14 L12,-14 L14,0 Z" fill="#3f3831"/>
        <line x1="-18" y1="-10" x2="-34" y2="10" stroke="#2c2722" stroke-width="1.4"/>
        <path d="M-64,14 Q-10,18 58,14 M-42,22 Q8,25 46,21" fill="none" stroke="#524a42" stroke-width="1.1" opacity="0.55"/>
      </g>
    </g>

    <g transform="translate(1322,256)" opacity="0.58">
      <rect x="0" y="0" width="44" height="44" rx="4" fill="#9e3328"/>
      <rect x="4" y="4" width="36" height="36" rx="2" fill="none" stroke="#f4efe6" stroke-width="1.5"/>
      <path d="M12,12 H32 M22,12 V32 M12,22 H32 M12,32 H20 M24,32 H32" fill="none" stroke="#f4efe6" stroke-width="2" stroke-linecap="square"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     4. 蓝黑雪夜 (Midnight Snow Night)
     FIXED: Pure luminous crescent moon <path> with ZERO dark occluding circle!
     ------------------------------------------------------------------------ */
  'snow-night': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="moonH" cx="85%" cy="16%" r="40%"><stop offset="0%" stop-color="#9cc8f7" stop-opacity="0.34"/><stop offset="100%" stop-color="#081121" stop-opacity="0"/></radialGradient>
      <linearGradient id="aur1" x1="0%" y1="0%" x2="100%" y2="0%"><stop offset="0%" stop-color="#38d9c0" stop-opacity="0"/><stop offset="35%" stop-color="#4fd8e8" stop-opacity="0.30"/><stop offset="70%" stop-color="#7c8ef7" stop-opacity="0.24"/><stop offset="100%" stop-color="#38d9c0" stop-opacity="0"/></linearGradient>
      <linearGradient id="aur2" x1="0%" y1="0%" x2="100%" y2="0%"><stop offset="0%" stop-color="#5ea8eb" stop-opacity="0"/><stop offset="50%" stop-color="#7be8d0" stop-opacity="0.22"/><stop offset="100%" stop-color="#5ea8eb" stop-opacity="0"/></linearGradient>
    </defs>
    <rect width="1440" height="900" fill="url(#moonH)"/>
    <path d="M-80,190 Q240,65 560,155 T1180,105 T1520,175 L1520,255 Q1160,185 840,235 T220,180 L-80,260 Z" fill="url(#aur1)" style="animation:auroraFlow 13s ease-in-out infinite"/>
    <path d="M120,265 Q460,150 780,225 T1480,195 L1480,265 Q1080,235 760,285 T120,315 Z" fill="url(#aur2)" style="animation:auroraFlow 16s ease-in-out -2.5s infinite"/>

    <!-- Pure glowing crescent moon (弦月) — true crescent path, no occluding circle -->
    <g transform="translate(1230,140)">
      <circle cx="0" cy="0" r="78" fill="#8bc2fa" opacity="0.07"/>
      <circle cx="0" cy="0" r="52" fill="#b7dafc" opacity="0.11"/>
      <path d="M14,-34 A36,36 0 1,0 14,34 A27,27 0 1,1 14,-34 Z" fill="#e8f4ff" opacity="0.72" transform="rotate(-16)"/>
    </g>

    <g fill="#d6ebff">
      <circle cx="140" cy="95" r="2" style="animation:starTwinkle 3.6s ease-in-out infinite"/>
      <circle cx="310" cy="65" r="1.5" style="animation:starTwinkle 4.8s ease-in-out -1.1s infinite"/>
      <circle cx="520" cy="110" r="2.2" style="animation:starTwinkle 3.4s ease-in-out -2.0s infinite"/>
      <circle cx="710" cy="72" r="1.8" style="animation:starTwinkle 4.4s ease-in-out -0.5s infinite"/>
      <circle cx="910" cy="88" r="1.6" style="animation:starTwinkle 5.0s ease-in-out -1.6s infinite"/>
      <circle cx="1040" cy="180" r="1.5" style="animation:starTwinkle 4.1s ease-in-out -2.4s infinite"/>
      <circle cx="220" cy="225" r="1.4" style="animation:starTwinkle 4.5s ease-in-out -0.9s infinite"/>
      <circle cx="640" cy="210" r="1.6" style="animation:starTwinkle 3.9s ease-in-out -1.8s infinite"/>
      ${fourPointStar(430, 145, 9, '#dceeff', 4.2, 0.7)}
      ${fourPointStar(860, 155, 8, '#bfe0ff', 3.7, 2.1)}
    </g>

    <path d="M0,748 Q320,665 680,738 T1440,695 L1440,900 L0,900 Z" fill="#102240" opacity="0.88"/>
    <path d="M0,812 Q420,746 880,812 T1440,774 L1440,900 L0,900 Z" fill="#183057" opacity="0.84"/>
    <g fill="#0c1a33" opacity="0.92">
      <polygon points="72,828 96,748 120,828"/><polygon points="116,834 146,726 176,834"/><polygon points="168,832 190,760 212,832"/>
      <polygon points="248,822 272,744 296,822"/><polygon points="1142,812 1170,718 1198,812"/><polygon points="1194,818 1226,704 1258,818"/>
      <polygon points="1256,820 1280,742 1304,820"/><polygon points="1316,810 1348,696 1380,810"/>
    </g>
    <g fill="#cde5ff" opacity="0.38">
      <polygon points="146,726 136,760 156,760"/><polygon points="1226,704 1215,740 1237,740"/><polygon points="1348,696 1337,732 1359,732"/>
    </g>

    <g fill="#e6f2ff">
      <circle cx="120" cy="40" r="2.6" style="animation:snowFall 10.2s linear -1.0s infinite"/>
      <circle cx="280" cy="12" r="2.0" style="animation:snowFall 13.0s linear -4.8s infinite"/>
      <circle cx="460" cy="55" r="3.0" style="animation:snowFall 9.4s linear -3.2s infinite"/>
      <circle cx="620" cy="24" r="2.2" style="animation:snowFall 12.1s linear -7.9s infinite"/>
      <circle cx="790" cy="48" r="3.2" style="animation:snowFall 9.8s linear -4.3s infinite"/>
      <circle cx="960" cy="18" r="2.1" style="animation:snowFall 13.4s linear -8.1s infinite"/>
      <circle cx="1120" cy="42" r="2.8" style="animation:snowFall 10.6s linear -5.0s infinite"/>
      <circle cx="1310" cy="28" r="2.6" style="animation:snowFall 11.4s linear -2.4s infinite"/>
      <circle cx="340" cy="230" r="2.4" style="animation:snowFall 11.2s linear -6.8s infinite"/>
      <circle cx="880" cy="250" r="2.2" style="animation:snowFall 12.5s linear -0.5s infinite"/>
    </g>
    ${crystalSnowflake(210, 80, 11, 11.5, 2.4)}
    ${crystalSnowflake(560, 120, 9, 13.2, 6.8)}
    ${crystalSnowflake(1020, 90, 12, 10.8, 4.6)}
    ${crystalSnowflake(1360, 140, 10, 12.4, 8.9)}
  </svg>`,

  /* ------------------------------------------------------------------------
     5. 简笔画 (Hand-Drawn Sketch)
     ------------------------------------------------------------------------ */
  sketch: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="dotG" width="28" height="28" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.25" fill="#8b95a8" opacity="0.34"/></pattern>
    </defs>
    <rect width="1440" height="900" fill="url(#dotG)"/>
    <line x1="68" y1="0" x2="68" y2="900" stroke="#d46a4c" stroke-width="1.3" opacity="0.28"/>
    <g fill="#f0ece1" stroke="#9aa3b5" stroke-width="1.4" opacity="0.55">
      <circle cx="34" cy="110" r="9"/><circle cx="34" cy="250" r="9"/><circle cx="34" cy="390" r="9"/>
      <circle cx="34" cy="530" r="9"/><circle cx="34" cy="670" r="9"/><circle cx="34" cy="810" r="9"/>
    </g>

    <g fill="#ffffff" stroke="#53688c" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" opacity="0.52" style="animation:cloudDrift 16s ease-in-out infinite">
      <path d="M980,118 C972,96 1002,82 1020,96 C1034,76 1072,82 1076,104 C1098,104 1104,132 1082,138 L992,138 C974,138 970,124 980,118 Z"/>
      <path d="M1002,128 L1068,128" stroke-dasharray="4 4" stroke-width="1.2"/>
    </g>
    <g fill="#ffffff" stroke="#53688c" stroke-width="1.8" stroke-linecap="round" opacity="0.44" style="animation:cloudDrift 20s ease-in-out -3s infinite">
      <path d="M620,88 C614,72 636,62 650,74 C662,60 688,66 692,82 C708,82 710,102 694,106 L628,106 C614,106 612,94 620,88 Z"/>
    </g>

    <path d="M135,285 C200,260 245,212 222,188 C198,164 176,204 226,222 C292,246 392,172 486,192" fill="none" stroke="#3565a8" stroke-width="1.8" stroke-dasharray="7 6" opacity="0.42"/>
    <!-- Paper plane: outer transform separated from inner CSS animation -->
    <g transform="translate(490,192)" opacity="0.72">
      <g style="animation:planeGlide 6.5s ease-in-out infinite">
        <polygon points="0,0 -38,-14 -26,2 -34,16" fill="#ffffff" stroke="#3565a8" stroke-width="2.2" stroke-linejoin="round"/>
        <line x1="0" y1="0" x2="-26" y2="2" stroke="#3565a8" stroke-width="1.5"/>
        <line x1="-26" y1="2" x2="-20" y2="10" stroke="#3565a8" stroke-width="1.3"/>
      </g>
    </g>

    <g fill="none" stroke="#c99332" stroke-width="2" stroke-linecap="round" opacity="0.56">
      <path d="M1270,132 L1277,150 L1296,152 L1281,163 L1286,181 L1270,171 L1254,181 L1259,163 L1244,152 L1263,150 Z" fill="#f9e6a2"/>
      <path d="M1345,198 L1350,210 L1362,211 L1353,218 L1356,230 L1345,223 L1334,230 L1337,218 L1328,211 L1340,210 Z" fill="#f9e6a2"/>
    </g>
    <path d="M1192,242 C1210,224 1232,244 1218,260 C1204,274 1184,258 1196,244" fill="none" stroke="#d46a4c" stroke-width="2" stroke-linecap="round" opacity="0.46"/>

    <path d="M0,792 Q330,710 690,784 T1440,746" fill="none" stroke="#3c8c6c" stroke-width="3" stroke-linecap="round" opacity="0.48"/>
    <path d="M0,842 Q440,775 910,836 T1440,804" fill="none" stroke="#3565a8" stroke-width="2" stroke-dasharray="10 7" opacity="0.30"/>
    <g stroke="#2f6e55" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round" opacity="0.50">
      <path d="M1196,766 L1214,724 L1232,766 Z M1214,766 L1214,782"/>
      <path d="M1246,758 L1268,708 L1290,758 Z M1268,758 L1268,778"/>
      <rect x="1312" y="732" width="44" height="36" fill="#fffaf0" stroke="#3565a8"/>
      <polygon points="1305,734 1334,706 1363,734" fill="#f3c6b8" stroke="#d46a4c"/>
      <rect x="1328" y="748" width="12" height="20" stroke="#3565a8"/>
      <path d="M1352,708 C1356,696 1366,694 1364,682" stroke="#8b95a8" stroke-dasharray="3 3"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     6. 红白拼贴 (Red-White Collage)
     ------------------------------------------------------------------------ */
  collage: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="colRedDots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="4" cy="4" r="2.1" fill="#d91e26" opacity="0.22"/></pattern>
      <pattern id="colInkDots" width="12" height="12" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.4" fill="#161414" opacity="0.16"/></pattern>
      <pattern id="colHatch" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(-32)"><line x1="0" y1="0" x2="0" y2="12" stroke="#d91e26" stroke-width="2" opacity="0.18"/></pattern>
    </defs>
    <polygon points="960,0 1440,0 1440,360 1120,275" fill="url(#colRedDots)"/>
    <polygon points="0,540 460,640 390,900 0,900" fill="url(#colInkDots)"/>
    <polygon points="1060,620 1440,560 1440,900 980,900" fill="url(#colHatch)"/>
    <polygon points="0,0 412,0 386,28 368,46 346,72 325,94 282,126 244,118 205,134 156,115 98,132 45,112 0,124" fill="#161414" opacity="0.16" transform="translate(8,8)"/>
    <polygon points="0,0 412,0 386,28 368,46 346,72 325,94 282,126 244,118 205,134 156,115 98,132 45,112 0,124" fill="#d91e26" opacity="0.86"/>
    <polygon points="0,0 260,0 236,34 214,52 178,64 134,54 88,70 38,56 0,68" fill="#ffffff" stroke="#161414" stroke-width="2.2"/>
    <g style="transform-origin:1280px 140px;animation:collageDrift 11s ease-in-out infinite">
      <polygon points="1165,36 1425,18 1435,215 1388,202 1342,222 1296,208 1245,226 1192,208 1152,218" fill="#161414" opacity="0.85" transform="translate(9,9)"/>
      <polygon points="1165,36 1425,18 1435,215 1388,202 1342,222 1296,208 1245,226 1192,208 1152,218" fill="#ffffff" stroke="#161414" stroke-width="2.4"/>
      <polygon points="1200,66 1396,54 1388,128 1192,138" fill="#d91e26" opacity="0.90"/>
      <line x1="1216" y1="88" x2="1364" y2="80" stroke="#ffffff" stroke-width="3" opacity="0.85"/>
      <line x1="1216" y1="104" x2="1320" y2="98" stroke="#ffffff" stroke-width="2" opacity="0.72"/>
      <circle cx="1352" cy="172" r="34" fill="none" stroke="#d91e26" stroke-width="3" stroke-dasharray="8 4"/>
      <circle cx="1352" cy="172" r="22" fill="none" stroke="#161414" stroke-width="1.6"/>
      <path d="M1332,172 H1372 M1352,152 V192" stroke="#d91e26" stroke-width="1.4" opacity="0.6"/>
      <rect x="1136" y="42" width="76" height="18" fill="#d91e26" opacity="0.72" stroke="#161414" stroke-width="1.4" transform="rotate(-24 1174 51)"/>
    </g>
    <polygon points="0,685 72,698 136,680 202,712 276,702 356,742 422,732 456,778 418,836 392,900 0,900" fill="#161414" opacity="0.22" transform="translate(8,-6)"/>
    <polygon points="0,685 72,698 136,680 202,712 276,702 356,742 422,732 456,778 418,836 392,900 0,900" fill="#d91e26" opacity="0.88"/>
    <polygon points="0,774 118,756 232,792 318,778 362,848 338,900 0,900" fill="#ffffff" stroke="#161414" stroke-width="2.4"/>
    <rect x="295" y="756" width="84" height="19" fill="#f5f1ea" opacity="0.92" stroke="#161414" stroke-width="1.6" transform="rotate(19 337 765)"/>
    <polygon points="985,900 1055,792 1140,806 1228,754 1326,768 1440,695 1440,900" fill="#161414" opacity="0.88"/>
    <polygon points="1065,900 1138,818 1235,828 1332,782 1440,745 1440,900" fill="#d91e26" opacity="0.92"/>
    <g transform="translate(1320,740)" opacity="0.92">
      <polygon points="0,-38 9,-11 36,-16 14,3 30,28 4,14 -12,38 -11,10 -38,8 -13,-6 -24,-32 -1,-14" fill="#ffffff" stroke="#161414" stroke-width="2" style="animation:popBounce 7s ease-in-out infinite"/>
    </g>
    <g stroke="#161414" stroke-width="1.6" opacity="0.38">
      <path d="M520,26 L520,46 M510,36 L530,36 M920,854 L920,874 M910,864 L930,864"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     7. 羊皮纸 (Antique Parchment)
     ------------------------------------------------------------------------ */
  parchment: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="pVig" cx="50%" cy="50%" r="72%"><stop offset="52%" stop-color="#f2e7d0" stop-opacity="0"/><stop offset="100%" stop-color="#a8804e" stop-opacity="0.40"/></radialGradient>
    </defs>
    <rect width="1440" height="900" fill="url(#pVig)"/>
    <rect x="26" y="24" width="1388" height="852" fill="none" stroke="#8c6239" stroke-width="1.4" opacity="0.28"/>
    <rect x="34" y="32" width="1372" height="836" fill="none" stroke="#8c6239" stroke-width="0.7" stroke-dasharray="6 4" opacity="0.24"/>

    <g stroke="#8a623a" stroke-width="0.8" opacity="0.20">
      <line x1="1240" y1="210" x2="0" y2="520"/><line x1="1240" y1="210" x2="260" y2="900"/>
      <line x1="1240" y1="210" x2="720" y2="900"/><line x1="1240" y1="210" x2="480" y2="0"/>
      <path d="M140,740 Q420,660 660,720 T1240,650" fill="none" stroke="#9c4128" stroke-width="1.6" stroke-dasharray="6 6" opacity="0.55"/>
    </g>

    <g transform="translate(1240,210)" opacity="0.52">
      <circle cx="0" cy="0" r="124" fill="none" stroke="#8a5a2b" stroke-width="1.5"/>
      <circle cx="0" cy="0" r="114" fill="none" stroke="#9c4128" stroke-width="1" stroke-dasharray="3 6"/>
      <circle cx="0" cy="0" r="78" fill="none" stroke="#8a5a2b" stroke-width="1"/>
      <g style="animation:slowSpin 75s linear infinite">
        <polygon points="0,-78 12,-14 78,0 12,14 0,78 -12,14 -78,0 -12,-14" fill="#b8844c" opacity="0.45" transform="rotate(45)"/>
        <polygon points="0,-112 16,-16 112,0 16,16 0,112 -16,16 -112,0 -16,-16" fill="#9c4128" opacity="0.62"/>
        <polygon points="0,-112 0,0 16,-16" fill="#f2e7d0" opacity="0.55"/>
        <polygon points="112,0 0,0 16,16" fill="#f2e7d0" opacity="0.55"/>
        <polygon points="0,112 0,0 -16,16" fill="#f2e7d0" opacity="0.55"/>
        <polygon points="-112,0 0,0 -16,-16" fill="#f2e7d0" opacity="0.55"/>
        <circle cx="0" cy="0" r="10" fill="#f2e7d0" stroke="#9c4128" stroke-width="2"/>
      </g>
    </g>

    <g transform="translate(178,768)" opacity="0.68">
      <path d="M0,-42 C14,-44 22,-34 34,-28 C44,-18 42,-4 40,10 C38,26 28,38 12,40 C-2,44 -18,40 -30,30 C-42,20 -44,4 -40,-10 C-38,-26 -22,-40 0,-42 Z" fill="#9c3422"/>
      <circle cx="0" cy="0" r="28" fill="none" stroke="#e8c89b" stroke-width="1.6" opacity="0.72"/>
      <circle cx="0" cy="0" r="22" fill="none" stroke="#e8c89b" stroke-width="0.9" stroke-dasharray="3 3" opacity="0.6"/>
      <polygon points="0,-14 4,-4 14,-4 6,3 9,13 0,7 -9,13 -6,3 -14,-4 -4,-4" fill="#e8c89b" opacity="0.78"/>
      <polygon points="-18,36 -30,84 -12,72 -2,86 6,38" fill="#822819" opacity="0.78"/>
      <!-- Quill pen: outer transform separated from inner CSS animation -->
      <g transform="translate(52,-22) rotate(32)">
        <g style="animation:gentleSway 8s ease-in-out infinite">
          <path d="M0,48 C6,12 18,-42 42,-88 C18,-72 -6,-34 -12,18 L0,48 Z" fill="#d9c096" stroke="#6e4b2a" stroke-width="1.5"/>
          <path d="M0,48 Q14,-16 42,-88" fill="none" stroke="#6e4b2a" stroke-width="1.8"/>
          <path d="M0,48 L-4,62 L4,54 Z" fill="#4f351c"/>
        </g>
      </g>
    </g>

    <g fill="none" stroke="#8a623a" stroke-width="1.3" opacity="0.26">
      <path d="M980,790 Q995,782 1010,790 T1040,790 T1070,790"/>
      <path d="M1010,806 Q1025,798 1040,806 T1070,806"/>
      <path d="M1140,745 Q1155,737 1170,745 T1200,745"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     8. 日式浮世绘 (Japanese Ukiyo-e)
     REFINED: Smooth, graceful woodblock wave swells with integrated cream-white crests & contour lines (no abrupt blob)
     ------------------------------------------------------------------------ */
  'ukiyo-e': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="ukSky" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#e8d4ad" stop-opacity="0.45"/><stop offset="100%" stop-color="#f3ead5" stop-opacity="0"/></linearGradient>
      <linearGradient id="ukFuji" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#1e446b"/><stop offset="100%" stop-color="#3a6b94"/></linearGradient>
      <linearGradient id="ukWave1" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#2c5b8a"/><stop offset="100%" stop-color="#183859"/></linearGradient>
    </defs>
    <rect width="1440" height="520" fill="url(#ukSky)"/>

    <g fill="#c9563c" opacity="0.16" style="animation:waveDriftSlow 18s ease-in-out infinite">
      <rect x="860" y="96" width="380" height="22" rx="11"/>
      <rect x="940" y="124" width="260" height="16" rx="8"/>
      <rect x="80" y="148" width="290" height="20" rx="10"/>
      <rect x="140" y="174" width="210" height="14" rx="7"/>
    </g>

    <circle cx="520" cy="605" r="78" fill="#c4452f" opacity="0.28"/>

    <polygon points="150,820 430,520 710,820" fill="url(#ukFuji)" opacity="0.48"/>
    <polygon points="364,590 430,520 496,590 468,580 448,602 430,582 410,602 390,580" fill="#fcf8ed" opacity="0.82"/>

    <g opacity="0.58" style="animation:birdGlide 13s ease-in-out infinite">
      <g transform="translate(1060,185)">
        <path d="M-36,-10 Q-14,-22 0,-2 Q16,-22 40,-6 Q16,-6 2,8 Q-12,-4 -36,-10 Z" fill="#fcf8ed" stroke="#1c3552" stroke-width="1.5"/>
        <circle cx="-18" cy="-8" r="2.2" fill="#c4452f"/>
      </g>
      <g transform="translate(1152,228) scale(0.78)">
        <path d="M-36,-10 Q-14,-22 0,-2 Q16,-22 40,-6 Q16,-6 2,8 Q-12,-4 -36,-10 Z" fill="#fcf8ed" stroke="#1c3552" stroke-width="1.5"/>
        <circle cx="-18" cy="-8" r="2.2" fill="#c4452f"/>
      </g>
    </g>

    <!-- Distant graceful swell -->
    <path d="M-80,785 Q180,720 440,772 T980,745 T1520,775 L1520,920 L-80,920 Z" fill="#3b6e9c" opacity="0.22" style="animation:waveDriftSlow 14s ease-in-out infinite"/>

    <!-- Mid-ground Ukiyo-e woodblock wave with smooth curling crest & inner contour lines -->
    <g style="animation:waveDrift 10s ease-in-out infinite">
      <path d="M-80,822 Q110,745 290,796 T680,770 Q880,750 1040,698 C1135,668 1225,686 1275,738 C1330,780 1410,755 1520,732 L1520,920 L-80,920 Z" fill="url(#ukWave1)" opacity="0.46"/>
      <!-- Graceful integrated cream-white foam rim along the crest -->
      <path d="M1012,708 C1095,672 1192,672 1264,724 C1232,708 1196,704 1164,714 C1138,700 1094,700 1052,718 C1038,712 1024,710 1012,708 Z" fill="#fcf8ed" opacity="0.72"/>
      <!-- Woodblock flow contour lines inside the wave body -->
      <path d="M840,784 Q1030,732 1185,758 M160,818 Q340,782 540,812" fill="none" stroke="#fcf8ed" stroke-width="1.6" stroke-linecap="round" opacity="0.40"/>
      <!-- Fine drifting sea spray dots -->
      <g fill="#fcf8ed" opacity="0.70">
        <circle cx="1222" cy="676" r="3.2"/><circle cx="1256" cy="692" r="2.6"/><circle cx="1178" cy="666" r="2.5"/><circle cx="1128" cy="672" r="2.2"/>
      </g>
    </g>

    <!-- Foreground Prussian-blue wave band -->
    <path d="M-80,852 Q150,786 340,838 T720,816 T1100,842 T1520,806 L1520,920 L-80,920 Z" fill="#163556" opacity="0.34" style="animation:waveDriftSlow 12.5s ease-in-out infinite"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     9. 群星太空 (Deep Cosmos)
     ------------------------------------------------------------------------ */
  cosmos: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="cosN1" cx="22%" cy="28%" r="48%"><stop offset="0%" stop-color="#6044d6" stop-opacity="0.38"/><stop offset="100%" stop-color="#070a18" stop-opacity="0"/></radialGradient>
      <radialGradient id="cosN2" cx="82%" cy="72%" r="48%"><stop offset="0%" stop-color="#1e94bf" stop-opacity="0.30"/><stop offset="100%" stop-color="#070a18" stop-opacity="0"/></radialGradient>
      <radialGradient id="cosN3" cx="55%" cy="18%" r="36%"><stop offset="0%" stop-color="#d654a8" stop-opacity="0.18"/><stop offset="100%" stop-color="#070a18" stop-opacity="0"/></radialGradient>
      <linearGradient id="planetBand" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#8b92f7"/><stop offset="55%" stop-color="#5a5ed1"/><stop offset="100%" stop-color="#282a75"/></linearGradient>
      <linearGradient id="meteorGrad" x1="0%" y1="0%" x2="100%" y2="0%"><stop offset="0%" stop-color="#ffffff" stop-opacity="0.95"/><stop offset="100%" stop-color="#7d78f2" stop-opacity="0"/></linearGradient>
    </defs>
    <rect width="1440" height="900" fill="url(#cosN1)"/>
    <rect width="1440" height="900" fill="url(#cosN2)"/>
    <rect width="1440" height="900" fill="url(#cosN3)"/>

    <g transform="translate(240,185)" opacity="0.40">
      <g style="animation:slowSpin 95s linear infinite">
        <ellipse cx="0" cy="0" rx="110" ry="34" fill="none" stroke="#9ea6ff" stroke-width="1.2" stroke-dasharray="14 8" transform="rotate(-24)"/>
        <ellipse cx="0" cy="0" rx="72" ry="22" fill="none" stroke="#78d4f0" stroke-width="1.5" stroke-dasharray="10 6" transform="rotate(-24)"/>
        <circle cx="0" cy="0" r="14" fill="#d9deff" opacity="0.65"/>
      </g>
    </g>

    <g stroke="#92a0f2" stroke-width="1" stroke-dasharray="4 4" opacity="0.34">
      <polyline points="420,120 510,88 595,142 685,112 752,174" fill="none"/>
      <polyline points="175,470 250,418 332,452 380,390" fill="none"/>
    </g>

    <g fill="#dce4ff">
      <circle cx="420" cy="120" r="2.6" style="animation:starTwinkle 3.2s ease-in-out infinite"/>
      <circle cx="510" cy="88" r="2.2" style="animation:starTwinkle 4.5s ease-in-out -1.1s infinite"/>
      <circle cx="595" cy="142" r="2.8" style="animation:starTwinkle 3.8s ease-in-out -2.0s infinite"/>
      <circle cx="685" cy="112" r="2.0" style="animation:starTwinkle 4.8s ease-in-out -0.7s infinite"/>
      <circle cx="752" cy="174" r="2.4" style="animation:starTwinkle 3.6s ease-in-out -1.6s infinite"/>
      <circle cx="175" cy="470" r="2.2" style="animation:starTwinkle 4.2s ease-in-out -2.5s infinite"/>
      <circle cx="250" cy="418" r="1.9" style="animation:starTwinkle 5.0s ease-in-out -0.4s infinite"/>
      <circle cx="332" cy="452" r="2.1" style="animation:starTwinkle 3.9s ease-in-out -1.9s infinite"/>
      <circle cx="380" cy="390" r="1.8" style="animation:starTwinkle 4.4s ease-in-out -0.9s infinite"/>
      <circle cx="960" cy="95" r="2.0" style="animation:starTwinkle 3.5s ease-in-out -1.2s infinite"/>
      <circle cx="1090" cy="315" r="1.6" style="animation:starTwinkle 4.2s ease-in-out -2.2s infinite"/>
      <circle cx="1350" cy="420" r="2.1" style="animation:starTwinkle 4.6s ease-in-out -0.6s infinite"/>
      ${fourPointStar(890, 140, 10, '#e0e8ff', 4.0, 0.5)}
      ${fourPointStar(1320, 320, 8, '#9ce4ff', 3.4, 1.9)}
    </g>

    <g style="animation:meteorShoot 7.5s ease-in -1.0s infinite">
      <line x1="980" y1="80" x2="1080" y2="24" stroke="url(#meteorGrad)" stroke-width="2" stroke-linecap="round"/>
      <circle cx="980" cy="80" r="2.4" fill="#ffffff"/>
    </g>
    <g style="animation:meteorShoot 9.5s ease-in -5.2s infinite">
      <line x1="620" y1="220" x2="700" y2="174" stroke="url(#meteorGrad)" stroke-width="1.6" stroke-linecap="round"/>
      <circle cx="620" cy="220" r="2" fill="#d9e8ff"/>
    </g>

    <!-- Banded ringed gas giant: outer transform separated from inner CSS animation -->
    <g transform="translate(1225,180)" opacity="0.78">
      <g style="animation:floatBob 8.5s ease-in-out infinite">
        <ellipse cx="0" cy="0" rx="116" ry="28" fill="none" stroke="#b9c3ff" stroke-width="4" opacity="0.55" transform="rotate(-18)"/>
        <ellipse cx="0" cy="0" rx="96" ry="22" fill="none" stroke="#6ee0f5" stroke-width="2" opacity="0.65" transform="rotate(-18)"/>
        <circle cx="0" cy="0" r="52" fill="url(#planetBand)"/>
        <path d="M-49,-10 Q0,-22 49,-10" fill="none" stroke="#c8ceff" stroke-width="4" opacity="0.28"/>
        <path d="M-50,12 Q0,2 50,12" fill="none" stroke="#6ee0f5" stroke-width="3" opacity="0.24"/>
        <path d="M-110,34 A116,28 -18 0,0 110,-34" fill="none" stroke="#d5dcff" stroke-width="3.6" opacity="0.72"/>
        <circle cx="-94" cy="-42" r="9" fill="#c4d0ff" opacity="0.82"/>
      </g>
    </g>

    <ellipse cx="720" cy="990" rx="880" ry="185" fill="#151d47" stroke="#6a74f0" stroke-width="1.8" opacity="0.82"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     10. 赛博朋克 (Cyberpunk)
     ------------------------------------------------------------------------ */
  cyberpunk: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="cybGlow" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#e83895" stop-opacity="0.24"/><stop offset="55%" stop-color="#2b1252" stop-opacity="0.16"/><stop offset="100%" stop-color="#0b0714" stop-opacity="0"/></linearGradient>
      <pattern id="cybWin" width="12" height="14" patternUnits="userSpaceOnUse"><rect x="2" y="2" width="5" height="6" fill="#34d1eb" opacity="0.42"/></pattern>
      <pattern id="cybWinPink" width="14" height="16" patternUnits="userSpaceOnUse"><rect x="3" y="3" width="6" height="5" fill="#e83895" opacity="0.40"/></pattern>
    </defs>
    <rect width="1440" height="900" fill="url(#cybGlow)"/>

    <g stroke="#34d1eb" stroke-width="1" opacity="0.28">
      <line x1="0" y1="740" x2="1440" y2="740"/><line x1="0" y1="774" x2="1440" y2="774"/>
      <line x1="0" y1="818" x2="1440" y2="818"/><line x1="0" y1="872" x2="1440" y2="872"/>
      <line x1="720" y1="700" x2="80" y2="900"/><line x1="720" y1="700" x2="360" y2="900"/>
      <line x1="720" y1="700" x2="720" y2="900"/><line x1="720" y1="700" x2="1080" y2="900"/>
      <line x1="720" y1="700" x2="1360" y2="900"/>
    </g>

    <g>
      <rect x="20" y="610" width="76" height="290" fill="#140a26" stroke="#34d1eb" stroke-width="1" opacity="0.92"/>
      <rect x="28" y="626" width="60" height="220" fill="url(#cybWin)"/>
      <rect x="108" y="510" width="102" height="390" fill="#1b0e36" stroke="#e83895" stroke-width="1.2"/>
      <rect x="120" y="532" width="78" height="280" fill="url(#cybWinPink)"/>
      <line x1="158" y1="452" x2="158" y2="510" stroke="#e83895" stroke-width="2"/>
      <circle cx="158" cy="450" r="3.5" fill="#ff4da6" style="animation:neonPulse 2.4s ease-in-out infinite"/>
      <rect x="220" y="585" width="22" height="108" fill="#120924" stroke="#34d1eb" stroke-width="1.5" style="animation:neonPulse 3.6s ease-in-out infinite"/>
      <line x1="226" y1="600" x2="236" y2="600" stroke="#34d1eb" stroke-width="2"/>
      <line x1="226" y1="618" x2="236" y2="618" stroke="#e83895" stroke-width="2"/>
      <line x1="226" y1="636" x2="236" y2="636" stroke="#34d1eb" stroke-width="2"/>
      <line x1="226" y1="654" x2="236" y2="654" stroke="#f5c238" stroke-width="2"/>
    </g>

    <g>
      <rect x="1158" y="545" width="114" height="355" fill="#1b0e36" stroke="#34d1eb" stroke-width="1.2"/>
      <rect x="1170" y="566" width="90" height="250" fill="url(#cybWin)"/>
      <rect x="1286" y="608" width="98" height="292" fill="#140a26" stroke="#e83895" stroke-width="1.1"/>
      <rect x="1298" y="628" width="74" height="210" fill="url(#cybWinPink)"/>
      <line x1="1215" y1="485" x2="1215" y2="545" stroke="#34d1eb" stroke-width="2"/>
      <circle cx="1215" cy="482" r="3.5" fill="#34d1eb" style="animation:neonPulse 2.8s ease-in-out -0.8s infinite"/>
    </g>

    <g transform="translate(1265,165)" opacity="0.46">
      <circle cx="0" cy="0" r="96" fill="none" stroke="#34d1eb" stroke-width="1.3" stroke-dasharray="18 8 4 8" style="animation:slowSpin 28s linear infinite"/>
      <circle cx="0" cy="0" r="64" fill="none" stroke="#e83895" stroke-width="1.6" stroke-dasharray="10 10" style="animation:slowSpinReverse 20s linear infinite"/>
      <path d="M-112,0 H-80 M80,0 H112 M0,-112 V-80 M0,80 V112" stroke="#34d1eb" stroke-width="1.4"/>
    </g>

    <path d="M28,74 L28,28 L88,28 M1412,826 L1412,872 L1352,872" fill="none" stroke="#e83895" stroke-width="2" opacity="0.42"/>

    <g stroke-width="1.3" stroke-linecap="round">
      <line x1="260" y1="40" x2="246" y2="115" stroke="#34d1eb" style="animation:rainDrop 3.4s linear -0.6s infinite"/>
      <line x1="510" y1="70" x2="496" y2="145" stroke="#e83895" style="animation:rainDrop 3.9s linear -1.9s infinite"/>
      <line x1="740" y1="20" x2="726" y2="95" stroke="#34d1eb" style="animation:rainDrop 3.2s linear -2.7s infinite"/>
      <line x1="990" y1="60" x2="976" y2="135" stroke="#e83895" style="animation:rainDrop 3.7s linear -1.3s infinite"/>
      <line x1="1240" y1="35" x2="1226" y2="110" stroke="#34d1eb" style="animation:rainDrop 3.5s linear -0.5s infinite"/>
      <line x1="410" y1="240" x2="396" y2="315" stroke="#34d1eb" style="animation:rainDrop 3.8s linear -2.8s infinite"/>
      <line x1="1120" y1="230" x2="1106" y2="305" stroke="#e83895" style="animation:rainDrop 3.6s linear -1.4s infinite"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     11. 蒸汽波 (Vaporwave)
     ------------------------------------------------------------------------ */
  vaporwave: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="vapSun" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#ffd166"/><stop offset="48%" stop-color="#ff6b9d"/><stop offset="100%" stop-color="#9b2c9b"/></linearGradient>
      <linearGradient id="vapSky" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#d8b4fe" stop-opacity="0.28"/><stop offset="100%" stop-color="#f6ecfc" stop-opacity="0"/></linearGradient>
      <mask id="vapSlices">
        <rect x="0" y="0" width="1440" height="900" fill="#ffffff"/>
        <rect x="920" y="546" width="320" height="5" fill="#000000"/>
        <rect x="920" y="564" width="320" height="7" fill="#000000"/>
        <rect x="920" y="585" width="320" height="9" fill="#000000"/>
        <rect x="920" y="610" width="320" height="12" fill="#000000"/>
        <rect x="920" y="638" width="320" height="14" fill="#000000"/>
      </mask>
    </defs>
    <rect width="1440" height="560" fill="url(#vapSky)"/>

    <circle cx="1080" cy="560" r="132" fill="url(#vapSun)" mask="url(#vapSlices)" opacity="0.58"/>

    <g stroke="#b83280" stroke-width="1.3" opacity="0.28">
      <line x1="0" y1="680" x2="1440" y2="680"/>
      <line x1="0" y1="704" x2="1440" y2="704"/>
      <line x1="0" y1="734" x2="1440" y2="734"/>
      <line x1="0" y1="772" x2="1440" y2="772"/>
      <line x1="0" y1="820" x2="1440" y2="820"/>
      <line x1="0" y1="876" x2="1440" y2="876"/>
      <line x1="720" y1="680" x2="-180" y2="900"/><line x1="720" y1="680" x2="120" y2="900"/>
      <line x1="720" y1="680" x2="420" y2="900"/><line x1="720" y1="680" x2="720" y2="900"/>
      <line x1="720" y1="680" x2="1020" y2="900"/><line x1="720" y1="680" x2="1320" y2="900"/>
      <line x1="720" y1="680" x2="1620" y2="900"/>
    </g>

    <g style="transform-origin:1360px 890px;animation:gentleSwayAlt 9s ease-in-out infinite" fill="#4f2278" opacity="0.34">
      <path d="M1350,900 C1342,810 1326,720 1296,640 L1312,638 C1344,718 1362,810 1372,900 Z"/>
      <path d="M1302,642 C1252,616 1210,632 1184,664 C1226,650 1262,652 1302,642 Z"/>
      <path d="M1302,642 C1256,592 1212,592 1186,612 C1232,614 1266,626 1302,642 Z"/>
      <path d="M1302,642 C1324,588 1368,582 1404,606 C1362,608 1330,622 1302,642 Z"/>
      <path d="M1302,642 C1348,616 1398,632 1424,666 C1382,650 1344,650 1302,642 Z"/>
    </g>

    <!-- Floating wireframe prism: outer transform separated from inner CSS animation -->
    <g transform="translate(215,185)" opacity="0.48">
      <g style="animation:floatBob 7.5s ease-in-out infinite">
        <polygon points="0,-54 48,14 0,58 -48,14" fill="none" stroke="#2b8db8" stroke-width="2.2"/>
        <line x1="0" y1="-54" x2="0" y2="58" stroke="#b83280" stroke-width="1.6"/>
        <line x1="-48" y1="14" x2="48" y2="14" stroke="#b83280" stroke-width="1.6"/>
      </g>
    </g>
    <g fill="#ffffff" opacity="0.52" style="animation:cloudDrift 18s ease-in-out infinite">
      <rect x="480" y="108" width="140" height="20" rx="10"/>
      <rect x="515" y="96" width="84" height="18" rx="9"/>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     12. 现代科技 (Modern Tech)
     ------------------------------------------------------------------------ */
  'modern-tech': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="techG" width="44" height="44" patternUnits="userSpaceOnUse"><path d="M44 0 L0 0 0 44" fill="none" stroke="#1e66d0" stroke-width="0.6" opacity="0.14"/></pattern>
      <pattern id="techGMajor" width="220" height="220" patternUnits="userSpaceOnUse"><path d="M220 0 L0 0 0 220" fill="none" stroke="#1e66d0" stroke-width="1" opacity="0.16"/></pattern>
    </defs>
    <rect width="1440" height="900" fill="url(#techG)"/>
    <rect width="1440" height="900" fill="url(#techGMajor)"/>

    <g transform="translate(1255,180)" opacity="0.38">
      <circle cx="0" cy="0" r="126" fill="none" stroke="#1e66d0" stroke-width="1.4" stroke-dasharray="14 8" style="animation:slowSpin 42s linear infinite"/>
      <circle cx="0" cy="0" r="92" fill="none" stroke="#0ea5a4" stroke-width="1.6" stroke-dasharray="24 12 4 12" style="animation:slowSpinReverse 28s linear infinite"/>
      <circle cx="0" cy="0" r="52" fill="none" stroke="#4f46e5" stroke-width="1.1"/>
      <path d="M0,0 L0,-92 A92,92 0 0,1 65,-65 Z" fill="#0ea5a4" opacity="0.22" style="animation:slowSpin 10s linear infinite"/>
      <path d="M-142,0 H-110 M110,0 H142 M0,-142 V-110 M0,110 V142" stroke="#1e66d0" stroke-width="1.2"/>
    </g>

    <g fill="none" stroke-linecap="round" stroke-linejoin="round">
      <path d="M0,780 L250,780 L310,720 L580,720 L630,770 L780,770" stroke="#1e66d0" stroke-width="2" opacity="0.20"/>
      <path d="M0,780 L250,780 L310,720 L580,720 L630,770 L780,770" stroke="#0ea5a4" stroke-width="2.4" stroke-dasharray="36 284" opacity="0.72" style="animation:dataPulse 6s linear infinite"/>
      <path d="M0,830 L180,830 L240,770 L420,770" stroke="#4f46e5" stroke-width="1.6" opacity="0.20"/>
      <path d="M0,830 L180,830 L240,770 L420,770" stroke="#1e66d0" stroke-width="2" stroke-dasharray="28 292" opacity="0.65" style="animation:dataPulse 7.5s linear -1.5s infinite"/>
      <path d="M1440,810 L1180,810 L1120,750 L920,750" stroke="#0ea5a4" stroke-width="1.8" opacity="0.24"/>
      <path d="M1440,810 L1180,810 L1120,750 L920,750" stroke="#1e66d0" stroke-width="2.2" stroke-dasharray="32 288" opacity="0.68" style="animation:dataPulse 6.8s linear -0.8s infinite"/>
    </g>
    <g fill="#0ea5a4" opacity="0.58">
      <circle cx="250" cy="780" r="4"/><circle cx="310" cy="720" r="4"/><circle cx="580" cy="720" r="4.5"/>
      <circle cx="1180" cy="810" r="4"/><circle cx="1120" cy="750" r="4.5"/>
    </g>

    <!-- Isometric wireframe cube: outer transform separated from inner CSS animation -->
    <g transform="translate(135,140)" opacity="0.28">
      <g stroke="#1e66d0" stroke-width="1.3" fill="none" style="animation:floatBob 9s ease-in-out infinite">
        <polygon points="0,-34 30,-17 30,17 0,34 -30,17 -30,-17"/>
        <polyline points="-30,-17 0,0 30,-17"/><line x1="0" y1="0" x2="0" y2="34"/>
      </g>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     13. 冒险卡通 (Adventure Cartoon)
     FIXED: Separated outer positioning transform from inner floatBob CSS animation so balloons stay right in place!
     ------------------------------------------------------------------------ */
  adventure: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <g fill="#ffffff" stroke="#b8986a" stroke-width="2" opacity="0.72" style="animation:cloudDrift 18s ease-in-out infinite">
      <path d="M190,148 C182,120 218,104 240,122 C258,96 306,104 312,132 C340,132 346,166 318,172 L204,172 C182,172 178,154 190,148 Z"/>
      <path d="M760,104 C754,84 780,74 796,86 C810,68 844,74 848,94 C868,94 872,118 852,122 L770,122 C754,122 752,108 760,104 Z"/>
    </g>

    <g opacity="0.26">
      <polygon points="880,760 1040,560 1200,760" fill="#7c8f78"/>
      <polygon points="1002,608 1040,560 1078,608 1058,598 1040,612 1022,598" fill="#ffffff"/>
      <polygon points="1080,765 1230,600 1380,765" fill="#637a60"/>
      <polygon points="1196,638 1230,600 1264,638 1246,630 1230,642 1214,630" fill="#ffffff"/>
    </g>

    <path d="M0,768 Q340,674 720,762 T1440,730 L1440,900 L0,900 Z" fill="#5da34d" opacity="0.24"/>
    <path d="M0,828 Q460,752 940,822 T1440,788 L1440,900 L0,900 Z" fill="#3f8034" opacity="0.22"/>

    <path d="M120,860 Q280,785 450,820 T780,795 T1050,828" fill="none" stroke="#9e5b24" stroke-width="3.2" stroke-dasharray="10 9" stroke-linecap="round" opacity="0.44"/>
    <g transform="translate(1062,828)" stroke="#c93b20" stroke-width="5" stroke-linecap="round" opacity="0.62">
      <line x1="-14" y1="-14" x2="14" y2="14"/><line x1="14" y1="-14" x2="-14" y2="14"/>
    </g>

    <!-- Primary striped hot-air balloon: outer transform + inner animation -->
    <g transform="translate(1258,178)" opacity="0.82">
      <g style="animation:floatBob 5.5s ease-in-out infinite">
        <path d="M0,-62 C36,-62 54,-34 50,0 C46,32 22,52 14,64 L-14,64 C-22,52 -46,32 -50,0 C-54,-34 -36,-62 0,-62 Z" fill="#e67e3e" stroke="#5e4329" stroke-width="2.4"/>
        <path d="M0,-62 C18,-62 28,-34 25,0 C22,32 10,52 6,64 L-6,64 C-10,52 -22,32 -25,0 C-28,-34 -18,-62 0,-62 Z" fill="#f7c948" stroke="#5e4329" stroke-width="1.8"/>
        <path d="M-48,-8 Q0,4 48,-8" fill="none" stroke="#238a7a" stroke-width="6" opacity="0.75"/>
        <line x1="-11" y1="64" x2="-9" y2="82" stroke="#5e4329" stroke-width="1.8"/>
        <line x1="11" y1="64" x2="9" y2="82" stroke="#5e4329" stroke-width="1.8"/>
        <rect x="-15" y="82" width="30" height="20" rx="4" fill="#c99320" stroke="#5e4329" stroke-width="2.2"/>
        <line x1="-15" y1="92" x2="15" y2="92" stroke="#5e4329" stroke-width="1.4"/>
      </g>
    </g>

    <!-- Secondary distant hot-air balloon: outer transform + inner animation -->
    <g transform="translate(1118,268) scale(0.55)" opacity="0.58">
      <g style="animation:floatBob 6.8s ease-in-out -1.4s infinite">
        <path d="M0,-58 C34,-58 50,-30 46,0 C42,30 20,48 12,60 L-12,60 C-20,48 -42,30 -46,0 C-50,-30 -34,-58 0,-58 Z" fill="#2e6eb5" stroke="#4f3922" stroke-width="2.6"/>
        <path d="M0,-58 C14,-58 22,-30 20,0 C18,30 8,48 4,60 L-4,60 C-8,48 -18,30 -20,0 C-22,-30 -14,-58 0,-58 Z" fill="#fdf6e3" stroke="#4f3922" stroke-width="1.8"/>
        <line x1="-9" y1="60" x2="-7" y2="76" stroke="#4f3922" stroke-width="2"/>
        <line x1="9" y1="60" x2="7" y2="76" stroke="#4f3922" stroke-width="2"/>
        <rect x="-13" y="76" width="26" height="17" rx="3" fill="#c99320" stroke="#4f3922" stroke-width="2.2"/>
      </g>
    </g>
  </svg>`,

  /* ------------------------------------------------------------------------
     14. 奇幻二次元 (Anime Fantasy)
     ------------------------------------------------------------------------ */
  'anime-fantasy': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="afRibbon" x1="0%" y1="0%" x2="100%" y2="0%"><stop offset="0%" stop-color="#6e3cc9" stop-opacity="0"/><stop offset="35%" stop-color="#8b5cf6" stop-opacity="0.22"/><stop offset="65%" stop-color="#38bdf8" stop-opacity="0.20"/><stop offset="100%" stop-color="#ec4899" stop-opacity="0"/></linearGradient>
      <linearGradient id="afCrystal" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#a78bfa"/><stop offset="100%" stop-color="#38bdf8"/></linearGradient>
    </defs>
    <path d="M-40,320 C280,190 560,410 920,250 C1140,150 1320,240 1480,180" fill="none" stroke="url(#afRibbon)" stroke-width="46" stroke-linecap="round" style="animation:auroraFlow 14s ease-in-out infinite"/>
    <path d="M-40,640 C320,540 680,710 1080,580 C1240,528 1360,570 1480,520" fill="none" stroke="url(#afRibbon)" stroke-width="32" stroke-linecap="round" style="animation:auroraFlow 17s ease-in-out -2s infinite"/>

    <g transform="translate(1238,186)" opacity="0.46">
      <g style="animation:slowSpin 44s linear infinite">
        <circle cx="0" cy="0" r="128" fill="none" stroke="#6e3cc9" stroke-width="2" stroke-dasharray="14 6 3 6"/>
        <circle cx="0" cy="0" r="112" fill="none" stroke="#8b5cf6" stroke-width="1.2"/>
        <polygon points="0,-108 93,54 -93,54" fill="none" stroke="#2e8bc0" stroke-width="1.8"/>
        <polygon points="0,108 93,-54 -93,-54" fill="none" stroke="#c74c8c" stroke-width="1.8"/>
      </g>
      <g style="animation:slowSpinReverse 28s linear infinite">
        <circle cx="0" cy="0" r="66" fill="none" stroke="#6e3cc9" stroke-width="1.5" stroke-dasharray="6 8"/>
        <polygon points="0,-58 41,-41 58,0 41,41 0,58 -41,41 -58,0 -41,-41" fill="none" stroke="#38bdf8" stroke-width="1.4"/>
      </g>
      <circle cx="0" cy="0" r="16" fill="url(#afCrystal)" opacity="0.42"/>
    </g>

    <!-- Floating crystal sky island: outer transform separated from inner CSS animation -->
    <g transform="translate(182,730)" opacity="0.62">
      <g style="animation:floatBob 7.2s ease-in-out infinite">
        <path d="M-110,0 Q0,-22 110,0 L72,48 L22,92 L-16,66 L-64,84 Z" fill="#8270b8" opacity="0.42"/>
        <path d="M-112,0 Q0,-24 112,0 Q0,14 -112,0 Z" fill="#68b5a6" opacity="0.68"/>
        <polygon points="-32,-6 -18,-56 -4,-6" fill="url(#afCrystal)" stroke="#ffffff" stroke-width="1"/>
        <polygon points="-8,-4 8,-74 24,-4" fill="url(#afCrystal)" stroke="#ffffff" stroke-width="1.2"/>
        <polygon points="20,-6 32,-42 44,-6" fill="#c084fc" stroke="#ffffff" stroke-width="1"/>
        <path d="M46,6 L46,120" stroke="#7dd3fc" stroke-width="6" stroke-linecap="round" opacity="0.48"/>
        <path d="M-54,18 C-62,48 -58,76 -66,102" fill="none" stroke="#6e3cc9" stroke-width="1.5" opacity="0.45"/>
      </g>
    </g>

    ${fourPointStar(1092, 118, 12, '#8b5cf6', 3.4, 0)}
    ${fourPointStar(1372, 268, 10, '#38bdf8', 4.1, 1.3)}
    ${fourPointStar(292, 168, 11, '#c74c8c', 3.8, 0.7)}
    ${fourPointStar(480, 240, 8, '#8b5cf6', 4.5, 2.0)}
    ${fourPointStar(940, 680, 10, '#38bdf8', 3.6, 1.1)}
    <path d="M0,796 Q420,715 840,798 T1440,750 L1440,900 L0,900 Z" fill="#6e3cc9" opacity="0.10"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     15. 萌系Q版 (Cute Chibi)
     ------------------------------------------------------------------------ */
  chibi: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <g fill="none" stroke-linecap="round" opacity="0.42">
      <path d="M120,830 A290,290 0 0,1 700,830" stroke="#f7a1bd" stroke-width="16"/>
      <path d="M138,830 A272,272 0 0,1 682,830" stroke="#ffd29d" stroke-width="16"/>
      <path d="M156,830 A254,254 0 0,1 664,830" stroke="#fff0a6" stroke-width="16"/>
      <path d="M174,830 A236,236 0 0,1 646,830" stroke="#b8ebd0" stroke-width="16"/>
      <path d="M192,830 A218,218 0 0,1 628,830" stroke="#b5dff7" stroke-width="16"/>
    </g>

    <g fill="#ffffff" stroke="#f2b8cc" stroke-width="2.2" opacity="0.88" style="animation:cloudDrift 16s ease-in-out infinite">
      <path d="M1080,145 C1070,115 1108,96 1134,114 C1154,86 1206,94 1212,126 C1244,126 1252,164 1220,172 L1096,172 C1072,172 1066,154 1080,145 Z"/>
      <circle cx="1142" cy="144" r="3.2" fill="#d44874" stroke="none"/>
      <circle cx="1174" cy="144" r="3.2" fill="#d44874" stroke="none"/>
      <ellipse cx="1133" cy="150" rx="5.5" ry="3" fill="#ffb8ce" stroke="none"/>
      <ellipse cx="1183" cy="150" rx="5.5" ry="3" fill="#ffb8ce" stroke="none"/>
      <path d="M1152,148 Q1158,155 1164,148" fill="none" stroke="#d44874" stroke-width="2" stroke-linecap="round"/>
    </g>
    <g fill="#ffffff" stroke="#bfe0f5" stroke-width="2" opacity="0.80" style="animation:cloudDrift 20s ease-in-out -2.5s infinite">
      <path d="M240,132 C232,110 262,96 282,110 C298,88 336,94 340,118 C364,118 368,146 346,152 L252,152 C234,152 230,138 240,132 Z"/>
    </g>

    <g>
      <path d="M1310,256 C1310,244 1294,240 1290,252 C1286,240 1270,244 1270,256 C1270,270 1290,282 1290,282 C1290,282 1310,270 1310,256 Z" fill="#f78fb3" opacity="0.72" style="transform-origin:1290px 262px;animation:heartFloat 5.2s ease-in-out infinite"/>
      <path d="M188,266 C188,256 175,253 172,262 C169,253 156,256 156,266 C156,278 172,288 172,288 C172,288 188,278 188,266 Z" fill="#ff9eb8" opacity="0.68" style="transform-origin:172px 270px;animation:heartFloat 6.0s ease-in-out -1.4s infinite"/>
      <path d="M1040,700 C1040,691 1028,688 1025,696 C1022,688 1010,691 1010,700 C1010,711 1025,720 1025,720 C1025,720 1040,711 1040,700 Z" fill="#b8a1f5" opacity="0.65" style="transform-origin:1025px 704px;animation:heartFloat 5.6s ease-in-out -2.2s infinite"/>
    </g>
    ${fourPointStar(990, 140, 12, '#ffd166', 3.4, 0.4)}
    ${fourPointStar(1345, 160, 9, '#f78fb3', 4.0, 1.8)}
    ${fourPointStar(430, 175, 10, '#7cc6f2', 3.8, 1.0)}
    ${fourPointStar(1240, 690, 11, '#ffd166', 3.5, 2.3)}

    <path d="M0,796 Q360,722 720,790 T1440,758 L1440,900 L0,900 Z" fill="#f7b2c8" opacity="0.28"/>
    <path d="M0,842 Q440,786 920,840 T1440,812 L1440,900 L0,900 Z" fill="#f294b4" opacity="0.22"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     16. 像素艺术 (8-Bit Pixel Art)
     ------------------------------------------------------------------------ */
  'pixel-art': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" shape-rendering="crispEdges" style="width:100%;height:100%">
    <defs>
      <pattern id="pxTurf" width="32" height="32" patternUnits="userSpaceOnUse">
        <rect x="0" y="0" width="16" height="16" fill="#4aa366" opacity="0.24"/>
        <rect x="16" y="16" width="16" height="16" fill="#3a8f55" opacity="0.22"/>
      </pattern>
    </defs>

    <g style="animation:cloudDrift 18s steps(18,end) infinite" opacity="0.92">
      ${pixelCloud(160, 86, 14)}
      ${pixelCloud(780, 68, 12)}
    </g>
    <g style="animation:cloudDrift 22s steps(20,end) -3s infinite" opacity="0.86">
      ${pixelCloud(1060, 146, 14)}
    </g>

    <!-- Floating retro golden "?" pixel block: outer transform + inner animation -->
    <g transform="translate(1260,96)" opacity="0.72">
      <g style="animation:floatBob 3.8s steps(6,end) infinite">
        <rect x="0" y="0" width="48" height="48" fill="#f2b82e"/>
        <rect x="0" y="0" width="48" height="6" fill="#ffe47a"/>
        <rect x="0" y="42" width="48" height="6" fill="#b87914"/>
        <rect x="42" y="0" width="6" height="48" fill="#b87914"/>
        <rect x="16" y="10" width="16" height="6" fill="#fffdf0"/>
        <rect x="26" y="16" width="6" height="10" fill="#fffdf0"/>
        <rect x="20" y="24" width="6" height="6" fill="#fffdf0"/>
        <rect x="20" y="34" width="6" height="6" fill="#fffdf0"/>
      </g>
    </g>

    <g fill="#5cb874" opacity="0.28">
      <rect x="0" y="760" width="360" height="50"/><rect x="40" y="730" width="240" height="30"/>
      <rect x="1020" y="750" width="420" height="60"/><rect x="1100" y="720" width="260" height="30"/>
    </g>

    <g transform="translate(86,652)" opacity="0.62">
      <rect x="0" y="0" width="16" height="16" fill="#7c8b96"/><rect x="32" y="0" width="16" height="16" fill="#7c8b96"/>
      <rect x="64" y="0" width="16" height="16" fill="#7c8b96"/><rect x="96" y="0" width="16" height="16" fill="#7c8b96"/>
      <rect x="128" y="0" width="16" height="16" fill="#7c8b96"/>
      <rect x="0" y="16" width="144" height="124" fill="#95a5b0"/>
      <rect x="128" y="16" width="16" height="124" fill="#758591"/>
      <rect x="44" y="-44" width="56" height="60" fill="#a8b7c2"/>
      <rect x="44" y="-56" width="12" height="12" fill="#7c8b96"/><rect x="66" y="-56" width="12" height="12" fill="#7c8b96"/><rect x="88" y="-56" width="12" height="12" fill="#7c8b96"/>
      <rect x="68" y="-92" width="6" height="36" fill="#4d5c66"/>
      <rect x="74" y="-92" width="28" height="14" fill="#d93b32"/>
      <rect x="102" y="-88" width="10" height="8" fill="#d93b32"/>
      <rect x="52" y="88" width="40" height="52" fill="#32414a"/>
      <rect x="58" y="78" width="28" height="10" fill="#32414a"/>
      <rect x="18" y="42" width="14" height="20" fill="#32414a"/><rect x="110" y="42" width="14" height="20" fill="#32414a"/>
    </g>

    <g transform="translate(1220,664)" opacity="0.62">
      <rect x="28" y="88" width="16" height="38" fill="#7c5432"/>
      <rect x="28" y="0" width="16" height="16" fill="#237d4c"/>
      <rect x="16" y="16" width="40" height="22" fill="#237d4c"/>
      <rect x="6" y="38" width="60" height="24" fill="#2d945c"/>
      <rect x="-4" y="62" width="80" height="26" fill="#237d4c"/>
    </g>
    <g transform="translate(1322,692) scale(0.78)" opacity="0.54">
      <rect x="28" y="88" width="16" height="38" fill="#7c5432"/>
      <rect x="28" y="0" width="16" height="16" fill="#237d4c"/>
      <rect x="16" y="16" width="40" height="22" fill="#237d4c"/>
      <rect x="6" y="38" width="60" height="24" fill="#2d945c"/>
      <rect x="-4" y="62" width="80" height="26" fill="#237d4c"/>
    </g>

    <rect x="0" y="810" width="1440" height="90" fill="url(#pxTurf)"/>
    <rect x="0" y="790" width="1440" height="20" fill="#237d4c" opacity="0.34"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     17. 埃及壁画 (Egyptian Mural)
     ------------------------------------------------------------------------ */
  egyptian: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="egFrieze" width="64" height="24" patternUnits="userSpaceOnUse">
        <path d="M0,20 L16,4 L32,20 L48,4 L64,20" fill="none" stroke="#9c6a2b" stroke-width="1.6" opacity="0.28"/>
        <circle cx="16" cy="14" r="2.5" fill="#1d5680" opacity="0.32"/>
        <circle cx="48" cy="14" r="2.5" fill="#9c3c28" opacity="0.32"/>
      </pattern>
    </defs>
    <rect x="0" y="16" width="1440" height="24" fill="url(#egFrieze)"/>
    <line x1="0" y1="14" x2="1440" y2="14" stroke="#9c6a2b" stroke-width="1.4" opacity="0.28"/>
    <line x1="0" y1="42" x2="1440" y2="42" stroke="#1d5680" stroke-width="1.4" opacity="0.24"/>

    <g transform="translate(1150,148)" opacity="0.52">
      <path d="M-38,0 C-98,-26 -175,-20 -238,-4 C-188,8 -118,12 -42,10 Z" fill="#1d5680"/>
      <path d="M-40,12 C-96,12 -162,18 -216,32 C-160,36 -100,28 -42,22 Z" fill="#c98d28"/>
      <path d="M-38,24 C-88,28 -142,38 -184,52 C-132,50 -84,40 -38,32 Z" fill="#3c7056"/>
      <path d="M38,0 C98,-26 175,-20 238,-4 C188,8 118,12 42,10 Z" fill="#1d5680"/>
      <path d="M40,12 C96,12 162,18 216,32 C160,36 100,28 42,22 Z" fill="#c98d28"/>
      <path d="M38,24 C88,28 142,38 184,52 C132,50 84,40 38,32 Z" fill="#3c7056"/>
      <circle cx="0" cy="10" r="34" fill="#c98d28" stroke="#9c3c28" stroke-width="3" style="transform-origin:0 10px;animation:sunShimmer 8s ease-in-out infinite"/>
      <circle cx="0" cy="10" r="24" fill="none" stroke="#f4e6c8" stroke-width="1.4" opacity="0.7"/>
    </g>

    <g transform="translate(168,142)" fill="none" stroke="#1d5680" stroke-width="3.2" stroke-linecap="round" opacity="0.32">
      <path d="M-56,-14 Q0,-34 58,-12"/>
      <path d="M-46,4 Q0,-22 48,4 Q0,24 -46,4 Z"/>
      <circle cx="0" cy="3" r="10" fill="#1d5680"/>
      <path d="M0,18 L-6,46 M14,16 Q26,38 42,40 C48,40 48,30 40,30"/>
    </g>

    <g opacity="0.42">
      <polygon points="80,845 310,555 540,845" fill="#d4a050"/>
      <polygon points="310,555 540,845 365,845" fill="#a6722d"/>
      <polygon points="390,845 570,635 750,845" fill="#c79142"/>
      <polygon points="570,635 750,845 612,845" fill="#996524"/>
      <polygon points="650,845 765,715 880,845" fill="#ba8338"/>
      <polygon points="948,845 958,645 972,625 986,645 996,845" fill="#a87430"/>
    </g>

    <g style="transform-origin:1320px 890px;animation:gentleSway 9s ease-in-out infinite" opacity="0.48">
      <path d="M1290,880 Q1285,780 1272,700" fill="none" stroke="#3c7056" stroke-width="3.2"/>
      <path d="M1272,700 L1246,668 M1272,700 L1260,662 M1272,700 L1274,660 M1272,700 L1288,664 M1272,700 L1300,672" stroke="#3c7056" stroke-width="2" stroke-linecap="round"/>
      <path d="M1346,880 Q1354,765 1364,672" fill="none" stroke="#3c7056" stroke-width="3.6"/>
      <path d="M1364,672 L1336,638 M1364,672 L1350,630 M1364,672 L1366,628 M1364,672 L1382,634 M1364,672 L1396,644" stroke="#3c7056" stroke-width="2.2" stroke-linecap="round"/>
    </g>

    <path d="M-40,846 Q20,826 80,846 T200,846 T320,846 T440,846 T560,846 T680,846 T800,846 T920,846 T1040,846 T1160,846 T1280,846 T1400,846 T1520,846 L1520,900 L-40,900 Z" fill="#1d5680" opacity="0.28" style="animation:waveDrift 11s ease-in-out infinite"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     18. WinXP (WinXP Luna Bliss)
     ------------------------------------------------------------------------ */
  winxp: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <linearGradient id="xpSky" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#3a75c4" stop-opacity="0.52"/><stop offset="62%" stop-color="#8bb8e8" stop-opacity="0.32"/><stop offset="100%" stop-color="#dcebfa" stop-opacity="0.06"/></linearGradient>
      <linearGradient id="xpHill1" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#6db84b"/><stop offset="100%" stop-color="#438732"/></linearGradient>
      <linearGradient id="xpHill2" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#58a33c"/><stop offset="100%" stop-color="#346e26"/></linearGradient>
    </defs>
    <rect width="1440" height="720" fill="url(#xpSky)"/>

    <g fill="#ffffff" opacity="0.72" style="animation:cloudDrift 22s ease-in-out infinite">
      <ellipse cx="260" cy="140" rx="115" ry="34"/><ellipse cx="215" cy="126" rx="68" ry="32"/><ellipse cx="315" cy="128" rx="64" ry="28"/>
      <ellipse cx="1090" cy="168" rx="145" ry="38"/><ellipse cx="1028" cy="148" rx="82" ry="36"/><ellipse cx="1155" cy="152" rx="76" ry="32"/>
    </g>
    <g fill="#ffffff" opacity="0.48" style="animation:cloudDrift 28s ease-in-out -4s infinite">
      <ellipse cx="690" cy="210" rx="120" ry="26"/><ellipse cx="645" cy="198" rx="64" ry="24"/><ellipse cx="745" cy="202" rx="58" ry="20"/>
    </g>

    <path d="M0,722 Q370,588 810,710 T1440,672 L1440,900 L0,900 Z" fill="url(#xpHill1)" opacity="0.36"/>
    <path d="M0,722 Q370,588 810,710 T1440,672" fill="none" stroke="#b6eb8a" stroke-width="3" opacity="0.38"/>
    <path d="M0,796 Q470,692 980,794 T1440,750 L1440,900 L0,900 Z" fill="url(#xpHill2)" opacity="0.32"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     19. 1999 (Reverse: 1999)
     FIXED: Continuous upward reverse-rain polygons with staggered negative delays so rain never vanishes!
     ------------------------------------------------------------------------ */
  '1999': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="r99Glow" cx="84%" cy="18%" r="48%"><stop offset="0%" stop-color="#d4a24c" stop-opacity="0.24"/><stop offset="55%" stop-color="#6b4423" stop-opacity="0.10"/><stop offset="100%" stop-color="#13100d" stop-opacity="0"/></radialGradient>
      <radialGradient id="r99Left" cx="14%" cy="82%" r="46%"><stop offset="0%" stop-color="#3d6b5e" stop-opacity="0.20"/><stop offset="60%" stop-color="#b84a39" stop-opacity="0.06"/><stop offset="100%" stop-color="#13100d" stop-opacity="0"/></radialGradient>
      <linearGradient id="r99Rain" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#fff0cc" stop-opacity="0.95"/><stop offset="45%" stop-color="#e8c274" stop-opacity="0.65"/><stop offset="100%" stop-color="#e8c274" stop-opacity="0"/></linearGradient>
      <pattern id="r99Grid" width="72" height="72" patternUnits="userSpaceOnUse"><path d="M72 0 L0 0 0 72" fill="none" stroke="#c99a4b" stroke-width="0.5" opacity="0.08"/></pattern>
    </defs>
    <rect width="1440" height="900" fill="url(#r99Grid)"/>
    <rect width="1440" height="900" fill="url(#r99Glow)"/>
    <rect width="1440" height="900" fill="url(#r99Left)"/>
    <rect x="24" y="22" width="1392" height="856" fill="none" stroke="#c99a4b" stroke-width="0.9" opacity="0.20"/>
    <path d="M24,62 L64,62 M64,22 L64,62 M1376,22 L1376,62 L1416,62 M24,838 L64,838 L64,878 M1376,878 L1376,838 L1416,838" fill="none" stroke="#d4a24c" stroke-width="1.3" opacity="0.34"/>
    <g transform="translate(1245,175)">
      <g style="animation:slowSpin 68s linear infinite" opacity="0.48">
        <circle cx="0" cy="0" r="142" fill="none" stroke="#d4a24c" stroke-width="1.4" stroke-dasharray="14 6 2 6"/>
        <circle cx="0" cy="0" r="118" fill="none" stroke="#c99a4b" stroke-width="1.1"/>
        <polygon points="0,-116 100,58 -100,58" fill="none" stroke="#c99a4b" stroke-width="1.1" opacity="0.65"/>
        <polygon points="0,116 100,-58 -100,-58" fill="none" stroke="#c2523e" stroke-width="1" opacity="0.52"/>
        <line x1="-152" y1="0" x2="152" y2="0" stroke="#d4a24c" stroke-width="0.9" opacity="0.5"/>
        <line x1="0" y1="-152" x2="0" y2="152" stroke="#d4a24c" stroke-width="0.9" opacity="0.5"/>
        <circle cx="0" cy="-118" r="5" fill="#e8c274"/>
        <circle cx="118" cy="0" r="4" fill="#c2523e"/>
        <circle cx="0" cy="118" r="5" fill="#e8c274"/>
        <circle cx="-118" cy="0" r="4" fill="#4b8a78"/>
      </g>
      <g style="animation:slowSpinReverse 42s linear infinite" opacity="0.44">
        <circle cx="0" cy="0" r="82" fill="none" stroke="#e8c274" stroke-width="1.6" stroke-dasharray="4 10"/>
      </g>
      <path d="M12,-28 A30,30 0 1,0 12,28 A22,22 0 1,1 12,-28 Z" fill="#e8c274" opacity="0.42"/>
      <polygon points="0,-16 16,0 0,16 -16,0" fill="none" stroke="#f0c97a" stroke-width="1.4" opacity="0.58"/>
    </g>

    <!-- Continuous upward-rising golden "The Storm" reverse raindrops (暴雨逆升雨丝) -->
    <g opacity="0.72">
      ${reverseRainStreak(122, 810, 74, 5.2, 0.4)}
      ${reverseRainStreak(208, 845, 62, 6.0, 2.3)}
      ${reverseRainStreak(336, 825, 68, 4.8, 3.8)}
      ${reverseRainStreak(468, 855, 58, 5.6, 1.5)}
      ${reverseRainStreak(960, 840, 64, 5.4, 4.1)}
      ${reverseRainStreak(1082, 820, 76, 5.8, 0.9)}
      ${reverseRainStreak(1196, 845, 62, 6.4, 2.9)}
      ${reverseRainStreak(1338, 830, 82, 5.0, 1.8)}
    </g>

    <g fill="#211a13" opacity="0.72">
      <rect x="1256" y="690" width="38" height="160"/>
      <polygon points="1252,690 1275,638 1298,690"/>
      <circle cx="1275" cy="726" r="11" fill="#d4a24c" opacity="0.36"/>
    </g>
    <path d="M0,790 Q340,735 720,780 T1440,745 L1440,900 L0,900 Z" fill="#1e1812" opacity="0.76"/>
    <path d="M0,825 Q420,775 880,825 T1440,795" fill="none" stroke="#c99a4b" stroke-width="1.1" opacity="0.28"/>
    <circle cx="148" cy="770" r="46" fill="none" stroke="#c99a4b" stroke-width="1" stroke-dasharray="4 6" opacity="0.30"/>
    <circle cx="148" cy="770" r="6" fill="#c2523e" opacity="0.48"/>
  </svg>`,

  /* ------------------------------------------------------------------------
     20. 波普艺术 (Pop Art)
     ------------------------------------------------------------------------ */
  'pop-art': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="popCyanDots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="5" cy="5" r="2.6" fill="#00b4d8" opacity="0.34"/></pattern>
      <pattern id="popPinkDots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="5" cy="5" r="2.6" fill="#ff1e7a" opacity="0.28"/></pattern>
      <pattern id="popYellowDots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="6" cy="6" r="3.0" fill="#ffb800" opacity="0.34"/></pattern>
      <pattern id="popStripe" width="16" height="16" patternUnits="userSpaceOnUse" patternTransform="rotate(-35)"><line x1="0" y1="0" x2="0" y2="16" stroke="#0057e7" stroke-width="3.5" opacity="0.22"/></pattern>
    </defs>

    <polygon points="0,0 440,0 320,260 0,210" fill="url(#popYellowDots)"/>
    <polygon points="1010,0 1440,0 1440,360 1110,280" fill="url(#popCyanDots)"/>
    <polygon points="0,590 420,660 350,900 0,900" fill="url(#popPinkDots)"/>
    <polygon points="1040,610 1440,540 1440,900 960,900" fill="url(#popStripe)"/>

    <g stroke="#111111" stroke-width="2.6" opacity="0.16">
      <line x1="0" y1="210" x2="320" y2="260"/><line x1="320" y1="260" x2="440" y2="0"/>
      <line x1="1010" y1="0" x2="1110" y2="280"/><line x1="1110" y1="280" x2="1440" y2="360"/>
    </g>

    <g transform="translate(1265,165)">
      <g style="animation:popBounce 6.5s ease-in-out infinite">
        <polygon points="0,-108 26,-44 96,-72 52,-14 114,26 42,32 62,98 6,52 -42,102 -36,34 -106,36 -48,-8 -92,-62 -24,-40" fill="#111111" transform="translate(8,8)" opacity="0.88"/>
        <polygon points="0,-108 26,-44 96,-72 52,-14 114,26 42,32 62,98 6,52 -42,102 -36,34 -106,36 -48,-8 -92,-62 -24,-40" fill="#ffd600" stroke="#111111" stroke-width="3.2" stroke-linejoin="miter"/>
        <polygon points="0,-64 15,-26 56,-42 30,-8 66,15 24,18 36,56 4,30 -24,58 -20,20 -62,21 -28,-4 -54,-36 -14,-23" fill="#ff1e7a" stroke="#111111" stroke-width="2.4"/>
        <polygon points="-8,-26 8,-26 5,6 -5,6" fill="#ffffff" stroke="#111111" stroke-width="2"/>
        <circle cx="0" cy="18" r="6" fill="#ffffff" stroke="#111111" stroke-width="2"/>
      </g>
    </g>

    <g transform="translate(168,756)">
      <circle cx="8" cy="8" r="78" fill="#111111" opacity="0.85"/>
      <circle cx="0" cy="0" r="78" fill="#0057e7" stroke="#111111" stroke-width="3.2"/>
      <circle cx="0" cy="0" r="54" fill="#ffffff" stroke="#111111" stroke-width="2.8"/>
      <circle cx="0" cy="0" r="32" fill="#ffd600" stroke="#111111" stroke-width="2.6"/>
      <circle cx="0" cy="0" r="14" fill="#ff1e7a" stroke="#111111" stroke-width="2.2"/>
      <!-- Lightning bolt: outer transform + inner animation -->
      <g transform="translate(76,-34)">
        <g style="animation:floatBob 5s ease-in-out infinite">
          <polygon points="10,-46 -18,4 4,4 -14,52 30,-8 8,-8" fill="#111111" transform="translate(5,5)"/>
          <polygon points="10,-46 -18,4 4,4 -14,52 30,-8 8,-8" fill="#00c4ff" stroke="#111111" stroke-width="2.8" stroke-linejoin="miter"/>
        </g>
      </g>
    </g>

    <!-- Bottom-right speech bubble: outer transform + inner animation -->
    <g transform="translate(1248,752)">
      <g style="animation:collageDrift 8s ease-in-out infinite">
        <path d="M-86,-42 H76 C92,-42 104,-30 104,-14 V24 C104,40 92,52 76,52 H-12 L-48,84 L-40,52 H-86 C-102,52 -114,40 -114,24 V-14 C-114,-30 -102,-42 -86,-42 Z" fill="#111111" transform="translate(7,7)"/>
        <path d="M-86,-42 H76 C92,-42 104,-30 104,-14 V24 C104,40 92,52 76,52 H-12 L-48,84 L-40,52 H-86 C-102,52 -114,40 -114,24 V-14 C-114,-30 -102,-42 -86,-42 Z" fill="#ffffff" stroke="#111111" stroke-width="3"/>
        <circle cx="-42" cy="5" r="11" fill="#ff1e7a" stroke="#111111" stroke-width="2.4"/>
        <circle cx="-4" cy="5" r="11" fill="#ffd600" stroke="#111111" stroke-width="2.4"/>
        <circle cx="34" cy="5" r="11" fill="#0057e7" stroke="#111111" stroke-width="2.4"/>
      </g>
    </g>

    <g stroke="#111111" stroke-width="2.2">
      <polygon points="94,92 102,112 124,114 107,128 112,149 94,137 76,149 81,128 64,114 86,112" fill="#ff1e7a" style="transform-origin:94px 120px;animation:popBounce 5.4s ease-in-out -1s infinite"/>
      <polygon points="1095,675 1101,689 1116,690 1104,700 1108,715 1095,706 1082,715 1086,700 1074,690 1089,689" fill="#ffd600" style="transform-origin:1095px 695px;animation:popBounce 6.2s ease-in-out -2s infinite"/>
    </g>
  </svg>`,
};

export const ThemeStage: React.FC<ThemeStageProps> = ({ theme }) => {
  return (
    <div aria-hidden="true" style={{ position: 'fixed', inset: 0, pointerEvents: 'none', overflow: 'hidden', zIndex: 0 }}>
      <svg width="0" height="0" style={{ position: 'absolute' }}>
        <defs>
          <linearGradient id="svg-ink-grad" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="var(--ink-primary-start)" />
            <stop offset="100%" stopColor="var(--ink-primary-end)" />
          </linearGradient>
          <linearGradient id="svg-ink-muted" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="var(--ink-muted-start)" />
            <stop offset="100%" stopColor="var(--ink-muted-end)" />
          </linearGradient>
          <linearGradient id="svg-ink-accent" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="var(--ink-accent-start)" />
            <stop offset="100%" stopColor="var(--ink-accent-end)" />
          </linearGradient>
        </defs>
      </svg>
      <div style={{ width: '100%', height: '100%' }} dangerouslySetInnerHTML={{ __html: STAGE_SVG[theme] }} />
    </div>
  );
};
