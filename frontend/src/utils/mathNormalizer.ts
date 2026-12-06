/**
 * Markdown 数学公式定界符安全归一化工具
 *
 * 解决各家大模型输出 LaTeX 公式时的常见兼容问题：
 * 1. OpenAI / DeepSeek / Qwen 常用的 \[...\] 与 \(...\) 定界符（remark-math 默认不支持）；
 * 2. 行内紧贴文字的 $$...$$（如 `再走时间：$$200 \div 280 = \frac{5}{7}$$`）自动提升为独立块级公式，
 *    同时在 Markdown 表格行内转为 `$\displaystyle ...$` 防止换行劈断表格结构；
 * 3. 含明确 LaTeX 数学算子的 `$ ... $` 首尾多余空格自动收敛为紧贴 `$...$`；
 * 4. 严格跳过围栏代码块（``` / ~~~）与行内反引号（`...`），零误伤代码源码。
 */

import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import type { PluggableList } from 'unified';

/** 全局复用的统一 Remark 插件列表（GFM 表格/删除线 + LaTeX 数学解析） */
export const CHAT_REMARK_PLUGINS: PluggableList = [remarkGfm, remarkMath];

/** 全局复用的统一 Rehype 插件列表（关闭中文字符严格告警，流式未闭合公式平滑容错） */
export const CHAT_REHYPE_PLUGINS: PluggableList = [
  [
    rehypeKatex,
    {
      strict: false,
      throwOnError: false,
      output: 'htmlAndMathml',
    },
  ],
];

const LATEX_CMD_HINT_RE =
  /\\(?:frac|dfrac|tfrac|sqrt|times|div|cdot|pm|mp|approx|neq|ne|leq|le|geq|ge|sum|prod|int|lim|infty|alpha|beta|gamma|delta|theta|pi|sigma|omega|text|mathrm|mathbf|left|right)\b|[_^]/;

/**
 * 归一化非代码区间的数学公式定界符，确保 remark-math + rehype-katex 稳定渲染
 */
export function normalizeMathMarkdown(markdown: string): string {
  if (!markdown) return '';
  // 快速短路：既不含 $ 也不含 \[ / \( 时零开销直通返回
  if (!markdown.includes('$') && !markdown.includes('\\[') && !markdown.includes('\\(')) {
    return markdown;
  }

  const output: string[] = [];
  let i = 0;
  const n = markdown.length;
  let proseBuffer = '';

  const flushProse = () => {
    if (!proseBuffer) return;
    output.push(normalizeProseMathSegment(proseBuffer));
    proseBuffer = '';
  };

  while (i < n) {
    // 1. 跳过围栏代码块 (``` 或 ~~~)
    if (
      (i === 0 || markdown[i - 1] === '\n') &&
      (markdown.startsWith('```', i) || markdown.startsWith('~~~', i))
    ) {
      flushProse();
      const fence = markdown.startsWith('```', i) ? '```' : '~~~';
      const lineEnd = markdown.indexOf('\n', i);
      if (lineEnd === -1) {
        output.push(markdown.slice(i));
        i = n;
        break;
      }
      const closeIdx = markdown.indexOf(`\n${fence}`, lineEnd);
      if (closeIdx === -1) {
        output.push(markdown.slice(i));
        i = n;
        break;
      }
      const afterCloseLine = markdown.indexOf('\n', closeIdx + 1);
      const endPos = afterCloseLine === -1 ? n : afterCloseLine + 1;
      output.push(markdown.slice(i, endPos));
      i = endPos;
      continue;
    }

    // 2. 跳过行内反引号代码 (`...`)
    if (markdown[i] === '`') {
      let tickLen = 0;
      while (i + tickLen < n && markdown[i + tickLen] === '`') tickLen += 1;
      const closer = '`'.repeat(tickLen);
      const closePos = markdown.indexOf(closer, i + tickLen);
      if (closePos !== -1) {
        flushProse();
        output.push(markdown.slice(i, closePos + tickLen));
        i = closePos + tickLen;
        continue;
      }
    }

    proseBuffer += markdown[i];
    i += 1;
  }

  flushProse();
  return output.join('');
}

function normalizeProseMathSegment(segment: string): string {
  let text = segment;

  // 1. 将 \[ ... \] 转为 $$ ... $$
  text = text.replace(/\\\[([\s\S]*?)\\\]/g, (_match, inner: string) => {
    const trimmed = inner.trim();
    if (!trimmed) return _match;
    return `\n\n$$\n${trimmed}\n$$\n\n`;
  });

  // 2. 将 \( ... \) 转为紧贴行内 $...$
  text = text.replace(/\\\(([^\n]*?)\\\)/g, (_match, inner: string) => {
    const trimmed = inner.trim();
    if (!trimmed) return _match;
    return `$${trimmed}$`;
  });

  // 3. 将跨行未独立成段的 $$ ... $$ 规范为标准块级公式
  text = text.replace(/\$\$([\s\S]*?)\$\$/g, (fullMatch, inner: string) => {
    const trimmed = inner.trim();
    if (!trimmed) return fullMatch;
    if (inner.includes('\n')) {
      return `\n\n$$\n${trimmed}\n$$\n\n`;
    }
    return fullMatch;
  });

  // 4. 按行处理单行内的 $$...$$ 与带多余空格的 $ ... $
  const lines = text.split('\n');
  const normalizedLines = lines.map((line) => {
    const trimmedLine = line.trim();
    if (!trimmedLine) return line;

    const isTableRow = trimmedLine.startsWith('|') && trimmedLine.includes('|', 1);

    let nextLine = line;
    if (nextLine.includes('$$') && trimmedLine !== '$$') {
      if (isTableRow) {
        // 表格单元格内禁止插入换行，转为行内 displaystyle 保持大号分式且不破坏表格
        nextLine = nextLine.replace(/\$\$([^\n$]+?)\$\$/g, (_m, inner: string) => {
          const clean = inner.trim();
          return clean ? `$\\displaystyle ${clean}$` : _m;
        });
      } else {
        // 普通段落行内的 $$...$$ 展开为独立块级公式，支持同行连续多个 $$a$$ $$b$$
        nextLine = nextLine.replace(/\$\$([^\n$]+?)\$\$/g, (_m, inner: string) => {
          const clean = inner.trim();
          return clean ? `\n\n$$\n${clean}\n$$\n\n` : _m;
        });
      }
    }

    // 收敛带明显 LaTeX 命令但内侧多写了空格的单美元公式（如 `$ 180 \times 2 $` -> `$180 \times 2$`）
    nextLine = nextLine.replace(
      /(?<!\$)\$(?!\$)\s+([^\n$]+?)\s*\$(?!\$)|(?<!\$)\$(?!\$)\s*([^\n$]+?)\s+\$(?!\$)/g,
      (m, g1: string | undefined, g2: string | undefined) => {
        const body = (g1 ?? g2 ?? '').trim();
        if (body && LATEX_CMD_HINT_RE.test(body)) {
          return `$${body}$`;
        }
        return m;
      }
    );

    return nextLine;
  });

  return normalizedLines.join('\n').replace(/\n{3,}/g, '\n\n');
}

