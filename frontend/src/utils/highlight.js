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
    // 只给带单位的超时值上色（10s / 500ms）。纯数字不染：
    // 用例名里的「编号2930」和参数里的「6」都会被染成一片蓝，反而更乱。
    { className: 'number', begin: /\b\d+(?:\.\d+)?[ \t]*(?:ms|s|sec|second|seconds)\b/ }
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

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

export default hljs
