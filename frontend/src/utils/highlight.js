/* highlight.js 的语言注册。
   为什么不用现成的全量包：全量 190 种语言 ~1MB，这个页面只需要两种语法家族
   （Robot Framework + 前端脚本），按需注册后进入主包的部分不到 20KB。

   Robot Framework 官方没有进 highlight.js（社区 PR 一直没合），
   所以这里自己写一份语言定义：段标题、方括号设置项、变量、注释、字符串。
   中文步骤关键字不上色 —— RF 的步骤名是任意中文，正则认不准，
   强行给首列上色会把 [Tags] 后面的值也染成关键字。 */

import hljs from 'highlight.js/lib/core'
import typescript from 'highlight.js/lib/languages/typescript'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import yaml from 'highlight.js/lib/languages/yaml'
import markdown from 'highlight.js/lib/languages/markdown'
import plaintext from 'highlight.js/lib/languages/plaintext'

hljs.registerLanguage('typescript', typescript)
hljs.registerLanguage('javascript', javascript)
hljs.registerLanguage('json', json)
hljs.registerLanguage('python', python)
hljs.registerLanguage('yaml', yaml)
hljs.registerLanguage('markdown', markdown)
hljs.registerLanguage('plaintext', plaintext)

const BRACKET_SETTINGS = [
  'Documentation', 'Tags', 'Setup', 'Teardown', 'Template', 'Timeout',
  'Arguments', 'Return', 'Variables'
]

hljs.registerLanguage('robotframework', () => ({
  name: 'Robot Framework',
  case_insensitive: false,
  keywords: {
    // Settings 段的保留字。只认英文，中文关键字（登录系统 / 点击菜单）靠正文色。
    keyword: [
      'Library', 'Resource', 'Variables',
      'Suite Setup', 'Suite Teardown', 'Test Setup', 'Test Teardown',
      'Test Template', 'Test Timeout', 'Force Tags', 'Default Tags',
      'Metadata', 'Documentation', 'Tags', 'Setup', 'Teardown',
      'Template', 'Timeout', 'Arguments', 'Return'
    ].join(' '),
    literal: 'True False None'
  },
  contains: [
    // *** Settings *** / *** Test Cases *** —— 整行的段标题
    { className: 'section', begin: /^\*{3}[^*\n]*\*{3}[ \t]*$/ },
    // [Documentation] 这类方括号设置项，只在行首缩进后出现
    {
      className: 'meta',
      begin: new RegExp('^[ \\t]*\\[(?:' + BRACKET_SETTINGS.join('|') + ')\\]')
    },
    // ${var} / @{list} / &{dict} / %{env}
    { className: 'variable', begin: /\$\{[^}\n]*\}|@\{[^}\n]*\}|&\{[^}\n]*\}|%\{[^}\n]*\}/ },
    // 整行注释
    { className: 'comment', begin: /^[ \t]*#.*$/ },
    // 行内注释：RF 里要两个以上空格才起注释，`http://a#b` 这种不会被误伤
    { className: 'comment', begin: /[ \t]{2,}#.*$/ },
    { className: 'string', begin: /"[^"\n]*"|'[^'\n]*'/ },
    // 带单位的超时值（10s / 500ms）上色。
    { className: 'number', begin: /\b\d+(?:\.\d+)?[ \t]*(?:ms|s|sec|second|seconds)\b/ },
    // 独立的纯数字（前后不贴着字母/汉字）也上色：Sleep 5 里的 5 一眼能认出来，
    // 而「编号1488」这种贴着汉字的不会被误染。
    { className: 'number', begin: /(?<![\w\u4e00-\u9fff])\d+(?:\.\d+)?(?![\w\u4e00-\u9fff])/ }
  ]
}))

/** 高亮一段源码。language 由后端按后缀给出，认不出来就按纯文本。 */
export function highlightCode(content, language) {
  const name = hljs.getLanguage(language) ? language : 'plaintext'
  try {
    return hljs.highlight(content, { language: name, ignoreIllegals: true }).value
  } catch (error) {
    // 高亮失败不该让整块代码消失，退回转义后的纯文本
    return escapeHtml(content)
  }
}

/* RunDebug 的调试栏是逐行渲染的，这里按行给高亮结果。
   Robot Framework 的行首第一个单元格是关键字调用/定义名（Sleep / Click Element /
   中文关键字），highlight.js 的通用规则认不出中文关键字，所以按行单独切出来上色，
   其余部分（变量、注释、字符串、[Tags] 这类设置项）仍交给上面的 hljs 规则。 */
const ROBOT_HEAD = /^([ \t]*)([$@&%]\{[^}\n]*\}[ \t]*=[ \t]{2,})?([^\s#*\[$@&%][^\n]*?)(?=[ \t]{2,}|\t|$)/

function highlightRobotLine(text) {
  const raw = String(text ?? '')
  if (!raw.trim()) return ''
  const head = raw.replace(/^[ \t]+/, '')
  // 注释、段标题、[Tags] 这类整行结构，直接交给 hljs 自己的规则
  if (head.startsWith('#') || head.startsWith('*') || head.startsWith('[')) {
    return highlightCode(raw, 'robotframework')
  }
  const match = ROBOT_HEAD.exec(raw)
  if (!match) return highlightCode(raw, 'robotframework')
  const [, indent, assign, keyword] = match
  const rest = raw.slice(match[0].length)
  return escapeHtml(indent)
    + (assign ? highlightCode(assign, 'robotframework') : '')
    + `<span class="${/[\u3400-\u9fff]/.test(keyword) ? 'hljs-robot-step' : 'hljs-keyword'}">${escapeHtml(keyword)}</span>`
    + highlightCode(rest, 'robotframework')
}

/** 高亮单行代码。非 Robot 语言沿用 highlightCode；Robot 额外给行首关键字上色。 */
export function highlightLine(content, language) {
  const name = hljs.getLanguage(language) ? language : 'plaintext'
  if (name === 'robotframework') return highlightRobotLine(content)
  return highlightCode(content, name)
}
function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

export default hljs
