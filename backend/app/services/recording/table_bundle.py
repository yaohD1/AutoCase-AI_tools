"""表格行断言的辅助库源码（生成到目标项目里，不在这里执行）。

和 FilesLibrary / SliderLibrary 同一个规格：内容写进 `.autocase/libraries/`（RF）
或 `<用例目录>/utils/`（Playwright），由生成端在 Settings / import 里引用。

判定逻辑只有一份（table_probe.MATCH_JS）：平台里「验证当前页面」和生成出去的回放
用的是同一段 JS，不会出现「平台上说成立、跑起来却不成立」。
"""
import json

from app.services.recording.table_probe import MATCH_JS

_TABLE_PY = r'''"""表格行断言：同一行里多列同时成立才算通过。

Robot 里这样用（条件三元组是「表头文字, 录制时的列序号, 期望值」）::

    Assert Table Row    ${操作日志表格行}    [('操作', 0, '导入终端资产'), ('操作结果', 3, '成功')]    scope=any

- 先按表头文字找列，表头里找不到才退回列序号：页面加一列、调一下顺序，
  只要表头没改名就还对得上。
- 期望值里带 * 或 ? 时按通配匹配（``RF4039_REF_*`` 能匹配带时间戳的文件名），
  否则按「包含」匹配。省略号是 CSS 截断，读到的是全文，不影响包含判定。
- 时间列用字典条件（``op='time'``）动态判断，不填录制时的时间戳：
  ``{'header': '操作时间', 'index': 2, 'op': 'time', 'time': {'mode': 'recent', 'format': 'YYYY-MM-DD HH:mm:ss', 'minutes': 1, 'tolerance': 60}}``。
  mode 支持 recent（最近 N 分钟）/ today（今天）/ format（格式正确）。
- ``scope=first`` 只认第一行（日志表里就是最新一条），默认 any 是「任意一行」。
  ``scope=custom`` 配 ``row_range`` 只认指定的几行，例如 ``row_range=2`` 或 ``row_range=2-5``。
- ``timeout`` 大于 0 时每秒重查一次，超时才失败。轮询刷新由调用方用
  ``Wait Until Keyword Succeeds`` 包，不在这里做——刷新是脚本的事。

由 AutoCase 生成。平台重新生成时会覆盖，不要手改。
"""
import ast
import time

from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn
from selenium.common.exceptions import StaleElementReferenceException

MATCH_JS = r"""
__MATCH_JS__
"""

# Selenium 的 execute_script 把脚本文本当**函数体**执行：直接传箭头函数只会求值、
# 不会调用，返回值永远是 None（不是报错，最容易漏）。所以这里包成「调用 + return」。
_MATCH_CALL = 'return (' + MATCH_JS + ')(arguments[0]);'


class TableLibrary(object):
    """同一行里多列同时成立。"""

    ROBOT_LIBRARY_SCOPE = 'GLOBAL'

    def __init__(self):
        self._selenium = None

    @property
    def selenium(self):
        # 不在 __init__ 里取：Robot 加载库的顺序不保证 SeleniumLibrary 已经建好。
        if self._selenium is None:
            self._selenium = BuiltIn().get_library_instance('SeleniumLibrary')
        return self._selenium

    def click_until_visible(self, trigger, expect, timeout='2s', rounds=2,
                            trigger_timeout='5s'):
        """点一下 trigger，直到 expect 真的出现；出现就停，不再多点。

        为什么需要它：Selenium 的 Click Element 没有 Playwright 的 actionability——
        Playwright 会等元素连续两帧不动、确认可交互才点，Selenium 找到就点。表格刚
        查询完/切完页签的那一帧，DOM 里已经有这行和图标，但事件还没挂上，点一下会
        丢掉，页面看起来毫无反应，后面只能等到超时。

        实测（同一份脚本、同一个元素）：回放走 Playwright 通过，生成的 Selenium
        脚本在第 23 步报「删除」找不到；失败截图里下拉菜单根本没展开，而单独再点
        一次 0.01 秒菜单就出来了。所以这里补一层“点完确认结果”，没出现就再点。

        两条失败路径分开处理：

        - 点成功、但菜单没出来（事件还没挂上）：再点一次。
        - 点的时候元素已被换掉（表格重绘）：抛 StaleElementReferenceException。W3C 的
          点击是原子的，元素不存在时浏览器一步都不执行，所以这一下没点出去，重找再点
          不会变成点两次。它不算「点了没反应」，不消耗 rounds。

        默认只给一次重试（首点 + 1 次），每次最多等 2 秒：正常情况点完 0.01 秒
        就命中，不产生额外耗时。

        两个超时要分开：``trigger_timeout``（默认 5 秒）是等「更多」这类触发器出现，
        查询/切页签之后它经常要两三秒才渲染出来，给 2 秒会等超时再重试，白花时间；
        ``timeout``（默认 2 秒）只等菜单项，菜单是本地展开，2 秒足够。
        触发器等不到就直接报触发器，不再重试——它不存在的话，重试没有意义。

        注意这里必须临时关掉隐式等待：脚本头部一般设了 10 秒，`find_element`
        找不到会先干等满 10 秒才返回，2 秒的轮询完全被它盖掉（实测一次失败
        就吃掉 10.79 秒）。关掉后 timeout 才是真的 timeout，等完再恢复。
        """
        bi = BuiltIn()
        sel = self.selenium
        previous = sel.set_selenium_implicit_wait(0)
        try:
            tries = max(1, int(rounds or 1))
            # 元素被重绘换掉（stale）和「点了没反应」是两件事：前者这一下压根没点出去，
            # 不消耗 rounds，单独给两次机会，且必须有上限，否则页面一直重绘会死循环。
            stale_left = 2
            # 触发器只等一次：查询完表格还在刷的时候它会晚几秒才出来，等到了就直接点；
            # 等不到就是真的没有，重试没有意义（重试是给「点了没反应」用的）。
            # 隐式等待关掉后直接点会在它还没出现时立刻失败，所以这个等待必须留着。
            if not bi.run_keyword_and_return_status(
                    'Wait Until Page Contains Element', trigger, trigger_timeout):
                bi.run_keyword('Wait Until Page Contains Element', trigger, '0.5s')
                return
            while tries > 0:
                # SeleniumLibrary 3.0 的 find_element 没有 required 参数（找不到直接抛），
                # 用 find_elements 取列表：空列表就是「这一瞬没了」，下一轮再等。
                elements = sel.find_elements(trigger)
                if not elements:
                    tries -= 1
                    continue
                element = elements[0]
                try:
                    element.click()
                except StaleElementReferenceException:
                    # 按钮在「找到」和「点」之间被表格重绘换掉了（Element Plus 数据一变
                    # 就会重排、重建行 DOM）。W3C 的点击是原子的：元素不存在时浏览器一步
                    # 都不执行，所以这一次根本没点出去——重找再点不会变成点两次。
                    logger.info('%s 在点击瞬间被重绘换掉（stale），重新定位再点' % trigger)
                    if stale_left > 0:
                        stale_left -= 1
                        continue
                    raise
                if bi.run_keyword_and_return_status(
                        'Wait Until Element Is Visible', expect, timeout):
                    return
                tries -= 1
            # 触发器已经确认存在过，失败只可能是菜单没弹出来：报菜单项。
            bi.run_keyword('Wait Until Element Is Visible', expect, '2s')
        finally:
            sel.set_selenium_implicit_wait(previous)

    def assert_table_row(self, rows, conditions, scope='any', timeout=0, row_range=''):
        """断言表格里有一行同时满足全部列条件。

        scope=custom 时 row_range 写「2」或「2-5」（都是表格里的绝对行号，从 1 数）。
        """
        checks = self._conditions(conditions)
        try:
            limit = max(0.0, float(timeout or 0))
        except (TypeError, ValueError):
            limit = 0.0
        deadline = time.time() + limit
        while True:
            result = self._match(rows, checks, scope, row_range)
            if result.get('ok'):
                at = int(result.get('index') or 0) + 1
                logger.info('表格行断言通过：第 %d 行 %s'
                            % (at, ' / '.join(result.get('row') or [])))
                return result
            if limit > 0 and time.time() < deadline:
                time.sleep(1)
                continue
            raise AssertionError(self._failure(checks, scope, result, row_range))

    def _match(self, rows, checks, scope, row_range=''):
        selector = str(rows or '').strip()
        if selector.lower().startswith('css='):
            selector = selector[4:].strip()
        if selector.lower().startswith('xpath='):
            raise AssertionError(
                '表格行断言的行定位必须用 CSS：%s\n'
                '（XPath 不能交给浏览器的 querySelectorAll。重新拾取这张表即可）' % rows)
        return self.selenium.driver.execute_script(_MATCH_CALL, {
            'rows': selector,
            'headerSelector': '',
            'columns': checks,
            'scope': scope or 'any',
            'scopeRows': str(row_range or '').strip(),
        })

    @staticmethod
    def _conditions(raw):
        data = raw
        if isinstance(raw, str):
            text = raw.strip()
            try:
                data = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                # 兼容手写的 «表头=期望值;表头=期望值» 写法，列序号按 0 兜底。
                data = []
                for part in text.split(';'):
                    part = part.strip()
                    if not part:
                        continue
                    bits = part.split('=')
                    if len(bits) >= 2:
                        data.append((bits[0].strip(), 0, '='.join(bits[1:]).strip()))
        if not isinstance(data, (list, tuple)):
            raise AssertionError('表格行断言的条件格式不对：%r' % (raw,))
        out = []
        for item in data:
            try:
                if isinstance(item, dict):
                    entry = {'header': str(item.get('header') or ''),
                             'index': int(item.get('index') or 0),
                             'value': str(item.get('value') or '')}
                    if item.get('op'):
                        entry['op'] = str(item.get('op'))
                    if isinstance(item.get('time'), dict):
                        entry['time'] = dict(item.get('time'))
                    out.append(entry)
                elif isinstance(item, (list, tuple)) and len(item) >= 3:
                    out.append({'header': str(item[0]), 'index': int(item[1]),
                                'value': str(item[2])})
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    out.append({'header': str(item[0]), 'index': 0, 'value': str(item[1])})
            except (TypeError, ValueError):
                continue
        if not out:
            raise AssertionError('表格行断言没有可用的列条件：%r' % (raw,))
        return out

    @staticmethod
    def _time_text(rule):
        rule = rule or {}
        mode = rule.get('mode') or 'recent'
        fmt = rule.get('format') or 'YYYY-MM-DD HH:mm:ss'
        if mode == 'format':
            text = '符合时间格式 %s' % fmt
        elif mode == 'today':
            text = '是今天（格式 %s）' % fmt
        else:
            try:
                minutes = int(rule.get('minutes') or 1)
            except (TypeError, ValueError):
                minutes = 1
            try:
                tolerance = int(rule.get('tolerance') or 0)
            except (TypeError, ValueError):
                tolerance = 0
            text = '在最近 %d 分钟内（格式 %s，允许误差 %d 秒）' % (minutes, fmt, tolerance)
        tz = rule.get('timezone')
        if tz:
            text += '，时区 %s' % tz
        return text

    @staticmethod
    def _failure(checks, scope, result, row_range=''):
        lines = ['表格里没有同时满足这些条件的行：']
        for item in checks:
            name = item['header'] or ('第 %d 列' % (item['index'] + 1))
            if item.get('op') == 'time':
                lines.append('  · %s %s' % (name, TableLibrary._time_text(item.get('time'))))
            else:
                lines.append('  · %s 包含 %s' % (name, item['value']))
        if scope == 'first':
            span = '第一行'
        elif scope == 'custom':
            span = ('第 %s 行' % str(row_range).replace('-', '~')) if row_range else '自定义行'
        else:
            span = '任意一行'
        lines.append('行范围：%s；找到 %s 行' % (span, result.get('total')))
        near = result.get('nearMiss')
        if isinstance(near, dict):
            lines.append('最接近的第 %s 行「%s」= "%s"：%s' % (
                near.get('at') or '?', near.get('header') or '',
                near.get('value') or '', near.get('reason') or ''))
        headers = [h.strip() for h in (result.get('headers') or []) if h and h.strip()]
        if headers:
            lines.append('表头：%s' % ' / '.join(headers))
        sample = result.get('sample') or []
        if sample:
            lines.append('看到 %d 行：' % len(sample))
            for item in sample:
                if isinstance(item, dict):
                    cells = item.get('cells') or []
                    lines.append('  %s) %s' % (item.get('at') or '?', ' / '.join(cells)))
                else:
                    lines.append('  %s' % ' / '.join(item))
        if not result.get('total'):
            lines.append('提示：一行都没找到，表格行定位可能已经变了，重新拾取这张表')
        return '\n'.join(lines)
'''

_TABLE_TS = r'''/**
 * 表格行断言：同一行里多列同时成立才算通过。
 *
 * 由 AutoCase 生成。平台重新生成时会覆盖，不要手改。
 *
 * 判定口径和平台里的「验证当前页面」完全一致（同一段浏览器侧逻辑）：
 * - 先按表头文字找列，找不到才退回录制时的列序号；
 * - 期望值含 * 或 ? 按通配，否则按「包含」；
 * - 时间列传对象条件（op: 'time'），回放时按当前时间判断（最近 N 分钟 / 今天 / 格式正确），
 *   不依赖录制时的时间戳；
 * - scope 为 first 只认第一行，默认 any 是任意一行；custom 配 rowRange（'2' 或 '2-5'）
 *   只认指定的几行（绝对行号，从 1 数）；
 * - timeout 大于 0 时每秒重查一次。轮询刷新由调用方用 expect.poll 包。
 *
 * 注意：表格在 iframe 里时要把 frame 传进来（page.frame(...)），
 * `page.evaluate` 只跑在主文档上。
 */
import { Frame, Page } from '@playwright/test';

export type RowTimeRule = {
  mode: 'format' | 'today' | 'recent';
  format: string;
  minutes?: number;
  tolerance?: number;
  timezone?: string;
};
export type RowConditionObj = {
  header: string;
  index: number;
  value?: string;
  op?: string;
  time?: RowTimeRule;
};
export type RowCondition = [string, number, string] | RowConditionObj;
export type RowScope = 'any' | 'first' | 'custom';

const MATCH_JS = __MATCH_JS__;

function normalizeCondition(condition: RowCondition) {
  if (Array.isArray(condition)) {
    return { header: condition[0], index: condition[1], value: condition[2] };
  }
  const item = condition as RowConditionObj;
  return {
    header: item.header || '',
    index: Number(item.index) || 0,
    value: item.value || '',
    op: item.op || '',
    time: item.time,
  };
}

function matchArgs(rows: string, conditions: RowCondition[], scope: RowScope, rowRange = '') {
  return {
    rows,
    headerSelector: '',
    columns: conditions.map(normalizeCondition),
    scope,
    scopeRows: rowRange || '',
  };
}

/** 只回答「现在成不成立」。刷新轮询用 expect.poll 包它，避免 assert 版直接抛错。 */
export async function tableRowMatches(
  page: Page | Frame,
  rows: string,
  conditions: RowCondition[],
  scope: RowScope = 'any',
  rowRange = ''
): Promise<boolean> {
  const result = await page.evaluate(MATCH_JS, matchArgs(rows, conditions, scope, rowRange));
  return !!(result && result.ok);
}

export async function assertTableRow(
  page: Page | Frame,
  rows: string,
  conditions: RowCondition[],
  scope: RowScope = 'any',
  timeout = 0,
  rowRange = ''
): Promise<void> {
  const deadline = Date.now() + Math.max(0, timeout) * 1000;
  let last: any = null;
  while (true) {
    last = await page.evaluate(MATCH_JS, matchArgs(rows, conditions, scope, rowRange));
    if (last && last.ok) return;
    if (timeout > 0 && Date.now() < deadline) {
      await page.waitForTimeout(1000);
      continue;
    }
    throw new Error(failureMessage(conditions, scope, last, rowRange));
  }
}

function timeRuleText(rule: RowTimeRule | undefined): string {
  const item = rule || ({} as RowTimeRule);
  const mode = item.mode || 'recent';
  const fmt = item.format || 'YYYY-MM-DD HH:mm:ss';
  let text: string;
  if (mode === 'format') text = `符合时间格式 ${fmt}`;
  else if (mode === 'today') text = `是今天（格式 ${fmt}）`;
  else {
    const minutes = Number(item.minutes) > 0 ? Number(item.minutes) : 1;
    const tolerance = Number.isFinite(Number(item.tolerance)) ? Number(item.tolerance) : 0;
    text = `在最近 ${minutes} 分钟内（格式 ${fmt}，允许误差 ${tolerance} 秒）`;
  }
  if (item.timezone) text += `，时区 ${item.timezone}`;
  return text;
}

function failureMessage(conditions: RowCondition[], scope: string, result: any, rowRange = ''): string {
  const lines = ['表格里没有同时满足这些条件的行：'];
  for (const condition of conditions) {
    if (Array.isArray(condition)) {
      const [header, index, value] = condition;
      lines.push(`  · ${header || `第 ${index + 1} 列`} 包含 ${value}`);
    } else {
      const name = condition.header || `第 ${(Number(condition.index) || 0) + 1} 列`;
      if (condition.op === 'time') lines.push(`  · ${name} ${timeRuleText(condition.time)}`);
      else lines.push(`  · ${name} 包含 ${condition.value || ''}`);
    }
  }
  const span = scope === 'first' ? '第一行'
    : scope === 'custom' ? (rowRange ? `第 ${rowRange.replace('-', '~')} 行` : '自定义行')
      : '任意一行';
  lines.push(`行范围：${span}；找到 ${result?.total ?? 0} 行`);
  const near = result?.nearMiss;
  if (near && typeof near === 'object') {
    lines.push(`最接近的第 ${near.at ?? '?'} 行「${near.header || ''}」= "${near.value || ''}"：${near.reason || ''}`);
  }
  const headers = (result?.headers || []).filter((h: string) => h && h.trim());
  if (headers.length) lines.push(`表头：${headers.join(' / ')}`);
  const sample: any[] = result?.sample || [];
  if (sample.length) {
    lines.push(`看到 ${sample.length} 行：`);
    for (const item of sample) {
      if (item && typeof item === 'object' && !Array.isArray(item)) {
        lines.push(`  ${item.at ?? '?'}) ${(item.cells || []).join(' / ')}`);
      } else {
        lines.push(`  ${(item || []).join(' / ')}`);
      }
    }
  }
  if (!result?.total) lines.push('提示：一行都没找到，表格行定位可能已经变了，重新拾取这张表');
  return lines.join('\n');
}
'''

TABLE_PY = _TABLE_PY.replace('__MATCH_JS__', MATCH_JS)
# TS 里必须写字面量：模板字符串会把 JS 正则里的 \s \\ 当转义处理（\s 直接语法错），
# 用 JSON 转义成普通字符串最稳。
TABLE_TS = _TABLE_TS.replace('__MATCH_JS__', json.dumps(MATCH_JS))
