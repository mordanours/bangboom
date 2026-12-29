import { Children, isValidElement, useMemo, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { Check, ChevronDown, ChevronRight, Copy, Terminal } from "lucide-react";
import { formatBytes } from "../lib/format";

export const LARGE_OUTPUT_THRESHOLD = 2000;
const PREVIEW_MAX_LINES = 3;
const PREVIEW_MAX_CHARS = 180;

export interface OutputSegment {
  type: "markdown" | "collapsed";
  content: string;
  language?: string;
  label?: string;
  streaming?: boolean;
}

function estimateUtf8Bytes(text: string): number {
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff) {
      bytes += 4;
      i += 1;
    } else bytes += 3;
  }
  return bytes;
}

function countLines(text: string): number {
  if (!text) return 0;
  let count = 1;
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) count += 1;
  }
  return count;
}

function buildOneLinePreview(text: string): string {
  const lines = text.split(/\r?\n/);
  const picked: string[] = [];
  let accLen = 0;
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;
    const remaining = PREVIEW_MAX_CHARS - accLen;
    if (remaining <= 0) break;
    if (line.length > remaining) {
      picked.push(`${line.slice(0, Math.max(12, remaining - 1))}…`);
      accLen = PREVIEW_MAX_CHARS;
      break;
    }
    picked.push(line);
    accLen += line.length + 3;
    if (picked.length >= PREVIEW_MAX_LINES) break;
  }
  if (!picked.length) return "（空白输出）";
  const joined = picked.join("  ↵  ");
  return joined.length > PREVIEW_MAX_CHARS
    ? `${joined.slice(0, PREVIEW_MAX_CHARS - 1)}…`
    : joined;
}

function detectOutputLabel(content: string, language?: string, explicitLabel?: string): string {
  if (explicitLabel) return explicitLabel;
  const lang = (language || "").trim().toLowerCase();
  if (lang === "json" || lang === "jsonc" || lang === "jsonl") return "JSON 输出";
  if (lang) return `${lang.toUpperCase()} 输出`;
  const trimmed = content.trimStart();
  if (trimmed.startsWith("{") || trimmed.startsWith("[")) return "JSON 输出";
  if (trimmed.startsWith("<!DOCTYPE") || trimmed.startsWith("<html")) return "HTML 输出";
  return "沙箱 / 工具输出";
}

function scanJsonEndIndex(text: string, startIdx: number): number {
  const openChar = text[startIdx];
  const closeChar = openChar === "{" ? "}" : "]";
  let depth = 0;
  let inString = false;
  let escaped = false;

  for (let i = startIdx; i < text.length; i += 1) {
    const ch = text[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
      continue;
    }
    if (ch === '"') {
      inString = true;
      continue;
    }
    if (ch === openChar) {
      depth += 1;
    } else if (ch === closeChar) {
      depth -= 1;
      if (depth === 0) {
        return i + 1;
      }
    }
  }
  // Unclosed / streaming / truncated large JSON: consume through the end.
  return text.length;
}

function looksLikeRawLargeOutput(block: string): boolean {
  const trimmed = block.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith("{") || trimmed.startsWith("[")) return true;
  if (/^(标准输出|错误输出|stdout|stderr|Traceback|File "|INFO |DEBUG |WARN|ERROR|\d{4}-\d{2}-\d{2}[T ])/i.test(trimmed)) {
    return true;
  }
  let maxLineLen = 0;
  const lines = trimmed.split(/\r?\n/);
  for (const line of lines) {
    if (line.length > maxLineLen) maxLineLen = line.length;
    if (maxLineLen >= 400) return true;
  }
  // High ratio of JSON/code/log syntax characters in a large single paragraph without headings.
  let syntaxChars = 0;
  const sample = trimmed.slice(0, 1500);
  for (let i = 0; i < sample.length; i += 1) {
    const ch = sample[i];
    if (
      ch === "{" ||
      ch === "}" ||
      ch === "[" ||
      ch === "]" ||
      ch === '"' ||
      ch === ":" ||
      ch === ";" ||
      ch === "=" ||
      ch === "|" ||
      ch === "\\"
    ) {
      syntaxChars += 1;
    }
  }
  return syntaxChars / sample.length >= 0.09;
}

function splitUnfencedLargeBlocks(
  text: string,
  threshold: number,
  streaming: boolean
): OutputSegment[] {
  if (text.length <= threshold) {
    return text ? [{ type: "markdown", content: text }] : [];
  }

  const segments: OutputSegment[] = [];
  let cursor = 0;
  const n = text.length;

  const pushMarkdown = (slice: string) => {
    if (!slice) return;
    const prev = segments[segments.length - 1];
    if (prev && prev.type === "markdown") {
      prev.content += slice;
    } else {
      segments.push({ type: "markdown", content: slice });
    }
  };

  while (cursor < n) {
    // Look for a raw JSON blob starting at line start or right after a colon/whitespace.
    let jsonStart = -1;
    for (let i = cursor; i < n; i += 1) {
      const ch = text[i];
      if (ch !== "{" && ch !== "[") continue;
      const prevCh = i === 0 ? "\n" : text[i - 1];
      if (prevCh === "\n" || prevCh === "\r" || prevCh === " " || prevCh === "\t" || prevCh === ":" || prevCh === "：") {
        // Quick lookahead to avoid matching prose brackets like "[注意]".
        const nextSlice = text.slice(i + 1, i + 80).trimStart();
        const looksJson =
          (ch === "{" &&
            (nextSlice.startsWith('"') ||
              nextSlice.startsWith("'") ||
              nextSlice.startsWith("}"))) ||
          (ch === "[" &&
            (nextSlice.startsWith("{") ||
              nextSlice.startsWith("[") ||
              nextSlice.startsWith('"') ||
              nextSlice.startsWith("'") ||
              /^-?\d/.test(nextSlice)));
        if (looksJson) {
          jsonStart = i;
          break;
        }
      }
    }

    if (jsonStart !== -1) {
      const jsonEnd = scanJsonEndIndex(text, jsonStart);
      const jsonLen = jsonEnd - jsonStart;
      if (jsonLen > threshold) {
        if (jsonStart > cursor) {
          pushMarkdown(text.slice(cursor, jsonStart));
        }
        segments.push({
          type: "collapsed",
          content: text.slice(jsonStart, jsonEnd),
          language: "json",
          label: "JSON 输出",
          streaming: streaming && jsonEnd === n,
        });
        cursor = jsonEnd;
        continue;
      }
      // Small JSON: skip past it and keep scanning.
      pushMarkdown(text.slice(cursor, Math.max(jsonEnd, jsonStart + 1)));
      cursor = Math.max(jsonEnd, jsonStart + 1);
      continue;
    }

    pushMarkdown(text.slice(cursor));
    break;
  }

  // Second pass: inside remaining markdown segments, collapse any giant single raw/data paragraph > threshold.
  const refined: OutputSegment[] = [];
  for (const seg of segments) {
    if (seg.type !== "markdown" || seg.content.length <= threshold) {
      refined.push(seg);
      continue;
    }
    const parts = seg.content.split(/(\r?\n\s*\r?\n)/);
    let mdBuf = "";
    const flushMd = () => {
      if (mdBuf) {
        refined.push({ type: "markdown", content: mdBuf });
        mdBuf = "";
      }
    };
    for (const part of parts) {
      if (part.length > threshold && !/^\s*#{1,6}\s/.test(part) && looksLikeRawLargeOutput(part)) {
        flushMd();
        refined.push({
          type: "collapsed",
          content: part.trim(),
          label: detectOutputLabel(part),
        });
      } else {
        mdBuf += part;
      }
    }
    flushMd();
  }

  return refined;
}

/**
 * Split message text into lightweight markdown segments and collapsed large-output segments
 * BEFORE ReactMarkdown parses it, so 64KB sandbox/JSON outputs never stall rendering or push
 * approval cards off-screen.
 */
export function splitLargeOutputs(
  text: string,
  threshold: number = LARGE_OUTPUT_THRESHOLD,
  streaming: boolean = false
): OutputSegment[] {
  if (!text) return [];
  if (text.length <= threshold) {
    return [{ type: "markdown", content: text }];
  }

  const lines = text.split("\n");
  const rawSegments: OutputSegment[] = [];
  let normalLines: string[] = [];

  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let fenceLang = "";
  let fenceOpenLine = "";
  let fenceBodyLines: string[] = [];

  const flushNormal = () => {
    if (!normalLines.length) return;
    const chunk = normalLines.join("\n");
    normalLines = [];
    rawSegments.push(...splitUnfencedLargeBlocks(chunk, threshold, streaming));
  };

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (!inFence) {
      const openMatch = line.match(/^\s{0,3}(`{3,}|~{3,})([^\n]*)$/);
      if (openMatch) {
        flushNormal();
        inFence = true;
        fenceChar = openMatch[1][0];
        fenceLen = openMatch[1].length;
        fenceLang = openMatch[2].trim().split(/\s+/)[0] || "";
        fenceOpenLine = line;
        fenceBodyLines = [];
        continue;
      }
      normalLines.push(line);
    } else {
      const closeRe = new RegExp(`^\\s{0,3}${fenceChar}{${fenceLen},}\\s*$`);
      if (closeRe.test(line)) {
        const body = fenceBodyLines.join("\n");
        if (body.length > threshold) {
          rawSegments.push({
            type: "collapsed",
            content: body,
            language: fenceLang || undefined,
            label: detectOutputLabel(body, fenceLang),
          });
        } else {
          normalLines.push(fenceOpenLine, ...fenceBodyLines, line);
        }
        inFence = false;
        fenceChar = "";
        fenceLen = 0;
        fenceLang = "";
        fenceOpenLine = "";
        fenceBodyLines = [];
      } else {
        fenceBodyLines.push(line);
      }
    }
  }

  if (inFence) {
    const body = fenceBodyLines.join("\n");
    if (body.length > threshold) {
      rawSegments.push({
        type: "collapsed",
        content: body,
        language: fenceLang || undefined,
        label: detectOutputLabel(body, fenceLang),
        streaming,
      });
    } else {
      normalLines.push(fenceOpenLine, ...fenceBodyLines);
    }
  }

  flushNormal();
  return rawSegments;
}

export function CollapsibleOutputBlock({
  content,
  language,
  label,
  streaming = false,
  defaultExpanded = false,
  className = "",
}: {
  content: string;
  language?: string;
  label?: string;
  streaming?: boolean;
  defaultExpanded?: boolean;
  className?: string;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [copied, setCopied] = useState(false);

  const meta = useMemo(() => {
    const charCount = content.length;
    const byteCount = estimateUtf8Bytes(content);
    const lines = countLines(content);
    const preview = buildOneLinePreview(content);
    const displayLabel = detectOutputLabel(content, language, label);
    return { charCount, byteCount, lines, preview, displayLabel };
  }, [content, language, label]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard unavailable
    }
  };

  return (
    <div
      className={`my-2 rounded-xl border border-line bg-oat/80 overflow-hidden not-prose font-sans-ui ${className}`.trim()}
    >
      <div className="flex items-center gap-2 px-3 py-2 min-w-0">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          className="flex-1 min-w-0 flex items-center gap-2 text-left hover:text-ink transition-colors"
        >
          {expanded ? (
            <ChevronDown className="w-3.5 h-3.5 text-muted shrink-0" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-muted shrink-0" />
          )}
          <Terminal className="w-3.5 h-3.5 text-subtle shrink-0" aria-hidden />
          <span className="chip shrink-0">{meta.displayLabel}</span>
          <span className="num text-[11.5px] text-subtle shrink-0">
            {formatBytes(meta.byteCount)} · {meta.charCount.toLocaleString("zh-CN")} 字符 ·{" "}
            {meta.lines.toLocaleString("zh-CN")} 行
          </span>
          {!expanded && (
            <span className="num text-[11.5px] text-muted truncate min-w-0 flex-1 hidden sm:inline">
              {meta.preview}
            </span>
          )}
          {streaming && (
            <span className="text-[11px] text-ok shrink-0">接收中…</span>
          )}
          <span className="text-[12px] font-medium text-ink shrink-0 ml-auto">
            {expanded ? "收起" : "展开"}
          </span>
        </button>

        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label="复制完整输出"
          title="复制完整输出"
          className="btn-icon !w-6 !h-6 shrink-0"
        >
          {copied ? <Check className="w-3.5 h-3.5 text-ok" /> : <Copy className="w-3.5 h-3.5" />}
        </button>
      </div>

      {/* On narrow screens, show the compact one-line preview directly underneath the summary bar */}
      {!expanded && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="sm:hidden block w-full text-left px-3 pb-2 -mt-0.5 num text-[11.5px] text-muted truncate"
        >
          {meta.preview}
        </button>
      )}

      {/* Full output is ONLY mounted into the DOM when expanded, saving layout & memory */}
      {expanded && (
        <div className="border-t border-line bg-ink text-canvas">
          <pre className="!m-0 !border-0 !rounded-none max-h-[460px] overflow-auto !px-3.5 !py-3 !bg-ink !text-canvas num !text-[12px] !leading-[1.55] whitespace-pre-wrap break-all">
            <code>{content}</code>
          </pre>
          <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-t border-line-dark bg-charcoal text-[11.5px] text-canvas/80">
            <span className="num">
              共 {meta.charCount.toLocaleString("zh-CN")} 字符（{formatBytes(meta.byteCount)}）
            </span>
            <button
              type="button"
              onClick={() => setExpanded(false)}
              className="hover:text-canvas transition-colors font-medium"
            >
              收起输出
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function extractTextFromNode(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractTextFromNode).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractTextFromNode(node.props.children);
  }
  return "";
}

function extractCodeLanguage(children: ReactNode): string | undefined {
  const arr = Children.toArray(children);
  if (arr.length === 1 && isValidElement<{ className?: string }>(arr[0])) {
    const cls = arr[0].props.className || "";
    const match = cls.match(/language-([a-zA-Z0-9_-]+)/);
    if (match) return match[1];
  }
  return undefined;
}

const MARKDOWN_COMPONENTS: Components = {
  pre({ children, ...rest }) {
    const rawText = extractTextFromNode(children).replace(/\n$/, "");
    if (rawText.length > LARGE_OUTPUT_THRESHOLD) {
      const lang = extractCodeLanguage(children);
      return <CollapsibleOutputBlock content={rawText} language={lang} />;
    }
    return <pre {...rest}>{children}</pre>;
  },
};

export function RichMessageContent({
  content,
  streaming = false,
}: {
  content: string;
  streaming?: boolean;
}) {
  const segments = useMemo(
    () => splitLargeOutputs(content, LARGE_OUTPUT_THRESHOLD, streaming),
    [content, streaming]
  );

  if (segments.length === 1 && segments[0].type === "markdown") {
    return (
      <div className="prose-anthropic">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
          {segments[0].content}
        </ReactMarkdown>
      </div>
    );
  }

  return (
    <div className="space-y-1">
      {segments.map((seg, idx) =>
        seg.type === "collapsed" ? (
          <CollapsibleOutputBlock
            key={`col_${idx}_${seg.language || "raw"}`}
            content={seg.content}
            language={seg.language}
            label={seg.label}
            streaming={seg.streaming}
          />
        ) : seg.content.trim() ? (
          <div key={`md_${idx}`} className="prose-anthropic">
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
              {seg.content}
            </ReactMarkdown>
          </div>
        ) : null
      )}
    </div>
  );
}

/**
 * Renders system_card text (such as sandbox stdout/stderr or tool execution receipts).
 * Collapses outputs over ~2000 chars into a one-line summary so they never push approval cards down.
 */
export function SystemCardContent({ content }: { content: string }) {
  const parsed = useMemo(() => {
    if (content.length <= LARGE_OUTPUT_THRESHOLD) {
      return { collapsed: false as const };
    }
    const nlIdx = content.indexOf("\n");
    const firstLine = nlIdx > 0 ? content.slice(0, nlIdx).trim() : "";
    const rest = nlIdx > 0 ? content.slice(nlIdx + 1).trim() : "";
    if (firstLine && firstLine.length <= 180 && rest.length > LARGE_OUTPUT_THRESHOLD / 2) {
      const cleanBody = rest.replace(/^标准输出：\s*\n?```[^\n]*\n([\s\S]*?)\n?```\s*$/, "$1");
      return {
        collapsed: true as const,
        header: firstLine,
        body: cleanBody,
      };
    }
    return {
      collapsed: true as const,
      header: "",
      body: content,
    };
  }, [content]);

  if (!parsed.collapsed) {
    return (
      <div className="text-[13px] text-subtle whitespace-pre-wrap break-words">{content}</div>
    );
  }

  return (
    <div className="space-y-1.5">
      {parsed.header && (
        <div className="text-[13px] text-subtle whitespace-pre-wrap break-words">
          {parsed.header}
        </div>
      )}
      <CollapsibleOutputBlock content={parsed.body} label="沙箱 / 工具输出" className="!my-0" />
    </div>
  );
}
