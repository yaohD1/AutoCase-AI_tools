/**
 * 把 /api/models/test 的返回整理成一条消息。
 *
 * 录制配置面板和设置页的模型列表共用同一套文案：同一个失败在两个地方说出两种
 * 话，排查时会以为是两个问题。服务端返回的文本一律转义后再拼接——错误信息里
 * 常带尖括号和引号，直接塞进 HTML 会被当成标签。
 */

const BOX = 'max-width:430px;line-height:1.55;white-space:normal;word-break:break-word'

function esc(text) {
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function clip(text, limit) {
  const value = String(text == null ? '' : text).trim()
  return value.length > limit ? value.slice(0, limit) + '…' : value
}

function line(text, style) {
  return `<div style="${style}">${esc(text)}</div>`
}

// 副行不写死颜色：ElMessage 在深浅两套主题下背景不同，写死一个灰总有一套
// 看不清。用继承色降透明度，两边都成立。
const MUTED = 'font-size:12px;opacity:.72;margin-top:2px'

/**
 * @returns {{ type: 'success'|'error', html: string, duration: number }}
 */
export function formatModelTest(data) {
  const d = data || {}
  const name = d.model || '该模型'

  if (d.success) {
    const head = `${name} 连通`
    const facts = []
    // 客户端没有服务端 usage 时不要编一个 0 出来。
    if (d.tokens && d.tokens.total != null) {
      const { prompt, completion, total } = d.tokens
      facts.push(prompt != null && completion != null
        ? `${total} tokens（${prompt} 进 / ${completion} 出）`
        : `${total} tokens`)
    }
    if (d.ttft_ms != null) facts.push(`首字 ${d.ttft_ms}ms`)
    facts.push(`总 ${d.total_ms}ms`)

    let html = `<div style="${BOX}">`
    html += `<div style="font-weight:600">${esc(head)}</div>`
    html += line(facts.join(' · '), MUTED)
    if (d.reply) html += line(`回复：${clip(d.reply, 48)}`, MUTED)
    if (d.note) html += line(d.note, MUTED)
    html += '</div>'
    return { type: 'success', html, duration: 6000 }
  }

  // 状态为 0 表示连请求都没发出去（DNS、超时、TLS），此时没有 HTTP 语义可讲。
  const head = d.status
    ? `HTTP ${d.status}${d.code ? ' · ' + d.code : ''}`
    : '请求未完成'
  let html = `<div style="${BOX}">`
  html += `<div style="font-weight:600">${esc(head)}</div>`
  if (d.error) html += line(clip(d.error, 240), MUTED)
  if (d.hint) html += line(d.hint, MUTED)
  if (d.note) html += line(d.note, MUTED)
  html += '</div>'
  return { type: 'error', html, duration: 12000 }
}

/** 提示的公共选项，两处入口保持一致。 */
export function showModelTest(elMessage, data) {
  const { type, html, duration } = formatModelTest(data)
  elMessage({ type, dangerouslyUseHTMLString: true, message: html, duration, showClose: true })
}
