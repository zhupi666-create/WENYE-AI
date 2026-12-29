/**
 * 轻量 Markdown 渲染器（无第三方依赖）。
 *
 * 支持：标题、段落（按块而非逐行堆叠）、有序/无序/嵌套列表、GFM 表格、
 * 引用、代码块、分隔线，以及粗体、斜体、行内代码、链接与 [1] 引用角标。
 * 输出为可安全插入 v-html 的 HTML 字符串。
 */

const ESCAPE_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }

const CJK_EDGE = /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]/

export function escapeHtml(value = '') {
  return String(value).replace(/[&<>"]/g, (char) => ESCAPE_MAP[char])
}

function renderInline(text = '') {
  let out = escapeHtml(text)
  out = out.replace(/`([^`]+)`/g, '<code>$1</code>')
  out = out.replace(/~~(.+?)~~/g, '<del>$1</del>')
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
  out = out.replace(/\[(\d{1,3})\]/g, '<button type="button" class="citation-link" data-citation-index="$1">[$1]</button>')
  return out
}

function splitTableRow(line) {
  const trimmed = String(line || '').trim().replace(/^\|/, '').replace(/\|$/, '')
  return trimmed.split('|').map((cell) => cell.trim())
}

function isTableDelimiter(line) {
  return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(String(line || ''))
}

function joinParagraph(previous, next) {
  if (!previous) return next
  if (CJK_EDGE.test(previous.slice(-1)) || CJK_EDGE.test(next.slice(0, 1))) return previous + next
  return `${previous} ${next}`
}

function isBlockStart(lines, index) {
  const line = lines[index] || ''
  if (!line.trim()) return true
  if (/^\s*(```|~~~)/.test(line)) return true
  if (/^#{1,6}\s+/.test(line)) return true
  if (/^\s*>\s?/.test(line)) return true
  if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) return true
  if (/^\s{0,3}(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) return true
  if (line.includes('|') && isTableDelimiter(lines[index + 1])) return true
  return false
}

function parseTable(lines, start) {
  const headers = splitTableRow(lines[start])
  const rows = []
  let index = start + 2
  while (index < lines.length && lines[index].includes('|') && lines[index].trim()) {
    rows.push(splitTableRow(lines[index]))
    index += 1
  }
  const head = headers.map((cell) => `<th>${renderInline(cell)}</th>`).join('')
  const body = rows
    .map((cells) => '<tr>' + headers.map((_, cellIndex) => `<td>${renderInline(cells[cellIndex] || '')}</td>`).join('') + '</tr>')
    .join('')
  return [`<div class="markdown-table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`, index]
}

function parseList(lines, start) {
  const stack = []
  let html = ''
  let index = start
  while (index < lines.length) {
    const line = lines[index]
    const match = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/)
    if (!match) {
      const nextContent = lines.slice(index + 1).find((item) => item.trim())
      if (!line.trim() && nextContent && /^\s*([-*+]|\d+[.)])\s+/.test(nextContent)) {
        index += 1
        continue
      }
      break
    }
    const indent = match[1].replace(/\t/g, '  ').length
    const tag = /\d/.test(match[2]) ? 'ol' : 'ul'
    while (stack.length && indent < stack[stack.length - 1].indent) {
      html += `</li></${stack.pop().tag}>`
    }
    if (!stack.length || indent > stack[stack.length - 1].indent) {
      stack.push({ indent, tag })
      html += `<${tag}>`
    } else if (tag !== stack[stack.length - 1].tag) {
      html += `</li></${stack.pop().tag}>`
      stack.push({ indent, tag })
      html += `<${tag}>`
    } else {
      html += '</li>'
    }
    html += `<li>${renderInline(match[3])}`
    index += 1
  }
  while (stack.length) {
    html += `</li></${stack.pop().tag}>`
  }
  return [html, index]
}

function parseBlockquote(lines, start) {
  const inner = []
  let index = start
  while (index < lines.length && /^\s*>\s?/.test(lines[index])) {
    inner.push(lines[index].replace(/^\s*>\s?/, ''))
    index += 1
  }
  const body = inner
    .filter((line) => line.trim())
    .map((line) => (line.match(/^\s*([-*+]|\d+[.)])\s+/) ? `<div class="md-quote-item">${renderInline(line.replace(/^\s*([-*+]|\d+[.)])\s+/, ''))}</div>` : `<p>${renderInline(line)}</p>`))
    .join('')
  return [`<blockquote>${body}</blockquote>`, index]
}

export function renderMarkdown(value = '') {
  const text = String(value || '').replace(/\r\n?/g, '\n')
  if (!text.trim()) return ''
  const lines = text.split('\n')
  const html = []
  let index = 0
  while (index < lines.length) {
    const line = lines[index]
    if (!line.trim()) {
      index += 1
      continue
    }
    const fence = line.match(/^\s*(```|~~~)(.*)$/)
    if (fence) {
      const code = []
      index += 1
      while (index < lines.length && !new RegExp(`^\\s*${fence[1]}`).test(lines[index])) {
        code.push(lines[index])
        index += 1
      }
      index += 1
      html.push(`<pre class="md-code"><code>${escapeHtml(code.join('\n'))}</code></pre>`)
      continue
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/)
    if (heading) {
      const level = Math.min(heading[1].length + 1, 6)
      html.push(`<h${level}>${renderInline(heading[2])}</h${level}>`)
      index += 1
      continue
    }
    if (/^\s{0,3}(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      html.push('<hr>')
      index += 1
      continue
    }
    if (line.includes('|') && isTableDelimiter(lines[index + 1])) {
      const [table, next] = parseTable(lines, index)
      html.push(table)
      index = next
      continue
    }
    if (/^\s*>\s?/.test(line)) {
      const [quote, next] = parseBlockquote(lines, index)
      html.push(quote)
      index = next
      continue
    }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      const [list, next] = parseList(lines, index)
      html.push(list)
      index = next
      continue
    }
    let paragraph = ''
    while (index < lines.length && !isBlockStart(lines, index)) {
      paragraph = joinParagraph(paragraph, lines[index].trim())
      index += 1
    }
    if (paragraph) html.push(`<p>${renderInline(paragraph)}</p>`)
  }
  return html.join('\n')
}

export default renderMarkdown
