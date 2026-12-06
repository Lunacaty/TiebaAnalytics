import React from 'react';
import type { ActiveThemeId } from './registry';

interface ThemeStageProps {
  theme: ActiveThemeId;
}

/**
 * Full-canvas, multi-zone animated SVG ambient stage for ALL 19 themes.
 * Uses raw SVG markup keyed by theme id so every theme has bespoke layered artwork.
 */
const STAGE_SVG: Record<ActiveThemeId, string> = {
  jasmine: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><radialGradient id="jasG1" cx="86%" cy="14%" r="52%"><stop offset="0%" stop-color="#c2e8ce" stop-opacity="0.62"/><stop offset="100%" stop-color="#f3f8f1" stop-opacity="0"/></radialGradient><radialGradient id="jasG2" cx="14%" cy="88%" r="48%"><stop offset="0%" stop-color="#d2eedb" stop-opacity="0.58"/><stop offset="100%" stop-color="#f3f8f1" stop-opacity="0"/></radialGradient><linearGradient id="jasLeaf" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="#58ab80"/><stop offset="100%" stop-color="#1f6445"/></linearGradient></defs>
    <rect width="1440" height="900" fill="url(#jasG1)"/><rect width="1440" height="900" fill="url(#jasG2)"/>
    <path d="M0,785 Q320,695 660,768 T1440,730 L1440,900 L0,900 Z" fill="#2d7a57" opacity="0.09"/>
    <path d="M0,835 Q420,760 880,825 T1440,795 L1440,900 L0,900 Z" fill="#1e5c40" opacity="0.11"/>
    <g style="transform-origin:140px 860px;animation:gentleSway 9.5s ease-in-out infinite" opacity="0.48"><path d="M-10,880 C120,810 210,730 340,655" fill="none" stroke="#2c7855" stroke-width="3"/><path d="M135,792 C110,735 150,702 188,735 C178,770 158,786 135,792 Z" fill="url(#jasLeaf)"/><circle cx="328" cy="660" r="18" fill="#ffffff" stroke="#9cd3b4" stroke-width="2"/></g>
    <g style="transform-origin:1380px 70px;animation:gentleSway 8s ease-in-out infinite" opacity="0.54"><path d="M1440,18 C1305,62 1210,145 1095,255" fill="none" stroke="#2c7855" stroke-width="3.2"/><path d="M1265,112 C1212,72 1170,80 1152,120 C1198,132 1234,128 1265,112 Z" fill="url(#jasLeaf)"/><circle cx="1118" cy="236" r="20" fill="#ffffff" stroke="#9cd3b4" stroke-width="2"/></g>
  </svg>`,
  hydrangea: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><radialGradient id="hydH1" cx="84%" cy="18%" r="48%"><stop offset="0%" stop-color="#b0d3fa" stop-opacity="0.62"/><stop offset="100%" stop-color="#eef5fc" stop-opacity="0"/></radialGradient><radialGradient id="hydH2" cx="18%" cy="84%" r="46%"><stop offset="0%" stop-color="#c5defc" stop-opacity="0.60"/><stop offset="100%" stop-color="#eef5fc" stop-opacity="0"/></radialGradient></defs>
    <rect width="1440" height="900" fill="url(#hydH1)"/><rect width="1440" height="900" fill="url(#hydH2)"/>
    <path d="M0,780 Q360,715 720,775 T1440,740 L1440,900 L0,900 Z" fill="#4d8ed6" opacity="0.10"/>
    <circle cx="1260" cy="175" r="78" fill="#8cbcf0" opacity="0.34"/><circle cx="190" cy="790" r="82" fill="#7db1eb" opacity="0.32"/>
  </svg>`,
  'ink-wash': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><linearGradient id="inkM1" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#4c4741" stop-opacity="0.26"/><stop offset="100%" stop-color="#f4efe6" stop-opacity="0"/></linearGradient></defs>
    <path d="M0,745 Q280,570 540,680 T1060,630 T1440,700 L1440,900 L0,900 Z" fill="url(#inkM1)"/>
    <rect x="1312" y="68" width="44" height="44" rx="4" fill="#9e3328" opacity="0.18"/>
    <circle cx="1185" cy="225" r="145" fill="#3a352f" style="animation:inkRipple 10s ease-in-out infinite"/>
  </svg>`,
  'snow-night': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><radialGradient id="moonH" cx="86%" cy="15%" r="40%"><stop offset="0%" stop-color="#9cc8f7" stop-opacity="0.38"/><stop offset="100%" stop-color="#081121" stop-opacity="0"/></radialGradient></defs>
    <rect width="1440" height="900" fill="url(#moonH)"/><circle cx="1240" cy="138" r="46" fill="#dcebfa" opacity="0.30"/>
    <path d="M0,760 Q320,680 680,748 T1440,708 L1440,900 L0,900 Z" fill="#132645" opacity="0.82"/>
  </svg>`,
  sketch: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><pattern id="dotG" width="28" height="28" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.2" fill="#8b95a8" opacity="0.30"/></pattern></defs>
    <rect width="1440" height="900" fill="url(#dotG)"/>
    <path d="M0,785 Q340,715 700,780 T1440,748" fill="none" stroke="#3c8c6c" stroke-width="2.8" opacity="0.40"/>
    <circle cx="1285" cy="120" r="32" fill="#f7e29c" stroke="#3565a8" stroke-width="2.4" stroke-dasharray="7 4" opacity="0.45"/>
  </svg>`,
  collage: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <pattern id="colRedDots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="4" cy="4" r="2.1" fill="#d91e26" opacity="0.22"/></pattern>
      <pattern id="colInkDots" width="12" height="12" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.4" fill="#161414" opacity="0.16"/></pattern>
      <pattern id="colHatch" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(-32)"><line x1="0" y1="0" x2="0" y2="12" stroke="#d91e26" stroke-width="2" opacity="0.18"/></pattern>
    </defs>
    <!-- Halftone & newsprint collage backing strips -->
    <polygon points="960,0 1440,0 1440,360 1120,275" fill="url(#colRedDots)"/>
    <polygon points="0,540 460,640 390,900 0,900" fill="url(#colInkDots)"/>
    <polygon points="1060,620 1440,560 1440,900 980,900" fill="url(#colHatch)"/>
    <!-- Top-left jagged torn crimson & white paper strata -->
    <polygon points="0,0 412,0 386,28 368,46 346,72 325,94 282,126 244,118 205,134 156,115 98,132 45,112 0,124" fill="#161414" opacity="0.16" transform="translate(8,8)"/>
    <polygon points="0,0 412,0 386,28 368,46 346,72 325,94 282,126 244,118 205,134 156,115 98,132 45,112 0,124" fill="#d91e26" opacity="0.86"/>
    <polygon points="0,0 260,0 236,34 214,52 178,64 134,54 88,70 38,56 0,68" fill="#ffffff" stroke="#161414" stroke-width="2.2"/>
    <!-- Top-right cutout paper patch + red postmark stamp + masking tape -->
    <g style="transform-origin:1280px 140px;animation:collageDrift 11s ease-in-out infinite">
      <polygon points="1165,36 1425,18 1435,215 1388,202 1342,222 1296,208 1245,226 1192,208 1152,218" fill="#161414" opacity="0.85" transform="translate(9,9)"/>
      <polygon points="1165,36 1425,18 1435,215 1388,202 1342,222 1296,208 1245,226 1192,208 1152,218" fill="#ffffff" stroke="#161414" stroke-width="2.4"/>
      <polygon points="1200,66 1396,54 1388,128 1192,138" fill="#d91e26" opacity="0.90"/>
      <circle cx="1352" cy="172" r="34" fill="none" stroke="#d91e26" stroke-width="3" stroke-dasharray="8 4"/>
      <circle cx="1352" cy="172" r="22" fill="none" stroke="#161414" stroke-width="1.6"/>
      <rect x="1136" y="42" width="76" height="18" fill="#d91e26" opacity="0.72" stroke="#161414" stroke-width="1.4" transform="rotate(-24 1174 51)"/>
    </g>
    <!-- Bottom-left bold torn crimson banner & white paper scrap -->
    <polygon points="0,685 72,698 136,680 202,712 276,702 356,742 422,732 456,778 418,836 392,900 0,900" fill="#161414" opacity="0.22" transform="translate(8,-6)"/>
    <polygon points="0,685 72,698 136,680 202,712 276,702 356,742 422,732 456,778 418,836 392,900 0,900" fill="#d91e26" opacity="0.88"/>
    <polygon points="0,774 118,756 232,792 318,778 362,848 338,900 0,900" fill="#ffffff" stroke="#161414" stroke-width="2.4"/>
    <rect x="295" y="756" width="84" height="19" fill="#f5f1ea" opacity="0.92" stroke="#161414" stroke-width="1.6" transform="rotate(19 337 765)"/>
    <!-- Bottom-right Constructivist diagonal slash & graphic starburst -->
    <polygon points="985,900 1055,792 1140,806 1228,754 1326,768 1440,695 1440,900" fill="#161414" opacity="0.88"/>
    <polygon points="1065,900 1138,818 1235,828 1332,782 1440,745 1440,900" fill="#d91e26" opacity="0.92"/>
    <g transform="translate(1320,740)" opacity="0.90">
      <polygon points="0,-38 9,-11 36,-16 14,3 30,28 4,14 -12,38 -11,10 -38,8 -13,-6 -24,-32 -1,-14" fill="#ffffff" stroke="#161414" stroke-width="2"/>
    </g>
    <!-- Editorial print registration crop marks -->
    <g stroke="#161414" stroke-width="1.6" opacity="0.38">
      <path d="M520,26 L520,46 M510,36 L530,36 M920,854 L920,874 M910,864 L930,864"/>
    </g>
  </svg>`,
  parchment: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><radialGradient id="pVig" cx="50%" cy="50%" r="70%"><stop offset="55%" stop-color="#f2e7d0" stop-opacity="0"/><stop offset="100%" stop-color="#b89362" stop-opacity="0.35"/></radialGradient></defs>
    <rect width="1440" height="900" fill="url(#pVig)"/><circle cx="1275" cy="155" r="78" fill="none" stroke="#9c4128" stroke-width="1.6" opacity="0.35"/>
    <circle cx="160" cy="775" r="34" fill="#9c4128" opacity="0.35"/>
  </svg>`,
  'ukiyo-e': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <circle cx="1220" cy="145" r="72" fill="#c4452f" opacity="0.22"/>
    <polygon points="180,790 420,545 660,790" fill="#224c78" opacity="0.34"/>
    <path d="M-60,810 Q110,720 260,785 T580,765 T920,790 T1260,745 T1520,795 L1520,920 L-60,920 Z" fill="#224c78" opacity="0.36"/>
  </svg>`,
  cosmos: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><radialGradient id="cosN1" cx="25%" cy="30%" r="48%"><stop offset="0%" stop-color="#5d42c9" stop-opacity="0.36"/><stop offset="100%" stop-color="#070a18" stop-opacity="0"/></radialGradient><radialGradient id="cosN2" cx="82%" cy="74%" r="48%"><stop offset="0%" stop-color="#1e8eb8" stop-opacity="0.28"/><stop offset="100%" stop-color="#070a18" stop-opacity="0"/></radialGradient></defs>
    <rect width="1440" height="900" fill="url(#cosN1)"/><rect width="1440" height="900" fill="url(#cosN2)"/>
    <g transform="translate(1240,160)" opacity="0.65"><circle cx="0" cy="0" r="46" fill="#6b72e8"/><ellipse cx="0" cy="0" rx="92" ry="22" fill="none" stroke="#b9c3ff" stroke-width="3" transform="rotate(-18)"/></g>
    <ellipse cx="720" cy="980" rx="860" ry="180" fill="#171f4a" opacity="0.85"/>
  </svg>`,
  cyberpunk: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><linearGradient id="cybGlow" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#e83895" stop-opacity="0.22"/><stop offset="100%" stop-color="#0b0714" stop-opacity="0"/></linearGradient></defs>
    <rect width="1440" height="900" fill="url(#cybGlow)"/>
    <path d="M0,740 L1440,740 M0,780 L1440,780 M0,830 L1440,830" stroke="#34d1eb" stroke-width="1.2" opacity="0.32"/>
    <rect x="70" y="620" width="90" height="280" fill="#160c29"/><rect x="190" y="560" width="110" height="340" fill="#1b0f33"/><rect x="1160" y="580" width="120" height="320" fill="#1b0f33"/><rect x="1310" y="640" width="90" height="260" fill="#160c29"/>
  </svg>`,
  vaporwave: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><linearGradient id="vapSun" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#ff9966"/><stop offset="100%" stop-color="#d63384"/></linearGradient></defs>
    <circle cx="1210" cy="180" r="88" fill="url(#vapSun)" opacity="0.34"/>
    <path d="M0,730 L1440,730 M0,775 L1440,775 M0,825 L1440,825" stroke="#b83280" stroke-width="1.4" opacity="0.24"/>
  </svg>`,
  'modern-tech': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><pattern id="techG" width="44" height="44" patternUnits="userSpaceOnUse"><path d="M44 0 L0 0 0 44" fill="none" stroke="#1e66d0" stroke-width="0.6" opacity="0.14"/></pattern></defs>
    <rect width="1440" height="900" fill="url(#techG)"/>
    <circle cx="1260" cy="170" r="110" fill="none" stroke="#1e66d0" stroke-width="1.4" stroke-dasharray="10 8" opacity="0.28"/>
    <path d="M0,780 L280,780 L340,720 L620,720" fill="none" stroke="#0ea5a4" stroke-width="2" opacity="0.26"/>
  </svg>`,
  adventure: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <path d="M0,775 Q340,680 720,765 T1440,735 L1440,900 L0,900 Z" fill="#4b8f3c" opacity="0.18"/>
    <g transform="translate(1260,150)" style="animation:floatBob 5s ease-in-out infinite" opacity="0.52"><ellipse cx="0" cy="0" rx="42" ry="52" fill="#e67e3e" stroke="#5e4329" stroke-width="2.2"/><rect x="-12" y="62" width="24" height="16" rx="3" fill="#c99320" stroke="#5e4329" stroke-width="2"/></g>
  </svg>`,
  'anime-fantasy': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <g transform="translate(1250,165)" opacity="0.34" style="animation:slowSpin 38s linear infinite"><circle cx="0" cy="0" r="95" fill="none" stroke="#6e3cc9" stroke-width="2" stroke-dasharray="12 6"/><polygon points="0,-82 71,41 -71,41" fill="none" stroke="#2e8bc0" stroke-width="1.8"/><polygon points="0,82 71,-41 -71,-41" fill="none" stroke="#c74c8c" stroke-width="1.8"/></g>
    <path d="M0,780 Q420,700 840,790 T1440,740 L1440,900 L0,900 Z" fill="#6e3cc9" opacity="0.10"/>
  </svg>`,
  chibi: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <path d="M0,795 Q360,720 720,790 T1440,760 L1440,900 L0,900 Z" fill="#f5a8c0" opacity="0.22"/>
    <path d="M180,820 A260,260 0 0,1 700,820" fill="none" stroke="#f5b7c8" stroke-width="16" opacity="0.30"/>
    <path d="M210,820 A230,230 0 0,1 670,820" fill="none" stroke="#bfe3f7" stroke-width="14" opacity="0.30"/>
  </svg>`,
  'pixel-art': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" shape-rendering="crispEdges" style="width:100%;height:100%">
    <rect x="0" y="810" width="1440" height="90" fill="#4aa366" opacity="0.24"/>
    <rect x="0" y="790" width="1440" height="20" fill="#237d4c" opacity="0.30"/>
    <rect x="1220" y="80" width="56" height="56" fill="#f5c94c" opacity="0.52"/>
  </svg>`,
  egyptian: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <polygon points="100,830 330,570 560,830" fill="#c7954c" opacity="0.28"/>
    <polygon points="410,830 590,640 770,830" fill="#b58038" opacity="0.24"/>
    <circle cx="1220" cy="140" r="46" fill="#c98d28" opacity="0.32"/>
    <path d="M0,845 Q60,825 120,845 T240,845 T360,845 T480,845 T600,845 T720,845 T840,845 T960,845 T1080,845 T1200,845 T1320,845 T1440,845 L1440,900 L0,900 Z" fill="#1d5680" opacity="0.22"/>
  </svg>`,
  winxp: `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs><linearGradient id="xpSky" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#4d94eb" stop-opacity="0.32"/><stop offset="100%" stop-color="#e8f0fa" stop-opacity="0"/></linearGradient></defs>
    <rect width="1440" height="600" fill="url(#xpSky)"/>
    <path d="M0,740 Q380,620 820,730 T1440,695 L1440,900 L0,900 Z" fill="#4fa832" opacity="0.28"/>
    <path d="M0,805 Q460,715 960,805 T1440,765 L1440,900 L0,900 Z" fill="#368724" opacity="0.24"/>
  </svg>`,
  '1999': `<svg viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" style="width:100%;height:100%">
    <defs>
      <radialGradient id="r99Glow" cx="84%" cy="18%" r="48%"><stop offset="0%" stop-color="#d4a24c" stop-opacity="0.24"/><stop offset="55%" stop-color="#6b4423" stop-opacity="0.10"/><stop offset="100%" stop-color="#13100d" stop-opacity="0"/></radialGradient>
      <radialGradient id="r99Left" cx="14%" cy="82%" r="46%"><stop offset="0%" stop-color="#3d6b5e" stop-opacity="0.20"/><stop offset="60%" stop-color="#b84a39" stop-opacity="0.06"/><stop offset="100%" stop-color="#13100d" stop-opacity="0"/></radialGradient>
      <linearGradient id="r99Rain" x1="0%" y1="100%" x2="0%" y2="0%"><stop offset="0%" stop-color="#e8c274" stop-opacity="0"/><stop offset="65%" stop-color="#e8c274" stop-opacity="0.72"/><stop offset="100%" stop-color="#fff0cc" stop-opacity="0.95"/></linearGradient>
      <pattern id="r99Grid" width="72" height="72" patternUnits="userSpaceOnUse"><path d="M72 0 L0 0 0 72" fill="none" stroke="#c99a4b" stroke-width="0.5" opacity="0.08"/></pattern>
    </defs>
    <rect width="1440" height="900" fill="url(#r99Grid)"/>
    <rect width="1440" height="900" fill="url(#r99Glow)"/>
    <rect width="1440" height="900" fill="url(#r99Left)"/>
    <!-- Vintage 35mm archival border & film frame marks -->
    <rect x="24" y="22" width="1392" height="856" fill="none" stroke="#c99a4b" stroke-width="0.9" opacity="0.20"/>
    <path d="M24,62 L64,62 M64,22 L64,62 M1376,22 L1376,62 L1416,62 M24,838 L64,838 L64,878 M1376,878 L1376,838 L1416,838" fill="none" stroke="#d4a24c" stroke-width="1.3" opacity="0.34"/>
    <!-- Rotating Antique Brass Spinning Wheel / Astrolabe (时间纺轮) -->
    <g transform="translate(1245,175)">
      <g style="animation:slowSpin 68s linear infinite" opacity="0.46">
        <circle cx="0" cy="0" r="142" fill="none" stroke="#d4a24c" stroke-width="1.4" stroke-dasharray="14 6 2 6"/>
        <circle cx="0" cy="0" r="118" fill="none" stroke="#c99a4b" stroke-width="1.1"/>
        <circle cx="0" cy="0" r="82" fill="none" stroke="#e8c274" stroke-width="1.6" stroke-dasharray="4 10"/>
        <polygon points="0,-116 100,58 -100,58" fill="none" stroke="#c99a4b" stroke-width="1.1" opacity="0.65"/>
        <polygon points="0,116 100,-58 -100,-58" fill="none" stroke="#c2523e" stroke-width="1" opacity="0.52"/>
        <line x1="-152" y1="0" x2="152" y2="0" stroke="#d4a24c" stroke-width="0.9" opacity="0.5"/>
        <line x1="0" y1="-152" x2="0" y2="152" stroke="#d4a24c" stroke-width="0.9" opacity="0.5"/>
        <circle cx="0" cy="-118" r="5" fill="#e8c274"/>
        <circle cx="118" cy="0" r="4" fill="#c2523e"/>
        <circle cx="0" cy="118" r="5" fill="#e8c274"/>
        <circle cx="-118" cy="0" r="4" fill="#4b8a78"/>
      </g>
      <!-- Crescent moon & inner arcane diamond -->
      <path d="M12,-28 A30,30 0 1,0 12,28 A22,22 0 1,1 12,-28 Z" fill="#e8c274" opacity="0.38"/>
      <polygon points="0,-16 16,0 0,16 -16,0" fill="none" stroke="#f0c97a" stroke-width="1.4" opacity="0.55"/>
    </g>
    <!-- Upward-falling "The Storm" reverse rain streaks (暴雨逆升雨丝) -->
    <g opacity="0.62">
      <line x1="120" y1="780" x2="128" y2="690" stroke="url(#r99Rain)" stroke-width="1.6" style="animation:reverseRain 5.2s linear infinite"/>
      <line x1="210" y1="840" x2="216" y2="765" stroke="url(#r99Rain)" stroke-width="1.2" style="animation:reverseRain 6.4s linear 1.1s infinite"/>
      <line x1="340" y1="810" x2="346" y2="735" stroke="url(#r99Rain)" stroke-width="1.3" style="animation:reverseRain 4.8s linear 2.2s infinite"/>
      <line x1="1080" y1="830" x2="1087" y2="740" stroke="url(#r99Rain)" stroke-width="1.5" style="animation:reverseRain 5.8s linear 0.6s infinite"/>
      <line x1="1195" y1="790" x2="1202" y2="710" stroke="url(#r99Rain)" stroke-width="1.2" style="animation:reverseRain 6.8s linear 1.9s infinite"/>
      <line x1="1335" y1="850" x2="1342" y2="755" stroke="url(#r99Rain)" stroke-width="1.7" style="animation:reverseRain 4.9s linear 2.8s infinite"/>
      <circle cx="128" cy="688" r="2.2" fill="#f0c97a" style="animation:reverseRain 5.2s linear infinite"/>
      <circle cx="1087" cy="738" r="2" fill="#f0c97a" style="animation:reverseRain 5.8s linear 0.6s infinite"/>
      <circle cx="1342" cy="753" r="2.4" fill="#f0c97a" style="animation:reverseRain 4.9s linear 2.8s infinite"/>
    </g>
    <!-- Bottom misty vintage London/horizon silhouette & gilded arc -->
    <path d="M0,790 Q340,735 720,780 T1440,745 L1440,900 L0,900 Z" fill="#1e1812" opacity="0.72"/>
    <path d="M0,825 Q420,775 880,825 T1440,795" fill="none" stroke="#c99a4b" stroke-width="1.1" opacity="0.28"/>
    <circle cx="148" cy="770" r="46" fill="none" stroke="#c99a4b" stroke-width="1" stroke-dasharray="4 6" opacity="0.30"/>
    <circle cx="148" cy="770" r="6" fill="#c2523e" opacity="0.45"/>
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
