# 主题

四套配色：深色（默认）、浅色、暖色（sepia）、高对比。顶栏右上角切换，
选择存在 `localStorage`。

## 结构

```text
src/styles/themes.css        每个主题一组 CSS 变量（--bg / --panel / --accent …）
src/styles/main.css          布局与组件样式，只引用变量，没有颜色字面量
src/styles/element-theme.css --el-* 指向上面那些变量（单向映射）
src/lib/theme.js             切换：写 <html data-theme> + localStorage
```

**换主题 = 换 `<html data-theme>` 的值**。组件完全不知道主题存在，因为它们
只看 `var(--panel)` 这类变量。

## 为什么放 CSS 而不是 JS 对象

主题要在**首帧之前**生效。JS 读配置再写 inline style 的话，页面会先按默认
主题画一遍再跳变 —— 深色切浅色时是一下明显的白闪。CSS 变量在样式计算阶段
就应用，没有这个窗口。

`index.html` 里还有一段内联脚本，在样式表加载前把 `data-theme` 和背景色
定好。这是唯一能早于 CSS 的时刻，所以它**复制了一份背景色**。代价是要有
测试盯着两边同步（`tests/theme.test.js`）。

## 为什么每个主题完整列一遍变量

试过「只写差异，其余继承 `:root`」。结果是新增变量时容易忘了给某个主题补，
于是那个主题下出现默认深色的残留 —— 比如浅色主题里一块深灰卡片。

完整列出来虽然啰嗦，但漏写会**立刻**表现为该主题颜色不对，而不是悄悄继承到
别的主题上。测试里有一个 `REQUIRED` 列表逐个主题检查。

## Element 的派生色用 color-mix

Element 的 `--el-color-primary-light-3/5/7/8/9` 和 `dark-2` 原来是六个硬编码
的蓝色，只对默认主题的 `#5b9cf8` 成立。换主题后按钮 hover、选中态、焦点框
还是原来的蓝 —— 看起来像没换干净。

改成从 `--accent` 现算：

```css
--el-color-primary-light-9: color-mix(in srgb, var(--accent) 12%, var(--bg));
```

`color-mix` 在样式计算阶段求值，主题一变自动重算。语义色（success / warning
/ danger / info）的浅底同理。

## 四个主题

| | 背景 | 文字 | 对比度 | 说明 |
|---|---|---|---|---|
| dark | `#0f1115` | `#e6e9ef` | 15.5:1 | 中性冷灰，默认 |
| light | `#f7f8fa` | `#1a1f29` | 15.5:1 | 白底深字，白天用 |
| sepia | `#f4ecd8` | `#3b3226` | 10.7:1 | 米黄底，低蓝光 |
| contrast | `#000000` | `#ffffff` | 21:1 | 纯黑纯白，无障碍 |

次要文字（`--muted`）也都在 5.4:1 以上，过 WCAG AA。

**浅色不是深色反相**。反相出来的浅色对比度普遍不够，品牌色会变脏灰。浅色
主题单独选了配色：背景接近白但带一点暖（纯白刺眼），文字用近黑而非纯黑；
`--accent` 从 `#5b9cf8` 压深到 `#2563eb` —— 同一个蓝在白底上要压深才够对比度。

同理 `--on-danger`（压在危险色上的文字）也分主题：深色主题里 `--err` 偏亮，
要深字；浅色主题里 `--err` 已经压深，要白字。之前统一用 `var(--bg)`，结果
浅色下变成浅灰字压在红底上，几乎看不清。

## sepia 的对比度返工

第一版 `--muted: #7a6a52`，实测对比度 **4.45** —— 差一点点没过 4.5 的门槛。
压深到 `#6d5d45` 后 5.4。米黄底上文字对比度天生偏低，不该在这上面省。

测量方式：浏览器里读 `getComputedStyle` 拿实际颜色，按 WCAG 公式算相对亮度比。
四套主题、正文与次要文字全部实测过。

## 仍然保留 `html.dark` 类

Element 的 `dark/css-vars.css` 靠 `html.dark` 生效。项目里所有主题（含浅色）
都用 `el-*` 组件，而且我们覆盖了它的取值，所以这个类**始终**挂着。

换句话说：`.dark` 对 Element 是「启用深色变量体系」，对我们是「配色由自己的
`data-theme` 决定」。两者不矛盾，因为我们的覆盖优先级更高。

这条有个连带要求：`element-theme.css` 里不能再写 `html.dark .el-xxx` 前缀 ——
那样「深色专属」的修正也会作用到浅色主题上。测试会检查。

## 测试

`tests/theme.test.js`（25 个用例）。守的是切换机制和变量完整性，不是具体色值 ——
后者改配色时天天变，测它只会制造噪音。

- 切换：每个主题都写对 `data-theme`；未知值退回默认；`.dark` 类始终在；
  localStorage 读写的往返；localStorage 抛异常时不崩溃
- 完整性：每个主题都声明了全部 21 个必需变量；`--bg` 与 `theme.js` 一致；
  `index.html` 内联脚本的色表也一致
- Element：主色变体用 `color-mix` 派生；没有残留的 `html.dark` 前缀
- TopBar：显示当前主题名；未知值退回 id 不留空白；列出全部主题；选中标记

6 项做过反向验证（改回错误状态确认测试会红）。

`vitest.config.mjs` 里 `testTimeout` 从默认 5s 放宽到 10s。有几个用例完整挂载
整个 `App`（含全部 Element 组件），单次就要 2-5 秒 —— 这是它们本身的代价，
不是 bug，但 5s 下机器稍忙就翻红，报的还是「超时」而不是真的断言失败。

## 加一个新主题

1. `themes.css` 里加一个 `[data-theme='xxx']` 块，**完整**列全部变量
2. `theme.js` 的 `THEMES` 加一项，`bg` 与 CSS 的 `--bg` 一致
3. `public/index.html` 内联脚本的 `BG` 表加一项

第 2、3 步漏了测试会红。
