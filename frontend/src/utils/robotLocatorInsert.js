/* 定位候选一键插入：只做确定性的文本编辑，不调用模型。
 *
 * 两种落点：
 *   1. 光标 / 选区落在已有步骤行：替换那一行的定位参数，保留关键字、缩进和后面的参数；
 *   2. 光标在空行：按当前模板插入一整行，例如 Click Element    xpath=...
 *
 * 所有函数都不碰 DOM，方便直接拿 Node 跑边界用例；组件只负责把结果写回 textarea。
 */

export const LOCATOR_TEMPLATES = [
  { id: 'click', label: '点击元素', keyword: 'Click Element', tail: '' },
  { id: 'input', label: '输入文本', keyword: 'Input Text', tail: '    ' },
  { id: 'wait', label: '等待可见', keyword: 'Wait Until Element Is Visible', tail: '' },
  { id: 'visible', label: '断言可见', keyword: 'Element Should Be Visible', tail: '' },
  { id: 'text', label: '获取文本', keyword: 'Get Text', tail: '' },
  { id: 'raw', label: '仅定位', keyword: '', tail: '' },
]

export function getLocatorTemplate(id) {
  return LOCATOR_TEMPLATES.find(item => item.id === id) || LOCATOR_TEMPLATES[0]
}

// SeleniumLibrary 常见的「后面紧跟定位」关键字，用来认出嵌套在 Run Keyword 里的步骤。
const LOCATOR_KEYWORDS = new Set([
  'Click Element', 'Click Link', 'Click Button', 'Click Image', 'Double Click Element',
  'Input Text', 'Input Password', 'Press Keys', 'Select Checkbox', 'Unselect Checkbox',
  'Select From List By Value', 'Select From List By Label', 'Select From List By Index',
  'Wait Until Element Is Visible', 'Wait Until Element Is Not Visible',
  'Wait Until Element Contains', 'Wait Until Element Is Enabled',
  'Wait Until Element Is Not Enabled', 'Wait Until Page Contains Element',
  'Element Should Be Visible', 'Element Should Not Be Visible', 'Element Should Contain',
  'Element Should Not Contain', 'Element Text Should Be', 'Element Should Be Enabled',
  'Element Should Be Disabled', 'Element Should Be Focused',
  'Element Attribute Value Should Be', 'Page Should Contain Element',
  'Page Should Not Contain Element', 'Get Text', 'Get Value', 'Get Element Attribute',
  'Scroll Element Into View', 'Drag And Drop', 'Mouse Over', 'Focus', 'Choose File',
].map(normalizeKeyword))

// Robot 的控制结构不是普通关键字调用，不能把定位硬塞进它们的第二个参数。
const CONTROL_WORDS = new Set([
  'FOR', 'END', 'IF', 'ELSE', 'ELSE IF', 'WHILE', 'TRY', 'EXCEPT', 'FINALLY',
  'BREAK', 'CONTINUE', 'RETURN', 'VAR', 'GROUP',
])

const ASSIGN_RE = /^[$@&]\{[^}]+\}\s*=?$/
const LOCATOR_PREFIX_RE = /^(?:xpath|css|id|name|class|tag|link|partial\s+link|dom|jquery|sizzle|accessibility\s+id|data-testid)\s*=/i
const SECTION_RE = /^\s*\*{3}\s*(.*?)\s*\*{3}\s*$/
const SECTION_OK_RE = /(?:test\s*cases?|tasks?|keywords?)/i

function normalizeKeyword(value) {
  return String(value || '').trim().replace(/\s+/g, ' ')
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value))
}

function lineAt(text, pos) {
  const safe = clamp(Number(pos) || 0, 0, text.length)
  const start = safe === 0 ? 0 : text.lastIndexOf('\n', safe - 1) + 1
  let end = text.indexOf('\n', safe)
  if (end < 0) end = text.length
  let no = 1
  for (let i = 0; i < start; i += 1) {
    if (text.charCodeAt(i) === 10) no += 1
  }
  return { start, end, no, text: text.slice(start, end) }
}

// 按 Robot 的单元格规则拆行：两个以上空格或 Tab 是分隔符，单个空格留在单元格里。
function splitRobotLine(line) {
  const indentMatch = /^[ \t]*/.exec(line)
  const indent = indentMatch ? indentMatch[0] : ''
  const body = line.slice(indent.length)
  const cells = []
  if (!body) return { indent, cells }
  const sepRe = /(?:[ \t]{2,}|\t+)/g
  let last = 0
  let match
  while ((match = sepRe.exec(body))) {
    if (match.index > last) {
      const text = body.slice(last, match.index)
      const start = indent.length + last
      cells.push({ text, start, end: start + text.length })
    }
    last = sepRe.lastIndex
  }
  if (last < body.length) {
    const text = body.slice(last)
    const start = indent.length + last
    cells.push({ text, start, end: start + text.length })
  }
  return { indent, cells }
}

function looksLikeLocator(value) {
  const s = String(value || '').trim()
  if (!s) return false
  if (LOCATOR_PREFIX_RE.test(s)) return true
  return s.startsWith('//') || s.startsWith('(//') || s.startsWith('.//') || s.startsWith('./')
}

function sectionAt(lines, lineIndex) {
  for (let i = lineIndex - 1; i >= 0; i -= 1) {
    const match = SECTION_RE.exec(lines[i])
    if (match) return match[1].trim()
  }
  return ''
}

function guessIndent(lines, lineIndex) {
  for (let i = lineIndex - 1; i >= 0; i -= 1) {
    const raw = lines[i]
    if (!raw.trim()) continue
    if (SECTION_RE.test(raw)) continue
    const indent = (/^[ \t]*/.exec(raw) || [''])[0]
    // 上一行有缩进就沿用；遇到用例标题/关键字定义（顶格）则回到标准 4 空格。
    return indent || '    '
  }
  return '    '
}

function statementFor(template, locator, indent) {
  if (!template.keyword) return `${indent}${locator}`
  return `${indent}${template.keyword}    ${locator}${template.tail || ''}`
}

function replaceOnLine(source, line, template, locator, caretAt) {
  const lines = source.split('\n')
  const lineIndex = line.no - 1
  const trimmed = line.text.trim()

  if (!trimmed) {
    const indent = line.text || guessIndent(lines, lineIndex)
    const statement = statementFor(template, locator, indent)
    const text = source.slice(0, line.start) + statement + source.slice(line.end)
    const caret = line.start + statement.length
    return {
      ok: true,
      text,
      selectionStart: caret,
      selectionEnd: caret,
      mode: 'insert',
      line: line.no,
      keyword: template.keyword,
      message: template.keyword
        ? (template.id === 'input'
          ? `已插入 Input Text（第 ${line.no} 行），接着补上要输入的文本`
          : `已插入 ${template.keyword}（第 ${line.no} 行），检查后点保存`)
        : `已插入定位（第 ${line.no} 行），检查后点保存`,
    }
  }

  if (trimmed.startsWith('***') || SECTION_RE.test(line.text)) {
    return { ok: false, error: '当前行是分节标题，不是步骤行；请把光标放到步骤行或空行' }
  }
  if (trimmed.startsWith('#')) {
    return { ok: false, error: '当前行是注释，不是步骤行；请把光标放到步骤行或空行' }
  }
  const section = sectionAt(lines, lineIndex)
  if (section && !SECTION_OK_RE.test(section)) {
    return { ok: false, error: `当前在「${section}」分节里，这里不能插入步骤定位` }
  }

  const { indent, cells } = splitRobotLine(line.text)
  if (!indent) {
    return { ok: false, error: '当前行是标题或关键字定义，不是步骤行；请把光标放到步骤行或空行' }
  }
  if (!cells.length) {
    return { ok: false, error: '当前行没有可插入的位置，请把光标放到步骤行或空行' }
  }

  const first = cells[0].text.trim()
  if (first.startsWith('[') && first.endsWith(']')) {
    return { ok: false, error: `当前行是设置项（${first}），不是步骤行` }
  }
  if (first === '...') {
    return { ok: false, error: '当前行是续行，请把光标放到真正的步骤行' }
  }
  if (CONTROL_WORDS.has(first.toUpperCase())) {
    return { ok: false, error: `当前行是流程控制语句（${first}），请把光标放到具体步骤行` }
  }

  let keywordIndex = 0
  while (keywordIndex < cells.length && ASSIGN_RE.test(cells[keywordIndex].text.trim())) {
    keywordIndex += 1
  }
  if (keywordIndex >= cells.length) {
    return { ok: false, error: '这一行只有赋值，没有可替换的关键字调用' }
  }

  // Robot 里以 # 开头的单元格是注释，不能当成定位参数替换。
  const commentIndex = cells.findIndex((cell, i) => i > keywordIndex && cell.text.trim().startsWith('#'))
  const argEnd = commentIndex >= 0 ? commentIndex : cells.length
  let targetIndex = -1
  const caret = clamp(Number(caretAt) || 0, line.start, line.end)
  // 用户把光标放进后面的某个定位参数（例如 Drag And Drop 的第二个参数）时，优先改它。
  for (let i = keywordIndex + 1; i < argEnd; i += 1) {
    const cell = cells[i]
    if (caret >= cell.start && caret <= cell.end && looksLikeLocator(cell.text)) {
      targetIndex = i
      break
    }
  }
  // Run Keyword If / Wait Until Keyword Succeeds 这类嵌套调用：找到内层关键字后面的定位。
  if (targetIndex < 0) {
    for (let i = keywordIndex + 1; i < argEnd; i += 1) {
      if (LOCATOR_KEYWORDS.has(normalizeKeyword(cells[i].text))) {
        targetIndex = i + 1
        break
      }
    }
  }
  if (targetIndex < 0) {
    for (let i = keywordIndex + 1; i < argEnd; i += 1) {
      if (looksLikeLocator(cells[i].text)) {
        targetIndex = i
        break
      }
    }
  }
  if (targetIndex < 0) targetIndex = keywordIndex + 1

  if (targetIndex >= argEnd) {
    const sep = '    '
    const commentCell = commentIndex >= 0 ? cells[commentIndex] : null
    let newLine
    let locatorStart
    if (commentCell) {
      // 把定位塞在行尾注释前面，注释本身保持原样。
      newLine = line.text.slice(0, commentCell.start) + locator + sep + line.text.slice(commentCell.start)
      locatorStart = commentCell.start
    } else {
      const base = line.text.replace(/[ \t]+$/, '')
      newLine = `${base}${sep}${locator}`
      locatorStart = base.length + sep.length
    }
    const text = source.slice(0, line.start) + newLine + source.slice(line.end)
    const nextCaret = line.start + locatorStart + locator.length
    return {
      ok: true,
      text,
      selectionStart: nextCaret,
      selectionEnd: nextCaret,
      mode: 'append',
      line: line.no,
      keyword: normalizeKeyword(cells[keywordIndex].text),
      message: `已把定位追加到第 ${line.no} 行，检查后点保存`,
    }
  }

  const cell = cells[targetIndex]
  const newLine = line.text.slice(0, cell.start) + locator + line.text.slice(cell.end)
  const text = source.slice(0, line.start) + newLine + source.slice(line.end)
  const nextCaret = line.start + cell.start + locator.length
  return {
    ok: true,
    text,
    selectionStart: nextCaret,
    selectionEnd: nextCaret,
    mode: 'replace',
    line: line.no,
    keyword: normalizeKeyword(cells[keywordIndex].text),
    message: `已替换第 ${line.no} 行的定位，检查后点保存`,
  }
}

/**
 * 把定位写进 Robot 文本。
 *
 * @param {object} input
 * @param {string} input.text 当前编辑草稿
 * @param {number} input.selectionStart textarea 选区起点
 * @param {number} input.selectionEnd textarea 选区终点
 * @param {string} input.locator 候选定位（如 xpath=... / css=...）
 * @param {string} input.templateId 空行插入整行时使用的模板
 * @returns {{ok: true, text: string, selectionStart: number, selectionEnd: number,
 *   mode: string, line: number, keyword: string, message: string} |
 *   {ok: false, error: string}}
 */
export function insertLocatorIntoRobotText({ text, selectionStart, selectionEnd, locator, templateId }) {
  const source = String(text == null ? '' : text)
  const value = String(locator == null ? '' : locator).trim()
  if (!value) return { ok: false, error: '定位为空，无法插入' }

  const template = getLocatorTemplate(templateId)
  const start = clamp(Number(selectionStart) || 0, 0, source.length)
  const end = clamp(Number(selectionEnd) == null ? start : Number(selectionEnd), start, source.length)

  if (end > start) {
    const firstLine = lineAt(source, start)
    const lastLine = lineAt(source, end - 1)
    if (firstLine.start !== lastLine.start) {
      return { ok: false, error: '一次只能处理一行，请只选中一行或取消选中' }
    }
    const prefix = source.slice(firstLine.start, start)
    const suffix = end >= firstLine.end ? '' : source.slice(end, firstLine.end)
    const selected = source.slice(start, end).trim()
    const wholeLine = selected && !prefix.trim() && !suffix.trim()
    if (wholeLine) {
      return replaceOnLine(source, firstLine, template, value, start)
    }
    const newText = source.slice(0, start) + value + source.slice(end)
    const caret = start + value.length
    return {
      ok: true,
      text: newText,
      selectionStart: caret,
      selectionEnd: caret,
      mode: 'selection',
      line: firstLine.no,
      keyword: template.keyword,
      message: `已用新定位替换选中的内容（第 ${firstLine.no} 行），检查后点保存`,
    }
  }

  const line = lineAt(source, start)
  return replaceOnLine(source, line, template, value, start)
}
