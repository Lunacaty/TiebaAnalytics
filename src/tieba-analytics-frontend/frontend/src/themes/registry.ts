export type ActiveThemeId =
  | 'jasmine' | 'hydrangea' | 'ink-wash' | 'snow-night'
  | 'sketch' | 'collage' | 'parchment' | 'ukiyo-e'
  | 'cosmos' | 'cyberpunk' | 'vaporwave' | 'modern-tech'
  | 'adventure' | 'anime-fantasy' | 'chibi' | 'pixel-art'
  | 'egyptian' | 'winxp' | '1999' | 'pop-art';

export interface TextGradientPair {
  start: string;
  end: string;
}

export interface ThemeSpec {
  id: ActiveThemeId;
  name: string;
  enName: string;
  category: string;
  mode: 'light' | 'dark';
  tagline: string;
  previewSwatches: [string, string, string];
  textGradients: {
    primary: TextGradientPair;
    secondary: TextGradientPair;
    accent: TextGradientPair;
    muted: TextGradientPair;
  };
  chartPalette: string[];
}

export const ACTIVE_THEMES: ThemeSpec[] = [
  {
    id: 'jasmine', name: '白绿茉莉', enName: 'White-Green Jasmine', category: '花卉自然', mode: 'light',
    tagline: '温润宣白与清雅翠玉，满幅舒展花枝、枝头重瓣茉莉、含苞花蕾与微风飘瓣',
    previewSwatches: ['#f3f8f1', '#237a57', '#183729'],
    textGradients: {
      primary: { start: '#3e8a66', end: '#1d4d37' },
      secondary: { start: '#548f74', end: '#31614c' },
      accent: { start: '#3ea87c', end: '#1a7550' },
      muted: { start: '#699c85', end: '#46705d' },
    },
    chartPalette: ['#237a57', '#3ea075', '#61b58e', '#1e5b47', '#80a85b', '#4d8c7a'],
  },
  {
    id: 'hydrangea', name: '蓝白绣球', enName: 'Blue-White Hydrangea', category: '花卉自然', mode: 'light',
    tagline: '梅雨晴空下的层叠四瓣绣球花团、锯齿翠叶、斜丝细雨与水面露珠涟漪',
    previewSwatches: ['#eef5fc', '#2b6cb0', '#153459'],
    textGradients: {
      primary: { start: '#336eb8', end: '#173a66' },
      secondary: { start: '#4e82bd', end: '#2d5685' },
      accent: { start: '#4b8ad4', end: '#215da3' },
      muted: { start: '#628db8', end: '#40668c' },
    },
    chartPalette: ['#2b6cb0', '#4d8ed6', '#6fa8e6', '#3d5ea8', '#5b7bc4', '#2c84a8'],
  },
  {
    id: 'ink-wash', name: '水墨国风', enName: 'Chinese Ink Wash', category: '东方雅韵', mode: 'light',
    tagline: '留白宣纸、远山层峦、苍松劲枝、归雁孤舟与朱砂篆印，淡墨徐徐晕入焦墨',
    previewSwatches: ['#f4efe6', '#9e3328', '#1f1c19'],
    textGradients: {
      primary: { start: '#756a60', end: '#38322c' },
      secondary: { start: '#85796e', end: '#4d453e' },
      accent: { start: '#c95547', end: '#94291d' },
      muted: { start: '#918579', end: '#5e554c' },
    },
    chartPalette: ['#2f2b27', '#9e3328', '#57685b', '#7a6953', '#495866', '#8a5042'],
  },
  {
    id: 'snow-night', name: '蓝黑雪夜', enName: 'Midnight Snow Night', category: '夜色星海', mode: 'dark',
    tagline: '深靛霜夜、流动极光绸带、霜月星海、雪松林脊与三层晶莹飘雪',
    previewSwatches: ['#081121', '#5ea8eb', '#dcebfa'],
    textGradients: {
      primary: { start: '#cfe4fa', end: '#82b4e8' },
      secondary: { start: '#b5d3f2', end: '#6e9fd1' },
      accent: { start: '#a6d4ff', end: '#529ce6' },
      muted: { start: '#9cb9d9', end: '#5f82a8' },
    },
    chartPalette: ['#5ea8eb', '#88c5f7', '#4b82c7', '#78d1db', '#99a8eb', '#5cc2d6'],
  },
  {
    id: 'sketch', name: '简笔画', enName: 'Hand-Drawn Sketch', category: '纸艺手绘', mode: 'light',
    tagline: '点阵速写本上的活页装订孔、铅笔涂鸦云朵、纸飞机回环航迹与手绘小屋山丘',
    previewSwatches: ['#fbf9f2', '#3565a8', '#222630'],
    textGradients: {
      primary: { start: '#55678a', end: '#29354d' },
      secondary: { start: '#6b7c9c', end: '#3f4d69' },
      accent: { start: '#4f83cc', end: '#245394' },
      muted: { start: '#7d8ba6', end: '#525f78' },
    },
    chartPalette: ['#3565a8', '#d46a4c', '#3c8c6c', '#c99332', '#6d5ba6', '#4a8ea8'],
  },
  {
    id: 'collage', name: '红白拼贴', enName: 'Red-White Collage', category: '纸艺手绘', mode: 'light',
    tagline: '高反差朱红与冷白撕纸拼贴、波普网点、邮戳票根、斜切胶带与硬边版画投影',
    previewSwatches: ['#f5f1ea', '#d91e26', '#161414'],
    textGradients: {
      primary: { start: '#3d3436', end: '#141011' },
      secondary: { start: '#5c4b4e', end: '#2e2426' },
      accent: { start: '#e62e34', end: '#a61217' },
      muted: { start: '#7a6366', end: '#4a3a3c' },
    },
    chartPalette: ['#d91e26', '#181516', '#f04438', '#8c1218', '#544a4c', '#b8252c'],
  },
  {
    id: 'parchment', name: '羊皮纸', enName: 'Antique Parchment', category: '纸艺手绘', mode: 'light',
    tagline: '古典航海手稿羊皮卷、十六方位旋转罗盘星盘、恒向经纬线、鹅毛笔与火漆纹章',
    previewSwatches: ['#f2e7d0', '#9c4128', '#2e1f12'],
    textGradients: {
      primary: { start: '#94683d', end: '#4f351c' },
      secondary: { start: '#a37950', end: '#614529' },
      accent: { start: '#bf5e3f', end: '#82321a' },
      muted: { start: '#ad8863', end: '#6e5236' },
    },
    chartPalette: ['#8f3a24', '#4e6345', '#3c5875', '#a6742b', '#6b4731', '#7d4454'],
  },
  {
    id: 'ukiyo-e', name: '日式浮世绘', enName: 'Japanese Ukiyo-e', category: '东方雅韵', mode: 'light',
    tagline: '和纸版画肌理、神奈川普鲁士蓝浪爪飞沫、远眺富士雪顶、绯红霞云与丹顶双鹤',
    previewSwatches: ['#f3ead5', '#224c78', '#152538'],
    textGradients: {
      primary: { start: '#3c6799', end: '#1b3657' },
      secondary: { start: '#537ba6', end: '#2f5073' },
      accent: { start: '#d4573f', end: '#992d1a' },
      muted: { start: '#6888ab', end: '#435e7a' },
    },
    chartPalette: ['#224c78', '#c4452f', '#3d728a', '#b88b3b', '#4d6b56', '#75485e'],
  },
  {
    id: 'cosmos', name: '群星太空', enName: 'Deep Cosmos', category: '夜色星海', mode: 'dark',
    tagline: '深空旋涡星系、多层土星光环与卫星、星座连线、划空流星与漫天星尘',
    previewSwatches: ['#070a18', '#7d78f2', '#dfe6ff'],
    textGradients: {
      primary: { start: '#d2dbff', end: '#8b9be8' },
      secondary: { start: '#b6c2f5', end: '#7384cf' },
      accent: { start: '#c4c0ff', end: '#7772eb' },
      muted: { start: '#9ca9db', end: '#6371a8' },
    },
    chartPalette: ['#7d78f2', '#52c4e0', '#b578f2', '#5b8ef2', '#e882b8', '#60d6b2'],
  },
  {
    id: 'cyberpunk', name: '赛博朋克', enName: 'Cyberpunk', category: '未来霓虹', mode: 'dark',
    tagline: '霓虹雨夜巨型摩天都市、全息灯牌、透视激光地网、扫描雷达与电子雨丝',
    previewSwatches: ['#0b0714', '#e83895', '#ccf5ff'],
    textGradients: {
      primary: { start: '#bdf0fc', end: '#63c7e0' },
      secondary: { start: '#9fdced', end: '#52adc7' },
      accent: { start: '#ffa8d6', end: '#e34b9c' },
      muted: { start: '#91bdd1', end: '#55859c' },
    },
    chartPalette: ['#e83895', '#34d1eb', '#9f52f5', '#f5c238', '#36e3a8', '#ff6969'],
  },
  {
    id: 'vaporwave', name: '蒸汽波', enName: 'Vaporwave', category: '未来霓虹', mode: 'light',
    tagline: '80年代复古条纹落日、粉紫透视合成器地网、摇曳棕榈剪影与悬浮线框棱柱',
    previewSwatches: ['#f6ecfc', '#b83280', '#2b1647'],
    textGradients: {
      primary: { start: '#6e46a6', end: '#381f5c' },
      secondary: { start: '#825bb5', end: '#4e3178' },
      accent: { start: '#d94e9a', end: '#992165' },
      muted: { start: '#8f70ba', end: '#5d4282' },
    },
    chartPalette: ['#b83280', '#2b8db8', '#7d46c4', '#d96b6b', '#38a39c', '#c97b32'],
  },
  {
    id: 'modern-tech', name: '现代科技', enName: 'Modern Tech', category: '未来霓虹', mode: 'light',
    tagline: '精密建筑蓝图坐标网、脉冲光纤数据流、双向旋转陀螺仪与雷达扫描环',
    previewSwatches: ['#f1f5fa', '#1e66d0', '#142236'],
    textGradients: {
      primary: { start: '#3d6496', end: '#1b3557' },
      secondary: { start: '#5579a6', end: '#304d73' },
      accent: { start: '#3b85eb', end: '#1554b0' },
      muted: { start: '#6888b0', end: '#435d7d' },
    },
    chartPalette: ['#1e66d0', '#0ea5a4', '#4f46e5', '#0284c7', '#6366f1', '#2563eb'],
  },
  {
    id: 'adventure', name: '冒险卡通', enName: 'Adventure Cartoon', category: '幻想趣味', mode: 'light',
    tagline: '彩条手绘热气球、奇遇藏宝虚线与红叉标记、蓬松卡通云朵与雪峰绿丘',
    previewSwatches: ['#fdf6e3', '#c95e20', '#2b1c0e'],
    textGradients: {
      primary: { start: '#966335', end: '#4f3116' },
      secondary: { start: '#a67649', end: '#614123' },
      accent: { start: '#e3793b', end: '#a84713' },
      muted: { start: '#b0865d', end: '#6e5033' },
    },
    chartPalette: ['#c95e20', '#238a7a', '#2e6eb5', '#c99320', '#96478c', '#4b8f3c'],
  },
  {
    id: 'anime-fantasy', name: '奇幻二次元', enName: 'Anime Fantasy', category: '幻想趣味', mode: 'light',
    tagline: '浮空水晶群岛、双层逆转星辉魔法阵、流光极光丝带与璀璨四芒星芒',
    previewSwatches: ['#f2effc', '#6e3cc9', '#231747'],
    textGradients: {
      primary: { start: '#6148a6', end: '#31215e' },
      secondary: { start: '#765eb8', end: '#463578' },
      accent: { start: '#8c5ee0', end: '#572ca6' },
      muted: { start: '#8774bd', end: '#574785' },
    },
    chartPalette: ['#6e3cc9', '#2e8bc0', '#c74c8c', '#4d65d6', '#339e8e', '#b56e35'],
  },
  {
    id: 'chibi', name: '萌系Q版', enName: 'Cute Chibi', category: '幻想趣味', mode: 'light',
    tagline: '草莓奶霜云朵、五彩糖果彩虹桥、闪耀圆润小星、漂浮爱心与梦幻花丘',
    previewSwatches: ['#fff5f8', '#d44874', '#3d1c27'],
    textGradients: {
      primary: { start: '#9c4664', end: '#542133' },
      secondary: { start: '#ad5c78', end: '#693446' },
      accent: { start: '#e86b93', end: '#b02e58' },
      muted: { start: '#b8738b', end: '#754656' },
    },
    chartPalette: ['#d44874', '#e08b4c', '#5da6c9', '#9b6bc9', '#5eb58c', '#d96c8e'],
  },
  {
    id: 'pixel-art', name: '像素艺术', enName: '8-Bit Pixel Art', category: '复古经典', mode: 'light',
    tagline: '8-Bit 像素云朵、阶梯棋盘草坪、红旗像素古堡、像素松林与金币方砖',
    previewSwatches: ['#f2f4e8', '#237d4c', '#1a242b'],
    textGradients: {
      primary: { start: '#4d7082', end: '#243a45' },
      secondary: { start: '#628496', end: '#38515e' },
      accent: { start: '#389e66', end: '#17663b' },
      muted: { start: '#7593a3', end: '#4b6370' },
    },
    chartPalette: ['#237d4c', '#c94338', '#2d6cb5', '#c78c20', '#7c48a6', '#2c8c8c'],
  },
  {
    id: 'egyptian', name: '埃及壁画', enName: 'Egyptian Mural', category: '复古经典', mode: 'light',
    tagline: '砂岩壁画莲花纹带、展翅太阳翼盘、吉萨三金字塔、方尖碑、纸莎草与荷鲁斯之眼',
    previewSwatches: ['#f4e6c8', '#1d5680', '#2e1d0d'],
    textGradients: {
      primary: { start: '#996833', end: '#523516' },
      secondary: { start: '#a87a48', end: '#634424' },
      accent: { start: '#3376a8', end: '#15466b' },
      muted: { start: '#b38a5e', end: '#705334' },
    },
    chartPalette: ['#1d5680', '#b56e22', '#9c3c28', '#3c7056', '#8a5d29', '#574270'],
  },
  {
    id: 'winxp', name: 'WinXP', enName: 'WinXP Luna', category: '复古经典', mode: 'light',
    tagline: '经典晴空层积白云与翠绿 Bliss 起伏草丘，Luna 湛蓝顶栏与立体微浮雕',
    previewSwatches: ['#e8f0fa', '#1e60c4', '#102545'],
    textGradients: {
      primary: { start: '#2d62b8', end: '#133369' },
      secondary: { start: '#497ac4', end: '#264d87' },
      accent: { start: '#387fe6', end: '#1550a8' },
      muted: { start: '#5e88c2', end: '#395c8f' },
    },
    chartPalette: ['#1e60c4', '#3c9638', '#d46b24', '#7a4db8', '#248ea6', '#c43b3b'],
  },
  {
    id: '1999', name: '1999', enName: 'Reverse: 1999', category: '复古经典', mode: 'dark',
    tagline: '重返未来复古神秘学、双层鎏金星盘纺轮、伦敦钟楼雾影与逆升暴雨雨丝',
    previewSwatches: ['#13100d', '#c99a4b', '#ede2cc'],
    textGradients: {
      primary: { start: '#ede2cc', end: '#c9b48d' },
      secondary: { start: '#d9ccb4', end: '#ab9978' },
      accent: { start: '#f0c97a', end: '#c9963e' },
      muted: { start: '#bfb29b', end: '#8f816a' },
    },
    chartPalette: ['#d4a24c', '#c2523e', '#4b8a78', '#8c6bb8', '#c97b4b', '#6d94b5'],
  },
  {
    id: 'pop-art', name: '波普艺术', enName: 'Pop Art Comic', category: '纸艺手绘', mode: 'light',
    tagline: '安迪·沃霍尔与利希滕斯坦经典波普：本戴网点、漫画速度线、星爆对话气泡与高饱和三原色粗描边',
    previewSwatches: ['#fffdf2', '#ff1e7a', '#0057e7'],
    textGradients: {
      primary: { start: '#2d3561', end: '#111324' },
      secondary: { start: '#475285', end: '#242b4d' },
      accent: { start: '#eb2876', end: '#a80c4c' },
      muted: { start: '#5e6a94', end: '#384266' },
    },
    chartPalette: ['#ff1e7a', '#0057e7', '#ffb800', '#00b4d8', '#8b2cf5', '#ff5722'],
  },
];
