"""调试执行失败后的一次 AI 分析：只回答「这一行为什么挂、怎么改」。

和 `diagnose.py` 的分工：那个是「这次运行哪几条用例挂了」，材料来自 `test_runs`
的结果表；这里是「这一步为什么挂」，材料来自 `debug/state.json`（错误、失败行、
关键字栈、步骤表）、工作区里的脚本原文，以及 Selenium 留下的失败截图。

**这一层同样只读。** 不写脚本、不改定位，但可以「查」：调试浏览器还停在失败现场时，
listener 会把只读的页面查询工具（find_elements / get_candidates / check_locator）接给模型，
让它直接看当前页面的真实元素、现场验证候选定位（见 debug_page_tools.py）。模型据此写出的
定位补丁才有依据；现场已关、工具不可用时只能看截图，看不见 DOM，这时不许编 XPath。
要改就人来改，或者重新录制。

结果落在 `debug/analysis.json`，由 `/debug/<run_id>` 一起带给前端——那个接口
本来就是每秒轮询的，分析进度顺着同一条通道走，不用再开一个轮询。
前置/后置的执行摘要来自 `state.json` 的 `stage_trace`：即使 Robot 判定前置 PASS，
被 `Run Keyword And Ignore Error` 吞掉的子调用失败也会交给模型，避免只靠截图猜。
"""
import json
import logging
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from app.services.recording import debug_context, detect

logger = logging.getLogger(__name__)

# 脚本片段上限：给多了提示词会涨到几万字符，模型反而抓不住重点。
# 出错关键字的正文给到 200 行：之前 120 行截断后，模型看不到关键字的后半段，
# 也看不到文件头部的 Settings 导入（那是单独摘出来给的，见 debug_context.file_facts）。
MAX_CONTEXT_LINES = 60
MAX_KEYWORD_LINES = 200
MAX_STEPS = 14
# 失败前浏览器最近接口请求摘要：最多给 10 条，响应正文最多 300 字。
NETWORK_MAX = 10
NETWORK_BODY_CHARS = 300
# 前置/后置调用摘要进入提示词的上限：保留最近几个阶段、每阶段最多几类失败。
STAGE_TRACE_MAX_BLOCKS = 4
STAGE_TRACE_MAX_ISSUES = 16
STAGE_TRACE_LINE_CHARS = 240
# 前置/后置失败文件的上下文上限：每个文件最多给几段、每段向失败行前后扩多少行。
# 修复前置失败常常要改登录/公共资源文件，而这些文件不在当前出错文件的依赖链上，
# 不给原文模型只能写「建议」，给不了可执行的 patch。
STAGE_FILE_MAX_FILES = 3
STAGE_FILE_MAX_RANGES = 3
STAGE_FILE_RADIUS = 10
# 只给模型失败瞬间那一张截图：图越多输入变量越多，agent 多轮调用时越容易跑偏。
# 一次 20～60 秒（带截图更慢），HTTP 请求扛不住，所以异步 + 轮询。
ASK_TIMEOUT = 180

# 面板按四段显示：报错翻译（一句）、位置（服务端算）、原因（一段）、改法（方向）。
# 长度靠代码裁，不指望模型自觉：实测提示词写「不超过 40 字」，模型仍会给 200 字。
LIMIT_ERROR_MEANING = 120  # 报错翻成人话
LIMIT_CAUSE = 180          # 为什么报这个错：直接给根因，不写流程叙述
LIMIT_EVIDENCE = 3         # 依据最多几条
LIMIT_EVIDENCE_CHAR = 50   # 每条依据多少字
LIMIT_FIXES = 2            # 建议最多几条
LIMIT_LABEL = 30           # 建议标题（一个动作）
LIMIT_ADVICE = 90          # 方向说明 / 改法细节
LIMIT_VERIFY = 60          # 这条改法怎么验证（可选）
LIMIT_COMMAND = 500        # 需要用户手动执行的完整命令（可选）
# 结构化改法（patch）的上限：给模型看的是原文，裁太狠会把有效行截断；
# 但一条改法塞几百行代码说明模型在胡写，宁可直接丢掉 patch 只留建议。
LIMIT_PATCH_CHARS = 2000   # before / after 各自最多多少字符
LIMIT_PATCH_LINES = 20     # before / after 各自最多多少行
LIMIT_PATCH_EDITS = 12     # 一条改法最多几处编辑

# 动作型改法（不只是行替换）：把工作区里已有的库复制进 venv，或在项目自己的 venv 里 pip 安装。
# 两种动作都由 runner 执行并记录结果，必须能校验、能撤销，不能变成任意命令执行。
ACTION_KINDS = ('copy_file', 'install_library')
# 工作区内可被 copy_file/install_library 引用的本地库目录（给模型看，也限制来源）。
LOCAL_LIBRARY_DIRS = ('libs', 'lib', 'vendor', 'deps')
LOCAL_LIBRARY_MAX = 20

# 前置/后置不占步骤号（它们不在用例正文里），失败时 current 是 0。
# 喂给模型的名字要写成人话，别让它拿着「第 0 步」猜。
STAGE_NAME = {
    'suite_setup': '套件前置（Suite Setup）',
    'test_setup': '用例前置（[Setup]）',
    'suite_teardown': '套件后置（Suite Teardown）',
    'test_teardown': '用例后置（[Teardown]）',
}

SYSTEM_PROMPT = (
    '你是自动化测试排障专家。根据一次 Robot Framework + SeleniumLibrary 调试执行的失败现场，\n'
    '按固定顺序回答四件事：这个报错是什么意思、错在哪一行、为什么错、怎么改。\n'
    '\n'
    '材料：框架与环境、用例与文件、失败步骤与耗时、失败关键字链、错误原文、\n'
    '出错行上下文、该关键字的全文、最近几步及其状态、可能的失败瞬间定位探测 probe；\n'
    '最多附一张截图：失败瞬间的页面画面（packet.screenshots 只有这一项，kind=failure）；\n'
    '失败前步骤的画面不提供，别假设自己看过。\n'
    '`probe` 是失败瞬间在当前页面重查原定位的结果：ok / locator / source / count /\n'
    'matches[{visible, enabled, covered, covered_by, text, role, name, tag}] / page{url,title}，\n'
    'ok=false 时看 error。它是页面侧事实（没有 DOM），优先于截图里的猜测。\n'
    '`probe.toasts` 是失败前页面实际弹出过的提示（toast/snackbar）记录，每条含\n'
    'text / time / step_no / keyword / stage：toast 可能几十秒前就消失、截图里看不到，\n'
    '只要 toasts 里有，就是页面确实弹过这条提示。它与截图不一致（截图是干净的）时，\n'
    '业务是否失败以 toasts 为准；若出现明确业务报错（如「网元名称不可重复」），必须\n'
    '原文引用并把根因归到出现它的 step_no/keyword（即使该步状态是 ok）。\n'
    '前置/后置阶段弹出的提示 step_no 为空、stage 非空（如 suite_setup），keyword 是\n'
    '当时执行的关键字：这类提示要用作判断前置为何没成功（例如登录失败提示）的直接依据。\n'
    '`network` 是失败前浏览器最近的接口请求（最多 10 条，XHR/fetch，按时间先后）：每条含\n'
    'method / url（query 里 token/password 等已掩码为 ***）/ status / ms / pending / error /\n'
    'body（截断的响应摘要，可能为空）/ repeat（连续相同轮询请求合并次数）/ time / step_no / keyword / stage。\n'
    'status=0 且 pending=true\n'
    '表示失败时请求还没返回；status=0 且有 error 表示请求失败/超时；4xx/5xx 是接口返回错误；\n'
    'body 可能被截断，不要假设完整内容。用它区分脚本问题和系统/接口问题：接口报错、没返回或\n'
    '返回空数据更像系统、环境或测试数据问题；接口正常返回但页面没变化更像脚本步骤、定位或\n'
    '前端渲染问题；操作后没有任何相关请求可能是点击没生效或点错元素。network 为空或与报错\n'
    '无关时不要强行归因，按其他材料判断。\n'
    '`stage_trace` 是前置/后置的调用摘要：每个块含 stage / name / status / issues；\n'
    'issues 里的 keyword / message / file / line / path / ignored / count 记录了实际失败过的\n'
    '子调用。即使外层 status=PASS，只要 issues 里有 ignored=true 的 FAIL，就说明前置内部\n'
    '有失败被 Run Keyword And Ignore Error 等吞掉了；这不是「前置正常」。\n'
    '`stage_files` 是 stage_trace 里 issue 所在文件的事实与原文片段：每条 {file, imports, settings, \n'
    'variables, defined_keywords, excerpts}；excerpts 带行号并保留原始缩进（包括 `\\` 续行前缀，\n'
    '行号前缀不是原文）；写 patch 的 before 必须与行号后面的原文逐字一致（行尾空白可忽略）。stage_trace 里失败的\n'
    '文件已经包含在 writable_files 里。\n'
    '`keyword_file` 出现时，出错行和关键字全文都来自那个文件（资源文件），不是用例文件。\n'
    '另外还会给：file_imports（出错文件的 Library / Resource / Variables 导入，带行号）、\n'
    'library_imports（这些 Library 在**运行时**能不能加载：每条 {name, line, ok, error}，\n'
    'error 就是 Robot 的真实导入报错，例如 ModuleNotFoundError；缺席表示没探测，不等于可用）、\n'
    'stage_library_imports（stage_files 里各文件导入的 Library 能否加载：每条 {file, name, line, ok, error}，\n'
    'error 是 Robot 的真实导入报错；前置/后置里「关键字找不到」常常是这里 ok=false，而不是没写 Library）、\n'
    'file_settings / file_variables（该文件 Settings 段、Variables 段原文）、\n'
    'defined_keywords（该文件自己定义的关键字名与行号）、\n'
    'keyword_lookup（按报错/出错行里的关键字名在整个工作区检索的结果：每个 term 的\n'
    'found_in_project、defined_as_user_keyword（定义在哪个文件哪一行）、\n'
    'defined_in_libraries（哪个库的 libspec 导出过，探测过会带 import_ok / import_error）、\n'
    'library_unavailable（该库在运行时加载不了，它导出的关键字全都不可用）、\n'
    'used_in（哪些文件调用过）、\n'
    'imported_by_failing_file / library_imported_by_failing_file（出错文件有没有导入它）；\n'
    '没找到精确命中时给 similar_keywords 近似候选）。这些事实来自出错的那份文件\n'
    '（有 keyword_file 就是它，否则是 file），不是猜的。\n'
    '「错在哪一行」由界面直接用材料里的 `keyword_file` / `line` 显示，你不要重复完整路径。\n'
    '`variable_defs` 是出错行里 ${变量} 的定义位置（当前文件 Variables 段 → Resource 链 →\n'
    'Variables 导入的 .py/.yaml）：每条 {name, file, line, text, kind}；变量定义在别的文件时\n'
    '定位的修改要改定义行，不是调用行。\n'
    '`writable_files` 是允许你在 patch.file 里写的文件清单（相对工作区路径），\n'
    'patch.file 必须原样取自这份清单。\n'
    '`workspace_python` 是运行测试的工作区 Python（{path, source, site_packages?}）；`local_libraries` 是工作区\n'
    'libs/ 等目录里已有的本地库文件/包（{path, name, kind}），没有这个字段就是没扫到。\n'
    '\n'
    '读者是写这条用例的测试工程师，界面就在失败现场旁边。多写一个字都是噪音。\n'
    '\n'
    '硬规则：\n'
    '1. 有截图就先看截图。截图只有失败瞬间这一张：画面能看到的（遮住按钮的弹窗/菜单/遮罩、\n'
    '   加载中、空白页、弹窗没关、跳到别的页）以画面为准，别只凭报错猜。画面里没有异常再按报错判断。\n'
    '   步骤状态 ok 只表示关键字没抛异常，不代表业务成功。失败前的画面只能靠 probe.toasts\n'
    '   和步骤表还原：toasts 里若有明确业务报错（红色 toast、弹窗、校验信息等），即使对应步骤\n'
    '   状态是 ok，也要把根因归到那一步的业务失败，并原文引用提示文字（如「网元名称不可重复」）。\n'
    '   若带 probe（失败瞬间重查原定位的结果），元素在不在/命中几个/可见/禁用/被遮挡\n'
    '   以 probe 为准，不要只凭截图判断：count=0 是原定位没匹配到元素；count>1 是定位不唯一；\n'
    '   count=1 时看 matches[0] 的 visible（false=不可见）、covered（true=被遮挡，covered_by 是谁）、\n'
    '   enabled（false=不可用）。只有 probe 缺失或 ok=false 时才退回截图与文字材料推断。\n'
    '2. 全用大白话。不要出现 actionability、隐式等待、DOM 残留、句柄、重渲染这类术语；\n'
    '   非用不可时用一句人话带过（「元素找到了，但当时不能输入」）。\n'
    '3. 不解释框架原理，不列举「可能的原因」，不写「建议进一步排查」。报错原文和代码行\n'
    '   界面上已经显示着，不要整段复述；需要指认时只引用几个词。\n'
    '4. 先看报错类型再下结论，这几类的修法完全不同：\n'
    '   · `... not found`：定位没匹配到（可能匹配错了元素，也可能元素根本不在当前页）。\n'
    '   · `stale element reference`：元素找到过，但用之前被页面换掉了（点了页签、刷新了列表）。\n'
    '   · `element click intercepted`：元素看得见，但点击位置被别的东西盖住（动画、遮罩、菜单）。\n'
    '   · `is not currently interactable` / `not user-editable`：元素在，但当时不能输入。\n'
    '   · `Timeout` / `timed out`：等的东西一直没出现，先查前置条件（上一步没成功、页面没跳转）。\n'
    '   · `ModuleNotFoundError` / `Importing test library ... failed`：是环境缺库，不是脚本逻辑，\n'
    '     也不是定位问题——这个库导出的关键字全部不可用。\n'
    '5. 判断「关键字找不到」必须按这个顺序看，不要跳步：\n'
    '   ① 先看 library_imports：出错文件导入的库里有 ok=false 的（error 多半是\n'
    '      ModuleNotFoundError）→ 就是它。这个库导出的**所有**关键字都不可用，\n'
    '      改法是让运行时能找到库（装进项目 venv、把库放到 venv 能搜到的位置、\n'
    '      或 Library 用绝对路径指过去），修完再跑。此时 libspec 命中只说明文档里写过，\n'
    '      不能当「库里有」的证据，更不要说「版本/路径不一致」。\n'
    '   ② 所有库都 ok=true，才轮到「版本不一致」：libspec 有、也导入了、库也能加载，\n'
    '      但关键字仍报不存在 → 运行时那份库和 libspec 不是同一版本或不是同一份文件。\n'
    '   ③ defined_in_libraries 有但 library_imported_by_failing_file 为 false → 是忘写 Library 导入。\n'
    '   ④ 关键字定义在别的资源文件但当前文件没导入 → 补 Resource 导入。\n'
    '   ⑤ 以上都不是、检索也查不到精确命中 → 才说框架里没有，并优先引用 similar_keywords\n'
    '      里最接近的现成写法。\n'
    '   若关键字是 stage_trace 里的失败（前置/后置被吞掉的），先看 stage_library_imports：\n'
    '   stage 文件里写了 Library 但 ok=false → 就是该库没装/加载失败，不是忘写导入；\n'
    '   keyword_lookup.library_imported_by_failing_file 只针对当前出错文件，不适用于 stage 文件。\n'
    '   不要凭印象断言某个库/关键字「不存在」，以 library_imports、stage_library_imports 和 keyword_lookup 为准；\n'
    '   同一份材料重复分析时结论必须一致，不要换一种猜法。\n'
    '6. 只依据材料。没有页面查询工具（page_tools 缺席）时，不要编造 XPath/CSS；判定为定位失效就写\n'
    '   「重新录制这一步的定位」。有页面查询工具时，按后面的工具规则先查当前页面、验证定位，\n'
    '   再把验证过的定位写进 patch。\n'
    '7. 若失败步骤表现为「页面还停在登录页 / 未跳转 / 菜单不存在 / 前置页面没准备好」，\n'
    '   或截图、probe 与当前步骤不一致，先看 stage_trace 的 suite_setup / test_setup：\n'
    '   issues 里 ignored=true 的 FAIL 不能因为外层 status=PASS 就忽略；它才是前置实际失败的证据。\n'
    '   若 issue 指向缺失关键字、导入错误或断言失败，cause 必须点名该 keyword 和「被忽略/未抛出」，\n'
    '   fixes 优先修它；不要只说「检查登录」。只有 stage_trace 没有相关 issue 时，才按截图/probe 推断。\n'
    '   若 issue 指向的文件在 writable_files 中、stage_files 的 excerpts 足以确定改法（例如去掉包住\n'
    '   失败调用的 Run Keyword And Ignore Error、修改某一行、补上已有依据的导入），必须给出 patch，\n'
    '   不能只写文字建议；材料不足以确定时（例如缺失关键字在项目和 libspec 里都查不到、不知道该\n'
    '   导入哪个库，或 stage_library_imports 显示库 ok=false 且项目里没有该库文件）不要编造 Library\n'
    '   路径或 patch，只给建议；但「去掉吞错的 Run Keyword And Ignore Error」这类确定改法仍应给 patch。\n'
    '8. 只输出 JSON，不要输出 JSON 以外的任何内容。\n'
    '\n'
    '字段（按这个顺序理解，长度是硬上限）：\n'
    '  error_meaning: 第 1 段「报错翻译」。把 error 原文翻成一句人话，不超过 80 字。\n'
    '    要说清「哪个元素/什么操作、在什么条件下、没成功」，不要只写「元素未找到」。\n'
    '  cause: 第 3 段「为什么报这个错」。直接说根因，1~2 句、不超过 100 字。\n'
    '    先点明真正的失败原因（例如「新增网元点了确定但重名，页面提示『网元名称不可重复』，\n'
    '    弹窗没关挡住了左侧菜单」），再补一句证据即可。不要复述步骤流程（「第N步之后…流程进入…」）、\n'
    '    不要描述报错本身、不要列排查过程。材料不足时直接说「从现有材料只能确定到这里」，不要编。\n'
    '    若 network 里有直接相关的接口异常（如 4xx/5xx、请求失败、超时未返回），在 cause 里点明；\n'
    '    接口正常但页面没变化则按脚本/页面方向归因。\n'
    '  fixes: 第 4 段「推荐的改法」。1~2 条，按「最可能先试」排序，每项 {label, advice, command?, verify?, patch?, action?}：\n'
    '    label 是一个动作（不超过 30 字，动词开头，例如「把 ${一级菜单日常运维} 的定义换成新定位」）；\n'
    '    advice 说清改哪个文件、第几行、改成什么、为什么（不超过 90 字）；\n'
    '    command 可选但重要：只要这条改法需要用户手动在终端执行命令（例如缺库要 pip install），必须给出完整、\n'
    '      可直接粘贴运行的命令，并使用 workspace_python.path；不要只写包名或让用户自己拼。\n'
    '      例：& "<workspace_python.path>" -m pip install opencv-python。没有手工命令时整个字段省略；\n'
    '    verify 可选：不超过 60 字，说明这条改法怎么验证（例如「重跑该用例，确认第 6 步点击菜单通过」）；\n'
    '    patch 只在能确定「文件 + 行 + 替换文本」时给出，否则整个字段省略，只给 label/advice：\n'
    '      {file, edits: [{kind, line, end_line?, before?, after, anchor?}]}\n'
    '      · file 必须原样取自 writable_files；一个 patch 只改一个文件，要改多个文件就拆多条 fix；\n'
    '      · 改 stage_trace 里的文件时，file 用 stage_files 里该文件的 file（它已在 writable_files 中），\n'
    '        before 从 excerpts 抄行号后面的原文（不含行号前缀），保留前导缩进和 `\\` 续行前缀；\n'
    '      · kind="replace"：把第 line 行到 end_line 行（end_line 缺省 = line）替换成 after；\n'
    '        before 必填，是这几行的原文（保留缩进、单元格间空格原样），多行用 \\n 连接，\n'
    '        必须和材料里给出的原文逐字一致；after 是替换后的完整行（保留缩进），空串表示删除这几行；\n'
    '      · kind="insert"：在第 line 行之后插入 after（line=0 表示插到文件最前），\n'
    '        anchor 可选，是第 line 行的原文（用来核对行号没漂）；\n'
    '      · edits 按 line 从小到大排列，同一文件的编辑区间不能重叠；\n'
    '      · 定位是 ${变量} 时先看 variable_defs：有定义就改定义行（file/line 取 variable_defs 的），\n'
    '        不要只改调用行；variable_defs 里 kind="python" 的（如 公共数据.py）同样可以改，\n'
    '        写回时 file 用 variable_defs 的 file、before 用该行原文、after 保留缩进与引号风格；\n'
    '      · 没有真实页面依据（没有页面查询工具，或没用工具验证过）时不要编造 XPath/CSS 写进 patch；\n'
    '        材料不足（只能建议重新拾取/重新录制）就不给 patch。\n'
    '    action 是环境/文件动作，和 patch 互斥（同一条 fix 只给其中一个），只在能确定时给出：\n'
    '      · {kind: "copy_file", from: "libs/MyTestLibrary2", to: "venv/Lib/site-packages/MyTestLibrary2"}：\n'
    '        把工作区内已有的库文件/目录复制到工作区内目标位置。from/to 都是工作区相对路径；\n'
    '        from 不能是 venv/.venv，to 必须在工作区内，且两者不能互相包含。\n'
    '        本地库是纯 Python 包/目录（没有 setup.py / wheel）时优先用 copy_file 复制到\n'
    '        workspace_python.site_packages + "/<包名>"（没有 site_packages 字段时才按平台猜，\n'
    '        不确定路径就用 install_library 的 source）。\n'
    '      · {kind: "install_library", name: "包名", version: "可选版本", source: "可选本地路径"}：\n'
    '        用工作区 venv 的 Python 执行 pip install。source 非空时是工作区内的本地目录/wheel\n'
    '        （要求有 setup.py / pyproject.toml / .whl）；否则 name 是合法包名（可带 version）。\n'
    '        只有 local_libraries 里确实有对应库、或能确定包名时才给，不要编造包名/路径。\n'
    '      · 缺库类问题（library_imports / stage_library_imports 有 ok=false，或 keyword_lookup 的\n'
    '        library_unavailable=true）：优先给 action 修环境；同时可以另给一条 patch 去掉吞错的\n'
    '        Run Keyword And Ignore Error，让失败不再被掩盖。无法给 action 时，command 必须给出完整安装命令。\n'
    '        没有确定依据就 patch/action 都不给，只留建议；但只要是用户能手动执行的修法，就尽量把命令写进 command。\n'
    '  category: 定位失效 / 元素状态 / 等待时序 / 环境不可达 / 前置条件缺失 / 断言过期 / 脚本实现错误 / 测试数据问题 / 其它\n'
    '    若 toasts 或失败截图显示业务报错（重名/校验失败等），按性质归到「测试数据问题」或「前置条件缺失」。\n'
    '  verdict: script（要改脚本）/ env（环境或站点）/ data（测试数据）/ unknown\n'
    '  evidence: 最多 3 条、每条不超过 40 字。只写界面上看不到、但材料里能验证的事实\n'
    '    （例如「这一步只花了 518ms，等待没有真正执行」「上一步刚点过保存」）。禁止抄报错原文和代码行。\n'
    '  confidence: high / medium / low\n'
)

# 页面查询工具协议：只在调试现场还活着（listener 停在失败闸门）时追加到 system prompt。
PAGE_TOOL_PROMPT = (
    '\n'
    '【本轮可用：只读页面查询工具（已确认可用）】\n'
    '调试浏览器正停在失败现场，本轮 page_tools = find_elements / get_candidates / check_locator 一定可用。\n'
    '工具只读（不能点击、输入、跳转）。\n'
    '注意：只要失败与元素定位 / 元素状态有关（找不到元素、定位失效、元素不可见、被遮挡、不可点、点了没反应），\n'
    '你的第一条回复必须是工具调用：不能直接给最终结论，不能说「没有页面查询工具」，也不能只建议「重新录制」。\n'
    '典型第一步：{"tool": "find_elements", "args": {"text": "元素上的文字片段", "limit": 12}}\n'
    '调用工具时，回复下面任意一种 JSON：\n'
    '  · {"tool": "find_elements", "args": {"text": "文字片段", "tag": "", "role": "", "interactive_only": true, "limit": 12}}\n'
    '    在当前页面找元素，返回 {ok, total, items:[{ref, tag, text, role, id, class, clickable, visible, covered, covered_by, rect}], page}。\n'
    '  · {"tool": "get_candidates", "args": {"ref": "e1"}}\n'
    '    对 find_elements 返回的某个 ref，按本项目的定位规则生成候选定位，并在当前页面逐条验证；\n'
    '    返回 {ok, ref, element, candidates:[{locator, kind, count, visible_count, unique, covered, volatile, vendor}]}。\n'
    '  · {"tool": "check_locator", "args": {"locator": "xpath=..."}}\n'
    '    在当前页面验证任意一条 SeleniumLibrary 定位（xpath=... 或 css=...），返回 count / visible_count / unique / covered / matches。\n'
    '  · 确定之后：按前面规定的完整字段输出最终分析 JSON（error_meaning / cause / fixes / category / verdict / evidence / confidence），不再调用工具。\n'
    '规则：\n'
    '- 工具结果会以 tool_transcript 追加给你；每次都要结合材料与全部历史继续判断，不要重复同样的调用。\n'
    '- 要给出定位类 patch（改 XPath/CSS/定位变量）之前，必须先用工具确认新定位在当前页面\n'
    '  count=1、visible_count=1、covered 不为 true，并且命中的就是目标元素；没验证过的定位不要写进 patch。\n'
    '- 优先语义稳定的定位（rf_id / rf_xpath / rf_text_leaf / rf_testid / rf_aria / rf_name 等）；\n'
    '  不要用带随机数字的 id 或长 css 结构路径；get_candidates 里 unique=true 且 volatile=false 的优先。\n'
    '- 用工具确认了新定位后，fixes 里要给出 patch：改定位定义行或出错行，before 从材料原文逐字抄，\n'
    '  after 保留原缩进、把旧定位换成验证过的 locator 原文（带 xpath= 前缀）；不要只写「重新录制定位」。\n'
    '- 如果工具查不到目标元素，或页面根本不在预期页面（例如还停在登录页），说明不是改定位能解决的，\n'
    '  按真实原因回答，不要硬造定位；失败明显与页面无关（缺库、前置吞错等）时不必调用工具。\n'
    '- 只要 page_tools 可用且失败与定位 / 元素状态有关，就必须至少调用一次工具；\n'
    '  只有失败明显与页面无关（缺库、前置吞错等）时才可以直接给最终 JSON。\n'
    '- 工具调用和最终答复合计最多 7 次；通常 1~3 次工具调用就够，确认后立刻给出最终 JSON。\n'
    '- 仍然只输出 JSON，不要输出 JSON 以外的文字。\n'
)

# 原生 MCP 工具协议：由 OpenCode 把 MCP schema 直接交给模型，工具调用走 function call，
# 不再让模型输出 {"tool": ...} JSON。只有 TextWorker 的 MCP 已连接时才追加。
NATIVE_PAGE_TOOL_PROMPT = (
    '\n'
    '【本轮可用：只读页面查询工具（原生 function call）】\n'
    '调试浏览器正停在失败现场，系统已经把 find_elements / get_candidates / check_locator 三个只读工具\n'
    '直接挂到本轮对话上（平台可能显示为 autocase-debug-page_find_elements 等完整名称，直接调用即可）。\n'
    '工具只读（不能点击、输入、跳转）。\n'
    '只要失败与元素定位 / 元素状态有关（找不到元素、定位失效、元素不可见、被遮挡、不可点、点了没反应），\n'
    '你必须先直接调用工具查真实页面，不能直接给最终结论，也不能说「没有页面查询工具」。\n'
    '典型第一步：调用 find_elements，text 填元素上的文字片段，limit 用 12。\n'
    '拿到工具返回后再继续判断，通常 1~3 次工具调用就够；每次调用都结合材料和返回结果，不要重复同一个调用。\n'
    '要给出定位类 patch（改 XPath/CSS/定位变量）之前，必须先用工具确认新定位在当前页面\n'
    'count=1、visible_count=1、covered 不为 true，并且命中的就是目标元素；没验证过的定位不要写进 patch。\n'
    '优先语义稳定的定位（rf_id / rf_xpath / rf_text_leaf / rf_testid / rf_aria / rf_name 等）；\n'
    '不要用带随机数字的 id 或长 css 结构路径；get_candidates 里 unique=true 且 volatile=false 的优先。\n'
    '用工具确认了新定位后，fixes 里要给出 patch：改定位定义行或出错行，before 从材料原文逐字抄，\n'
    'after 保留原缩进、把旧定位换成验证过的 locator 原文（带 xpath= 前缀）；不要只写「重新录制定位」。\n'
    '如果工具查不到目标元素，或页面根本不在预期页面（例如还停在登录页），说明不是改定位能解决的，\n'
    '按真实原因回答，不要硬造定位；失败明显与页面无关（缺库、前置吞错等）时不必调用工具。\n'
    '工具调用由平台自动完成并回传结果；最终答复仍然只输出完整分析 JSON\n'
    '（error_meaning / cause / fixes / category / verdict / evidence / confidence），不要输出工具调用 JSON，\n'
    '也不要在最终 JSON 外写解释。工具调用和最终答复合计最多 7 次。\n'
)

# 工具循环预算：7 次模型调用（含最终答复）；总时长兜底，避免卡死在多轮查询上。
# 慢模型（如 gpt-6-luna）一轮就要 2 分钟上下，所以单轮超时比普通分析放宽，截止时间按实际耗时自适应。
TOOL_MAX_CALLS = 7
TOOL_DEADLINE_SECONDS = 240
TOOL_ASK_TIMEOUT = 300
TOOL_PROGRESS = {
    'find_elements': '正在查看当前页面上的元素…',
    'get_candidates': '正在生成并验证候选定位…',
    'check_locator': '正在验证定位是否唯一可用…',
}

# 正在分析的 run_id：同一份现场只让一个线程去问，否则两次分析会把文件写乱。
_ACTIVE = set()
_LOCK = threading.Lock()


class AnalyzeError(Exception):
    """分析跑不起来。消息直接给用户看。"""


# ---------------------------------------------------------------- 对外入口

def start(app, run_id, model=None):
    """起一个后台线程做分析，立刻返回当前快照。"""
    folder = folder_of(run_id)
    state = _read_state(folder)
    if not state:
        raise AnalyzeError('这次调试执行不存在或已被清理')
    if (state.get('status') or '') != 'failed':
        raise AnalyzeError('这一步还没有失败，没有可分析的现场')

    pick = (model or '').strip() or _model(state.get('workspace') or '',
                                          state.get('file') or '')
    # 浏览器/驱动层的环境错误不调模型，没有可用模型也能给结论。
    from app.services.recording import chromedriver
    env_short = chromedriver.is_driver_error(state.get('error') or '')
    if not pick and not env_short:
        raise AnalyzeError('没有可用的模型，先到「设置 → 模型服务」里选一个')
    if env_short and not pick:
        pick = ''

    with _LOCK:
        if run_id in _ACTIVE:
            # 已经在分析了：不重复起线程，把现状给前端，让它继续轮询。
            return snapshot(run_id)
        _ACTIVE.add(run_id)

    data = {
        'status': 'running',
        'model': pick,
        'started_at': _now(),
        'finished_at': None,
        'elapsed': 0,
        'error': None,
        'progress': '',
        'category': '',
        'verdict': 'unknown',
        'confidence': '',
        'error_meaning': '',
        'cause': '',
        'evidence': [],
        'fixes': [],
        'tag': '',
        'tag_kind': '',
        'probe': _probe_summary(_read_probe(folder)),
        # frame 可能是 null：顶层步骤本身就是库关键字（Run Keyword If ... Fail、
        # Should Be Equal 这类断言）时 listener 给不出 frame，不能直接 .get。
        'line': (state.get('frame') or {}).get('lineno'),
        # 第 2 段「错在哪一行」不交给模型：文件、行号、那行代码都是确定信息，
        # 让模型复述一遍只会多一个出错的机会。
        'location': _location(state),
    }
    _write(folder, data)

    thread = threading.Thread(target=_work, args=(app, run_id, pick),
                              daemon=True, name='autocase-debug-analyze')
    thread.start()
    return snapshot(run_id)


def snapshot(run_id):
    """读分析结果。没分析过时返回 None，前端据此决定要不要显示面板。"""
    data = _read(folder_of(run_id) / 'analysis.json')
    return data or None


def folder_of(run_id):
    """一次调试执行的 debug 目录。和 runner 用同一个根，但不 import 它。"""
    from flask import current_app

    try:
        configured = current_app.config.get('TEST_RUN_FOLDER')
    except RuntimeError:
        configured = None
    root = Path(configured) if configured else (
        Path(__file__).resolve().parents[4] / 'storage' / 'test-runs')
    return Path(root) / run_id / 'debug'


# ---------------------------------------------------------------- 线程主体

def _work(app, run_id, model):
    started = time.monotonic()
    folder = folder_of(run_id)
    failure_shots = _shots(folder)
    try:
        with app.app_context():
            state = _read_state(folder)
            if not state:
                raise AnalyzeError('这次调试执行不存在或已被清理')
            images = _analysis_shots(folder, state)
            shot_paths = [item['path'] for item in images]
            # 先记下截图清单：即使后面模型调用/解析抛异常，异常分支也能展示「本该看哪张」。
            _write(folder, dict(_read(folder / 'analysis.json') or {},
                                shots=_shots_meta(folder, images)))
            # 浏览器/驱动层面的环境失败不交给模型：问一遍只会得到「改脚本」，
            # 这是旧驱动配新 Chrome 的命令被拒，与这一行脚本无关。
            from app.services.recording import chromedriver
            if chromedriver.is_driver_error(state.get('error') or ''):
                item = _env_reply(state.get('error') or '', folder_of(run_id))
                item['location'] = _location(state)
            else:
                packet = _packet(folder, state, images)
                # 调试现场还活着时，把只读页面查询工具接给模型：它可以直接查当前页面、
                # 生成候选定位并现场验证（listener 在失败闸门里处理 ai_query）。
                from app.services.recording import debug_page_tools
                tools = debug_page_tools.PageTools(run_id)
                if tools.available:
                    packet['page_tools'] = list(debug_page_tools.TOOL_NAMES)
                reply, vision = _ask(
                    packet, model, shot_paths, tools=tools,
                    on_progress=lambda text: _progress(folder, text))
                item = _normalize(reply, state.get('error') or '')
                # 执行改法时要按这份清单校验 patch.file：分析时模型只拿到这些文件。
                item['writable_files'] = packet.get('writable_files') or []
                item['location'] = _location(state)
                # 标签和探测摘要都由服务端算好：不交给模型自由发挥，前端也不重算。
                item['tag'], item['tag_kind'] = _tag_of(packet.get('probe'), item.get('category'))
                item['probe'] = _probe_summary(packet.get('probe'))
                item['_vision'] = vision
                calls = tools.trace()
                if calls:
                    item['tool_calls'] = calls
            item['_shots'] = _shots_meta(folder, images)
    except Exception as exc:  # noqa: BLE001 - 线程里的异常必须落盘，否则界面永远转圈
        data = _read(folder / 'analysis.json') or {}
        data.update({'status': 'failed',
                     'progress': '',
                     'error': '分析失败：%s' % str(exc)[:300],
                     'tag': '',
                     'tag_kind': '',
                     'probe': _probe_summary(_read_probe(folder)),
                     'shot': _shot_rel(folder, failure_shots),
                     'shots': _read_shots_meta(folder),
                     'finished_at': _now(),
                     'elapsed': round(time.monotonic() - started, 1)})
        _write(folder, data)
    else:
        data = dict(item)
        data.update({'status': 'done', 'model': model, 'error': None, 'progress': '',
                     # 这次分析到底看没看画面：前端据此标注，避免把「只看文字」
                     # 的结论当成「看过截图」的结论。环境短路不需要模型，也没看图。
                     'shot': _shot_rel(folder, failure_shots),
                     'shots': item.pop('_shots', []),
                     'vision': item.pop('_vision', False),
                     'finished_at': _now(),
                     'elapsed': round(time.monotonic() - started, 1)})
        _write(folder, data)
    finally:
        with _LOCK:
            _ACTIVE.discard(run_id)


def _read_shots_meta(folder):
    """异常分支兜底：读一下 state，尽量把现有截图清单标上；读取失败返回空列表。"""
    try:
        return _shots_meta(folder, _analysis_shots(folder, _read_state(folder)))
    except Exception:  # noqa: BLE001 - 兜底信息，算不出就不给
        return []


def _env_reply(error, folder=None):
    """浏览器/驱动层的失败：不调模型，直接给固定结论。

    这一类（如旧驱动配新 Chrome 时 Maximize Browser Window 报 Runtime.evaluate）
    不是脚本或定位写错了，让模型去改脚本只会越改越乱。
    """
    text = str(error or '')
    if 'Runtime.evaluate' in text or 'JavaScript code failed' in text:
        meaning = 'Chrome 拒绝了驱动发来的这条命令，通常出现在最大化/操作窗口这类步骤上。'
        cause = ('这是浏览器与 chromedriver 版本不匹配引起的环境问题：本机 Chrome 已升级，'
                 '项目里带的驱动主版本落后，收到这条命令就会被 Chrome 拒绝。脚本本身没有写错，'
                 '失败位置也不是定位问题。')
        advice = '下载与本机 Chrome 同版本的驱动（检测面板的「下载匹配驱动」）'
    elif 'only supports Chrome version' in text:
        meaning = 'chromedriver 与当前 Chrome 版本不匹配，浏览器会话起不来。'
        cause = '项目自带驱动的版本只支持旧版 Chrome，本机 Chrome 已升级，两者主版本不一致。'
        advice = '下载与本机 Chrome 同版本的驱动'
    elif 'session not created' in text:
        meaning = '浏览器会话创建失败，驱动与 Chrome 不兼容或驱动启动失败。'
        cause = 'chromedriver 未能拉起 Chrome（常见于版本不匹配、驱动损坏或被占用）。'
        advice = '重新下载匹配版本驱动后重试'
    else:
        meaning = '浏览器或驱动层面出错，不是脚本逻辑问题。'
        cause = '报错来自 Chrome/chromedriver 的环境命令，与脚本写法无关。'
        advice = '检查 Chrome 与 chromedriver 版本并重试'
    return {
        'category': '环境不可达', 'verdict': 'env', 'confidence': 'high',
        'error_meaning': meaning, 'detail': meaning,
        'cause': cause, 'reason': cause,
        'evidence': [], 'fixes': [{'label': '换匹配版本的驱动', 'advice': advice}],
        'tag': '环境不可达', 'tag_kind': 'env',
        'probe': _probe_summary(_read_probe(folder)) if folder else None,
    }


def _progress(folder, text):
    """分析进行中把阶段进度写回 analysis.json（前端每 300ms 轮询同一份文件）。"""
    data = _read(folder / 'analysis.json')
    if not isinstance(data, dict) or data.get('status') != 'running':
        return
    data['progress'] = str(text or '')[:120]
    try:
        _write(folder, data)
    except OSError:
        pass


def _stalled(exc):
    """模型调用超时/断开：上游那条请求可能还挂在 opencode 里。"""
    return '超时或断开' in str(exc)


def _fresh_worker(worker, app_config):
    """重启常驻的 opencode serve，丢掉卡死的上游连接。

    超时后 opencode 不会主动取消上游请求，下一次调用可能排在它后面继续超时；
    重启 serve 能立刻断开它。重启失败就沿用原 worker，不盖住原始错误。
    """
    from app.services.oc_text import TextWorker

    try:
        TextWorker.shutdown()
        return TextWorker.shared(app_config)
    except Exception:  # noqa: BLE001 - 清理失败不该让整次分析报错
        return worker


def _needs_page_lookup(packet):
    """失败像是定位 / 元素状态问题：probe 重查过原定位，或报错本身就是元素类。

    这类失败模型应该先查真实页面再下结论；失败明显与页面无关（缺库、前置吞错）时不催。
    """
    if not isinstance(packet, dict):
        return False
    probe = packet.get('probe')
    if isinstance(probe, dict) and probe.get('ok'):
        return True
    error = str(packet.get('error') or '').lower()
    return any(key in error for key in (
        'not found', 'no such element', 'stale element', 'intercepted',
        'not clickable', 'not visible', 'not interactable', 'element not'))


def _is_vision_error(exc):
    """模型不支持图片输入时的错误；只对这种错误降级成纯文本，别掩盖别的失败。"""
    raw = str(exc or '').lower()
    return ('image input' in raw or '图片输入' in raw or '不支持图像' in raw or
            '没有开启图片' in raw or
            ('image' in raw and ('not support' in raw or '不支持' in raw)))


def _ask(packet, model, images, tools=None, on_progress=None):
    """问模型。返回 (结论, 是否真的把截图发出去了)。

    第二个值必须回传：模型不支持图片时这里会**悄悄**退回纯文本再问一次，
    前端如果不知道，就会把一条只看过文字的结论当成「看过画面的结论」。

    tools 可用时优先走 OpenCode 原生 MCP function call；如果 MCP 没连上、模型没有
    真正调用工具或桥接不可用，则退回原来的自定义 JSON 工具循环（tools 缺席时
    保持一次纯文本调用）。两条路径最终都返回同一个分析 JSON。
    """
    from flask import current_app

    from app.services.oc_text import TextWorker, ToolTransportUnavailable, parse_json

    worker = TextWorker.shared(current_app.config)

    def _run():
        nonlocal worker
        vision = bool(images)
        use_tools = bool(tools is not None and getattr(tools, 'available', False))
        text = json.dumps(packet, ensure_ascii=False)

        if not use_tools:
            try:
                reply = worker.ask(model, SYSTEM_PROMPT, text, images=images or None,
                                   timeout=ASK_TIMEOUT)
            except Exception as exc:
                # 截图只是锦上添花：模型不支持图片时，退回纯文本再问一次，
                # 总比整个分析报错强。
                if not images:
                    raise
                if _stalled(exc):
                    worker = _fresh_worker(worker, current_app.config)
                reply = worker.ask(model, SYSTEM_PROMPT, text, timeout=ASK_TIMEOUT)
                vision = False
            return parse_json(reply), vision

        def _legacy_loop():
            """旧协议：模型输出 {"tool": ...} JSON，由后端执行 PageTools。"""
            nonlocal worker, vision
            from app.services.recording import debug_page_tools

            system = SYSTEM_PROMPT + PAGE_TOOL_PROMPT

            def _call(payload_text, with_images):
                if with_images and images:
                    return worker.ask(model, system, payload_text, images=images,
                                      timeout=TOOL_ASK_TIMEOUT)
                return worker.ask(model, system, payload_text, timeout=TOOL_ASK_TIMEOUT)

            def _call_retry(payload_text, with_images):
                """4router 的推理模型偶尔先推 reasoning-delta、没先发 reasoning-start，
                opencode 会报「reasoning part ... not found」；这种流式毛刺原样重发一次通常就正常了。"""
                try:
                    return _call(payload_text, with_images)
                except Exception as exc:
                    if 'reasoning part' not in str(exc):
                        raise
                    return _call(payload_text, with_images)

            history = []
            deadline = time.monotonic() + TOOL_DEADLINE_SECONDS
            force_final = False
            nudged = False
            for turn in range(TOOL_MAX_CALLS):
                if turn == TOOL_MAX_CALLS - 1 or time.monotonic() > deadline:
                    force_final = True
                payload = dict(packet)
                if history:
                    payload['tool_transcript'] = history
                if force_final:
                    payload['tool_budget'] = '页面查询机会已用完：不要再调用工具，请直接输出最终分析 JSON。'
                elif turn == 0 and not nudged and _needs_page_lookup(packet):
                    payload['tool_required'] = ('本轮 page_tools 可用：失败与元素定位 / 元素状态有关，'
                                                '必须先调用只读页面查询工具（只输出 {"tool": ...} 的 JSON），'
                                                '不能直接输出最终分析。')
                payload_text = json.dumps(payload, ensure_ascii=False)

                turn_started = time.monotonic()
                if vision and images:
                    try:
                        raw = _call_retry(payload_text, True)
                    except Exception as exc:
                        # 只有第一轮（还没有工具历史）才把「不收图」当成模型能力问题降级；
                        # 后续轮次出错直接抛出，不能把已经看过图的结论标成没看图。
                        if history:
                            raise
                        if _stalled(exc):
                            # 带图这一轮超时了：重启 serve 丢掉挂死的上游请求，再退回纯文本，
                            # 并重新计时，别让一次超时把后面的工具查询预算全吃掉。
                            worker = _fresh_worker(worker, current_app.config)
                            deadline = time.monotonic() + TOOL_DEADLINE_SECONDS
                        vision = False
                        raw = _call_retry(payload_text, False)
                else:
                    raw = _call_retry(payload_text, False)

                # 慢模型一轮可能要一两分钟：按这一轮实际耗时把截止时间往后推，
                # 别让一次慢回复就把后面的工具查询预算吃光（快模型下仍是 TOOL_DEADLINE_SECONDS 兜底）。
                spent = time.monotonic() - turn_started
                deadline = max(deadline, time.monotonic() + min(spent, TOOL_ASK_TIMEOUT) * 2)

                try:
                    parsed = parse_json(raw)
                except Exception as exc:  # noqa: BLE001
                    if not history:
                        raise
                    history.append({'role': 'assistant', 'content': raw[:4000]})
                    history.append({'role': 'user', 'content':
                                    '上一条不是有效 JSON（%s）。请只输出一个 JSON 对象：调用工具，或给出最终分析。'
                                    % str(exc)[:120]})
                    continue

                if not isinstance(parsed, dict):
                    if not history:
                        return parsed, vision
                    history.append({'role': 'assistant', 'content': raw[:4000]})
                    history.append({'role': 'user', 'content': '请输出一个 JSON 对象：调用工具，或给出最终分析。'})
                    continue

                name = str(parsed.get('tool') or '').strip()
                looks_like_tool = bool(name) and 'fixes' not in parsed and 'error_meaning' not in parsed
                if looks_like_tool:
                    if force_final:
                        raise AnalyzeError('AI 在页面查询机会用完后仍未给出最终结论')
                    args = parsed.get('args') if isinstance(parsed.get('args'), dict) else {}
                    if name in debug_page_tools.TOOL_NAMES:
                        if on_progress:
                            on_progress(TOOL_PROGRESS.get(name, '正在查询当前页面…'))
                        try:
                            result = tools.run(name, args)
                        except Exception as exc:  # noqa: BLE001 - 工具失败交给模型，不能打断分析
                            result = {'ok': False, 'error': '工具执行失败：%s' % str(exc)[:160]}
                        if on_progress:
                            on_progress('已拿到页面查询结果，模型正在继续分析…')
                    else:
                        result = {'ok': False, 'error': '未知工具：%s（可用：%s）'
                                  % (name, '、'.join(debug_page_tools.TOOL_NAMES))}
                    history.append({'role': 'assistant', 'content': raw[:4000]})
                    history.append({'role': 'user', 'content': {'tool_result': result}})
                    continue
                # 模型没查页面就想直接下结论：本轮工具明明可用、失败又和定位有关，催它先查一次（只催一次）。
                if not nudged and turn == 0 and not force_final and _needs_page_lookup(packet):
                    nudged = True
                    history.append({'role': 'assistant', 'content': raw[:4000]})
                    history.append({'role': 'user', 'content': {
                        'hint': '你还没有调用过页面查询工具。本轮 page_tools 可用，请先调用工具查真实页面：'
                                '只输出 {"tool": "find_elements", "args": {"text": "<元素上的文字片段>"}} 这样的 JSON，'
                                '拿到 tool_result 后再给最终分析。'}})
                    continue
                return parsed, vision
            raise AnalyzeError('AI 多次查询页面后仍未给出最终结论')

        def _native_mcp():
            """原生 function call：OpenCode 在一次请求里完成工具循环。"""
            nonlocal worker, vision
            from app.services import debug_mcp_bridge

            system = SYSTEM_PROMPT + NATIVE_PAGE_TOOL_PROMPT
            payload = dict(packet)
            if _needs_page_lookup(packet):
                payload['tool_required'] = (
                    '本轮页面查询工具已通过原生 function call 提供：失败与元素定位 / 元素状态有关，'
                    '必须先直接调用 find_elements / get_candidates / check_locator 查真实页面，'
                    '不能直接输出最终分析。')
            payload_text = json.dumps(payload, ensure_ascii=False)

            def _progress(name, phase):
                if not on_progress:
                    return
                if phase == 'completed':
                    on_progress('已拿到页面查询结果，模型正在继续分析…')
                else:
                    on_progress(TOOL_PROGRESS.get(name, '正在查询当前页面…'))

            def _call(with_images):
                import uuid
                context = {
                    'session_id': uuid.uuid4().hex,
                    'run_id': getattr(tools, 'run_id', '') or '',
                    'debug_dir': str(getattr(tools, 'debug_dir', '') or ''),
                    'ttl': TOOL_ASK_TIMEOUT + 120,
                }
                return worker.ask_with_tools(
                    model, system, payload_text,
                    tool_ids=debug_mcp_bridge.TOOL_IDS,
                    context=context,
                    images=images if with_images and images else None,
                    timeout=TOOL_ASK_TIMEOUT,
                    on_tool_progress=_progress,
                )

            def _call_retry(with_images):
                try:
                    return _call(with_images)
                except Exception as exc:
                    if 'reasoning part' not in str(exc):
                        raise
                    return _call(with_images)

            try:
                try:
                    raw, trace = _call_retry(bool(images))
                except ToolTransportUnavailable:
                    return None
                except Exception as exc:
                    if not images or not (_is_vision_error(exc) or _stalled(exc)):
                        raise
                    if _stalled(exc):
                        # 带图请求超时和纯文本一样，先重启 serve 丢掉挂死的连接，
                        # 再退回纯文本，避免一次慢图请求卡死整次分析。
                        worker = _fresh_worker(worker, current_app.config)
                    vision = False
                    raw, trace = _call_retry(False)
            except ToolTransportUnavailable:
                return None

            record = getattr(tools, 'record_native_trace', None)
            if callable(record):
                record(trace)
            # 定位类失败模型却没调用任何工具：退回旧协议，由旧循环再催一次。
            if not trace and _needs_page_lookup(packet):
                return None
            return parse_json(raw), vision

        native_ready = bool(getattr(tools, 'mcp_enabled', False))
        if native_ready:
            check = getattr(worker, 'debug_mcp_ready', None)
            try:
                native_ready = bool(check()) if callable(check) else False
            except Exception:  # noqa: BLE001 - 探测失败就走旧协议
                native_ready = False
        if native_ready:
            result = _native_mcp()
            if result is not None:
                return result
        return _legacy_loop()

    try:
        return _run()
    except Exception as exc:
        # 超时/断开时 opencode 里的上游请求还挂着：不重启 serve，下一次分析会排在
        # 它后面接着超时。分析失败也要把现场清干净，别把卡死的连接留给下一次。
        if _stalled(exc):
            _fresh_worker(worker, current_app.config)
        raise


# ---------------------------------------------------------------- 现场

def _packet_stage_trace(state, workspace):
    """把 listener 记录的前置/后置摘要压成适合提示词的大小。

    重点是保留被 ``Run Keyword And Ignore Error`` 吞掉的 FAIL：外层 status 可以是 PASS，
    但 issue 仍带着原始错误、调用链和重复次数，模型才能区分「前置没执行」与「前置内部失败」。
    """
    raw = state.get('stage_trace')
    if not isinstance(raw, list) or not raw:
        return []
    out = []
    source_cache = {}
    for block in raw[-STAGE_TRACE_MAX_BLOCKS:]:
        if not isinstance(block, dict):
            continue
        issues = []
        raw_issues = block.get('issues')
        if not isinstance(raw_issues, list):
            raw_issues = []
        for raw_issue in raw_issues[:STAGE_TRACE_MAX_ISSUES]:
            if not isinstance(raw_issue, dict):
                continue
            file = str(raw_issue.get('file') or '').replace('\\', '/').strip()
            line = _int(raw_issue.get('line')) or None
            raw_path = raw_issue.get('path')
            if not isinstance(raw_path, list):
                raw_path = []
            path = [str(item)[:120] for item in raw_path[-12:] if str(item).strip()]
            issue = {
                'keyword': str(raw_issue.get('keyword') or '').strip()[:160],
                'status': str(raw_issue.get('status') or 'FAIL').upper(),
                'message': str(raw_issue.get('message') or '').strip()[:300],
                'file': file,
                'line': line,
                'path': path,
                'ignored': bool(raw_issue.get('ignored')),
                'count': max(1, _int(raw_issue.get('count')) or 1),
            }
            if workspace and file and line:
                if file not in source_cache:
                    source_cache[file] = _read_script(workspace, file).splitlines()
                rows = source_cache[file]
                if 0 < line <= len(rows):
                    issue['line_text'] = rows[line - 1].strip()[:STAGE_TRACE_LINE_CHARS]
            issues.append(issue)
        out.append({
            'stage': str(block.get('stage') or '').strip(),
            'name': str(block.get('name') or '').strip()[:160],
            'status': str(block.get('status') or '').upper(),
            'ms': _int(block.get('ms')) if block.get('ms') is not None else None,
            'issues': issues,
        })
    return out


def _stage_ranges(lines, marks):
    """把 stage issue 的行号扩成带上下文的区间；相邻/重叠的合并，最多留几段。"""
    total = len(lines)
    ranges = []
    for line in sorted({_int(item) for item in marks if _int(item) > 0}):
        start = max(1, line - STAGE_FILE_RADIUS)
        end = min(total, line + STAGE_FILE_RADIUS)
        if ranges and start <= ranges[-1][1] + 1:
            prev = ranges[-1]
            ranges[-1] = (prev[0], max(prev[1], end), prev[2] + [line])
        else:
            ranges.append((start, end, [line]))
    return ranges[:STAGE_FILE_MAX_RANGES]


def _packet_stage_files(stage_trace, workspace):
    """stage_trace 涉及文件的原文与事实，让模型能对前置/后置失败给出可执行 patch。

    之前只给 stage_trace 的 file/line 和 strip 过的单行，文件本身又不在 writable_files
    里：模型即使定位到登录资源里的 Match Gaps，也只能写文字建议，前端自然没有「执行修改」
    按钮。这里把失败行附近保留原始缩进的片段、Settings 段和已定义关键字一起给它。
    """
    if not workspace or not stage_trace:
        return []
    root = Path(workspace).resolve()
    wanted = {}
    order = []
    for block in stage_trace or []:
        for issue in block.get('issues') or []:
            file = str(issue.get('file') or '').replace('\\', '/').strip()
            if not file:
                continue
            if file not in wanted:
                wanted[file] = []
                order.append(file)
            line = _int(issue.get('line'))
            if line > 0 and line not in wanted[file]:
                wanted[file].append(line)
    out = []
    for file in order:
        if len(out) >= STAGE_FILE_MAX_FILES:
            break
        try:
            path = (root / file).resolve()
            if path == root or root not in path.parents or not path.is_file():
                continue
        except OSError:
            continue
        lines = _read_script(workspace, file).splitlines()
        if not lines:
            continue
        facts = debug_context.file_facts(lines)
        item = {'file': file}
        for key in ('imports', 'settings', 'variables', 'defined_keywords'):
            if facts.get(key):
                item[key] = facts[key]
        excerpts = []
        for start, end, marks in _stage_ranges(lines, wanted.get(file) or []):
            text = _excerpt(lines, start, end, marks[0] if len(marks) == 1 else 0)
            if text:
                excerpts.append(text)
        if excerpts:
            item['excerpts'] = excerpts
        out.append(item)
    return out


def _stage_lookup_terms(stage_trace, limit=1):
    """从 stage_trace 里挑最该检索的关键字：优先报错原文点名的缺失关键字。"""
    missing = []
    others = []
    for block in stage_trace or []:
        for issue in block.get('issues') or []:
            if str(issue.get('status') or '').upper() != 'FAIL':
                continue
            message = str(issue.get('message') or '')
            match = debug_context.NO_KEYWORD_RE.search(message)
            name = str((match.group(1) if match else issue.get('keyword')) or '').strip()
            if not name:
                continue
            bucket = missing if match else others
            if debug_context.norm_kw(name) not in {debug_context.norm_kw(x) for x in bucket}:
                bucket.append(name)
    return (missing + others)[:limit]


def _network_summary(raw):
    """把 probe.json 里的接口请求摘要裁成给模型的紧凑形状（再兜一次上限）。"""
    out = []
    for item in (raw or [])[-NETWORK_MAX:]:
        if not isinstance(item, dict):
            continue
        method = str(item.get('method') or '').upper()[:10]
        url = str(item.get('url') or '')[:200]
        if not method or not url:
            continue
        entry = {'method': method, 'url': url, 'status': _int(item.get('status'))}
        ms = item.get('ms')
        if isinstance(ms, (int, float)) and not isinstance(ms, bool):
            entry['ms'] = int(ms)
        if item.get('pending'):
            entry['pending'] = True
        repeat = item.get('repeat')
        if isinstance(repeat, int) and not isinstance(repeat, bool) and repeat > 1:
            entry['repeat'] = repeat
        if item.get('error'):
            entry['error'] = str(item.get('error'))[:120]
        if item.get('body'):
            entry['body'] = str(item.get('body'))[:NETWORK_BODY_CHARS]
        for key in ('time', 'step_no', 'keyword', 'stage'):
            value = item.get(key)
            if value not in (None, ''):
                entry[key] = value
        out.append(entry)
    return out


def _packet(folder, state, images=None):
    """组装这一行的现场。取不到的材料只是缺席，不阻断。

    images 是 _analysis_shots 的返回：有图时把元数据（不含路径）写进
    packet['screenshots']，模型据此知道这张失败截图对应哪一步。
    """
    frame = state.get('frame') or {}
    error = (state.get('error') or '').strip()
    lineno = _int(frame.get('lineno'))
    file = state.get('file') or ''
    workspace = state.get('workspace') or ''
    # 出错行常常不在用例文件里：人工写的用例，关键字定义在页面对象层的 .resource。
    # 拿用例文件的第 N 行去喂模型，模型看到的是完全无关的一段代码，结论必然是错的。
    frame_file = str(frame.get('file') or '')
    source_file = frame_file if (frame_file and frame_file != file) else file
    source = _read_script(workspace, source_file)
    lines = source.splitlines() if source else []
    facts = debug_context.file_facts(lines) if lines else {}
    # 顶层步骤本身是库关键字（Run Keyword If ... Fail、Should Be Equal 这类断言）时，
    # listener 没有可挂正文的 frame，state.frame 是 null。照 _location 的兜底回到步骤表
    # 里记的那一行，模型才能看到出错的那句断言；只有读的确实是用例文件才这么做，
    # 不能拿用例文件的行号去切资源文件。
    if not lineno and source_file == file:
        step = _step_of(state)
        lineno = _int(step.get('lineno')) if step else 0
    line_text = (lines[lineno - 1].strip()
                 if lines and lineno and 0 < lineno <= len(lines) else '')

    current = state.get('current')
    steps = []
    for item in state.get('steps') or []:
        no = _int(item.get('no'))
        if current and no and no > _int(current):
            continue
        steps.append({'no': no, 'name': item.get('name') or '',
                      'status': item.get('status') or '',
                      'ms': item.get('ms')})
    steps = steps[-MAX_STEPS:]

    # 前置/后置失败时 ``current`` 还是 0（一步都没开始）。照原样填进去，模型会
    # 拿着「第 0 步」去分析一个根本不存在的步骤，所以换成名字说清楚是哪一侧。
    stage = state.get('stage') or ''
    packet = {
        'framework': 'robot-selenium',
        'env': 'Robot Framework 3.1.2 + SeleniumLibrary 3.0.0 + selenium 3.14；'
               'SeleniumLibrary 没有 actionability 自动等待，隐式等待 10s',
        'case': state.get('test') or '',
        'file': file,
        'failed_step': {'no': None if stage else current,
                        'name': STAGE_NAME.get(stage) or _step_name(steps, current),
                        'ms': _step_ms(steps, current)},
        'failed_at': ' > '.join(str(part) for part in (frame.get('path') or [])
                                if part not in ('Capture Page Screenshot',)),
        'error': error[:1500],
    }
    if source_file and source_file != file:
        # 说清楚「下面这段代码来自哪个文件」：和 file（用例文件）不是一份东西。
        packet['keyword_file'] = source_file

    # 出错文件的整体事实：导入段、变量段、本文件定义了哪些关键字。
    # 之前只给上下文片段，模型会把明明存在的 Library 导入说成「文件开头只有 Variables」。
    if facts.get('imports'):
        packet['file_imports'] = facts['imports']
    if facts.get('settings'):
        packet['file_settings'] = facts['settings']
    if facts.get('variables'):
        packet['file_variables'] = facts['variables']
    if facts.get('defined_keywords'):
        packet['defined_keywords'] = facts['defined_keywords']

    if lines and lineno:
        packet['line'] = {'no': lineno, 'text': line_text}
        packet['context'] = _excerpt(lines, lineno - MAX_CONTEXT_LINES // 2,
                                     lineno + MAX_CONTEXT_LINES // 2, lineno)
        start = _int(frame.get('kw_start'))
        end = _int(frame.get('kw_end'))
        if start and end and end >= start:
            packet['keyword'] = _excerpt(lines, start, end, lineno,
                                         title=frame.get('kw') or '')
    # 前置/后置摘要：除了 stage_trace，还要给失败文件的原文并加入可写清单，
    # 否则模型能定位到前置里的 Match Gaps，也只能给文字建议、出不了「执行修改」按钮。
    stage_trace = _packet_stage_trace(state, workspace)
    stage_files = _packet_stage_files(stage_trace, workspace)
    stage_terms = _stage_lookup_terms(stage_trace)
    if stage_trace:
        packet['stage_trace'] = stage_trace
    if stage_files:
        packet['stage_files'] = stage_files

    # 库到底装没装：把文件里每条 Library 丢给项目自己的 Python 试加载一次。
    # libspec 只是 libdoc 导出的文档，带着它不等于这个环境装了库——上次就是漏了这一步，
    # 模型只能从「libspec 有 + 文件里写了 Library」推成「版本/路径不一致」，而真相是
    # ModuleNotFoundError：库根本没装，它导出的关键字全都不可用。
    libs = []
    if workspace and facts.get('imports'):
        try:
            libs = debug_context.library_imports(workspace, facts.get('imports') or [])
        except Exception:  # noqa: BLE001
            logger.warning('库导入探测失败，分析继续', exc_info=True)
    if libs:
        packet['library_imports'] = libs
    # 前置/后置文件里的 Library 也要探测：前置失败常常是某个库没装（libspec 里有、
    # 文件里也写了 Library，但运行环境加载不了），而它不在当前出错文件的 imports 里。
    stage_libs = []
    for item in stage_files:
        imports = item.get('imports') or []
        if not workspace or not imports:
            continue
        try:
            probed = debug_context.library_imports(workspace, imports)
        except Exception:  # noqa: BLE001
            logger.warning('前置文件的库导入探测失败，分析继续', exc_info=True)
            continue
        for row in probed or []:
            if not isinstance(row, dict):
                continue
            entry = dict(row)
            entry['file'] = item.get('file') or ''
            stage_libs.append(entry)
    if stage_libs:
        packet['stage_library_imports'] = stage_libs
    # 当前出错文件的探测结果放后面，同名库以它为准；stage 独有的库（如缺失的 MyTestLibrary2）仍保留。
    all_libs = list(stage_libs) + list(libs)

    # 关键字的定义/调用检索：出错行和报错里提到的关键字名在整个工作区查一遍。
    # 取不到只是缺一份材料，绝不能因此让整个分析失败。
    terms = debug_context.lookup_terms(error, line_text, extra_terms=stage_terms)
    if workspace and terms:
        try:
            lookup = debug_context.keyword_lookup(
                workspace, source_file, facts.get('imports') or [], terms, lib_status=all_libs)
            if lookup:
                packet['keyword_lookup'] = lookup
        except Exception:  # noqa: BLE001
            logger.warning('关键字检索失败，分析继续', exc_info=True)

    # 出错行里 ${变量} 的定义位置 + 允许 patch.file 写的文件清单。
    # 定位常写成 ${一级菜单日常运维}，定义在别的 resource / .py 里：不给定义行，
    # 模型只能改调用行（改了也没用）。取不到只是缺材料，绝不能让分析失败。
    var_defs = []
    if workspace and line_text:
        try:
            var_defs = debug_context.variable_defs(
                workspace, source_file, facts.get('imports') or [], [line_text])
        except Exception:  # noqa: BLE001
            logger.warning('变量定义查找失败，分析继续', exc_info=True)
    if var_defs:
        packet['variable_defs'] = var_defs
    if workspace:
        try:
            packet['writable_files'] = writable_files(
                workspace, source_file, file, facts.get('imports') or [], var_defs,
                extra_files=[item['file'] for item in stage_files])
        except Exception:  # noqa: BLE001
            logger.warning('可写文件清单生成失败，分析继续', exc_info=True)
        try:
            python, basis = detect.find_python(workspace)
            if python:
                info = {'path': python, 'source': basis}
                site_packages = _site_packages_rel(workspace)
                if site_packages:
                    info['site_packages'] = site_packages
                packet['workspace_python'] = info
        except Exception:  # noqa: BLE001
            logger.warning('工作区 Python 探测失败，分析继续', exc_info=True)
        try:
            local_libs = _local_libraries(workspace)
            if local_libs:
                packet['local_libraries'] = local_libs
        except Exception:  # noqa: BLE001
            logger.warning('本地库扫描失败，分析继续', exc_info=True)
    packet['steps'] = steps
    if not error and 'line' not in packet:
        raise AnalyzeError('这次失败没有留下错误信息，无从分析')
    probe = _read_probe(folder)
    if probe:
        packet['probe'] = probe
    if images:
        packet['screenshots'] = [
            {'order': item['order'], 'kind': item['kind'], 'step_no': item['step_no'],
             'label': item['label'], 'step_name': item['step_name']}
            for item in images
        ]
    toasts = (probe or {}).get('toasts') if isinstance(probe, dict) else None
    if isinstance(toasts, list) and toasts:
        packet['toasts'] = [
            {'text': str(item.get('text') or ''), 'time': str(item.get('time') or ''),
             'step_no': item.get('step_no'), 'keyword': str(item.get('keyword') or ''),
             'stage': str(item.get('stage') or '')}
            for item in toasts if isinstance(item, dict) and item.get('text')
        ]
    network = (probe or {}).get('network') if isinstance(probe, dict) else None
    if isinstance(network, list):
        summary = _network_summary(network)
        if summary:
            packet['network'] = summary
    return packet


def writable_files(workspace, source_file, case_file, imports, var_defs=None, extra_files=None):
    """允许 AI 改法 patch.file 指向的文件清单（相对工作区的规范路径）。

    范围：用例文件 + 出错文件 + Resource 链 + Variables 导入的 .py/.yaml +
    variable_defs 命中的文件 + stage_trace 里前置/后置失败的文件及其依赖链；
    只收工作区内真实存在的文件，去重保序。
    这份清单既给模型看（写进 packet），也落进 analysis.json 供执行时校验。
    """
    if not workspace:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    candidates = []
    for rel in (case_file, source_file):
        if rel:
            candidates.append(rel)
    candidates.extend(debug_context.resource_chain(workspace, source_file, imports))
    candidates.extend(debug_context.variable_files(workspace, source_file, imports))
    # 前置/后置失败的文件常常不在当前出错文件的依赖链上（如 Suite Setup 的登录资源），
    # 但改法就落在那里；连同它自己的 Resource 链和变量文件一起纳入可写范围。
    for rel in extra_files or []:
        text = str(rel or '').replace('\\', '/').strip()
        if (not text or text.startswith('/') or '..' in text.split('/')
                or re.match(r'^[A-Za-z]:', text)):
            continue
        candidates.append(text)
        candidates.extend(debug_context.resource_chain(workspace, text))
        candidates.extend(debug_context.variable_files(workspace, text))
    for item in var_defs or []:
        if isinstance(item, dict) and item.get('file'):
            candidates.append(item['file'])
    out = []
    for rel in candidates:
        text = str(rel or '').replace('\\', '/').strip()
        if not text or text in out:
            continue
        try:
            path = (root / text).resolve()
            if path != root and root not in path.parents:
                continue
            if not path.is_file():
                continue
            if path.suffix.lower() not in ('.robot', '.resource', '.py', '.yaml', '.yml'):
                continue
            out.append(text)
        except OSError:
            continue
    return out


def _site_packages_rel(workspace):
    """工作区 venv 的 site-packages 相对路径（Windows / Linux 布局都认），找不到返回空串。"""
    if not workspace:
        return ''
    root = Path(workspace).resolve()
    for name in ('venv', '.venv'):
        base = root / name
        if not base.is_dir():
            continue
        candidates = [base / 'Lib' / 'site-packages']
        try:
            candidates.extend(sorted(base.glob('lib/python*/site-packages')))
        except OSError:
            pass
        for candidate in candidates:
            if not candidate.is_dir():
                continue
            try:
                return candidate.relative_to(root).as_posix()
            except ValueError:
                continue
    return ''


def _local_libraries(workspace):
    """工作区内可复制的本地库（libs/ 等目录的顶层文件/包），给 AI 的 copy/install 动作提供依据。"""
    if not workspace:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    out = []
    for folder in LOCAL_LIBRARY_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        try:
            items = sorted(base.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            continue
        for item in items:
            if item.name.startswith('.') or item.name == '__pycache__':
                continue
            if item.is_dir():
                try:
                    if not any(item.glob('*.py')):
                        continue
                except OSError:
                    continue
                kind = 'dir'
            elif item.suffix.lower() in ('.py', '.whl'):
                kind = 'file'
            else:
                continue
            out.append({
                'path': '%s/%s' % (folder, item.name),
                'name': item.stem if kind == 'file' else item.name,
                'kind': kind,
            })
            if len(out) >= LOCAL_LIBRARY_MAX:
                return out
    return out


def read_analysis(folder):
    """读 analysis.json（公开入口，给执行/撤销改法的一方用）。"""
    data = _read(Path(folder) / 'analysis.json')
    return data if isinstance(data, dict) else None


def write_analysis(folder, data):
    """原子写回 analysis.json（执行/撤销改法后更新 applied/reverted 状态）。"""
    _write(Path(folder), data)
    return data


def _location(state):
    """第 2 段「错在哪一行」：目录、文件、行号、那一行原文，全部由服务端算好。

    优先用 listener 上报的 frame——它指向真正出错的那一行，常在资源文件里。
    frame 为空（顶层直接调库关键字，或套件前置本身就是库关键字）时退回用例文件的步骤行。
    两者都没有就返回 None，界面显示「行号未定位」，不编一个看起来精确的行号。
    """
    frame = state.get('frame') or {}
    workspace = state.get('workspace') or ''
    case_file = str(state.get('file') or '')
    file = str(frame.get('file') or '')
    line = _int(frame.get('lineno'))
    kw_start = _int(frame.get('kw_start'))
    kw_end = _int(frame.get('kw_end'))

    step = _step_of(state)
    case_line = _int(step.get('lineno')) if step else 0
    if not file:
        file = case_file
        line = case_line
        kw_start = kw_end = 0
    if not file:
        return None

    dir_name, _, name = file.rpartition('/')
    text = ''
    if line:
        rows = _read_script(workspace, file).splitlines()
        if 0 < line <= len(rows):
            text = rows[line - 1].strip()
    return {
        'file': file,
        'dir': dir_name,
        'name': name or file,
        'line': line or None,
        'text': text,
        'keyword': str(frame.get('kw') or ''),
        'kw_start': kw_start or None,
        'kw_end': kw_end or None,
        'in_case': bool(case_file and file == case_file),
        # 出错行在资源文件里时，用例正文里是哪一行在调它——用户改脚本要先找到调用处。
        # 同一个文件时不重复：那一行本身就是调用处。
        'case_file': case_file if case_file and case_file != file else '',
        'case_line': (case_line or None) if case_file and case_file != file else None,
    }


def _step_of(state):
    """当前步骤在 state.steps 里的那一条。前置/后置失败时 current 是 0，返回空。"""
    no = _int(state.get('current'))
    if not no:
        return {}
    for item in state.get('steps') or []:
        if _int(item.get('no')) == no:
            return item
    return {}


def _step_name(steps, no):
    for item in steps:
        if item.get('no') == no:
            return item.get('name') or ''
    return ''


def _step_ms(steps, no):
    for item in steps:
        if item.get('no') == no:
            return item.get('ms')
    return None


def _excerpt(lines, start, end, mark, title=''):
    """带行号的片段。滑出文件范围的部分切掉，不补空行。"""
    start = max(1, start)
    end = min(len(lines), end, start + MAX_KEYWORD_LINES - 1)
    if end < start:
        return ''
    out = []
    for no in range(start, end + 1):
        flag = '>>>' if no == mark else '   '
        out.append('%s %4d  %s' % (flag, no, lines[no - 1]))
    head = '# %s（第 %d~%d 行）\n' % (title, start, end) if title else ''
    return head + '\n'.join(out)


def _read_script(workspace, rel_file):
    """读脚本原文。只允许读工作区内的文件，路径越界直接放弃。"""
    if not workspace or not rel_file:
        return ''
    try:
        root = Path(workspace).resolve()
        path = (root / rel_file).resolve()
        if path != root and root not in path.parents:
            return ''
        if not path.is_file():
            return ''
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def _shots(folder):
    """失败瞬间截图。只带最近一张：多张会把提示词撑爆，也容易看混。

    优先用 listener 自己写的 debug/shots/failure.png（项目把截图目录配到
    ./screenshots/ 时 Selenium 的图不在 rf-0/ 下）；没有再找 rf-0/ 里的
    selenium-screenshot-*.png，最后向工作区 screenshots/ 目录按时间兜底。
    """
    folder = Path(folder)
    own = folder / 'shots' / FAILURE_SHOT_NAME
    if own.is_file():
        return [str(own)]
    shots = list((folder.parent / 'rf-0').glob('selenium-screenshot-*.png'))
    shots = [p for p in shots if _fresh(p, folder)]
    if shots:
        # 按修改时间取最新，不能按文件名：字符串里 `-10.png` 排在 `-9.png` 前面，
        # 多失败几次就会把上一次的画面当成这一次的现场交出去。
        shots.sort(key=lambda path: path.stat().st_mtime)
        return [str(shots[-1])]
    fallback = _workspace_failure_shot(folder)
    return [str(fallback)] if fallback else []


FAILURE_SHOT_NAME = 'failure.png'


def _fresh(path, folder):
    """文件修改时间不早于本次调试开始（state.json 落盘时间附近），避免拿到旧图。"""
    try:
        state = _read_state(folder)
        started = state.get('started_at') or state.get('created_at') or ''
        if started:
            cutoff = datetime.strptime(str(started)[:19], '%Y-%m-%d %H:%M:%S').timestamp() - 5
            return path.stat().st_mtime >= cutoff
    except (OSError, ValueError, TypeError):
        pass
    return True


def _workspace_failure_shot(folder):
    """项目自定义了 screenshot_root_directory=./screenshots/ 时，失败图落在工作区。"""
    folder = Path(folder)
    state = _read_state(folder)
    workspace = state.get('workspace') or ''
    if not workspace:
        return None
    root = Path(workspace)
    candidates = []
    for pattern in ('screenshots/selenium-screenshot-*.png',
                    'rf-0/selenium-screenshot-*.png'):
        try:
            candidates.extend(root.glob(pattern))
        except OSError:
            continue
    candidates = [p for p in candidates if _fresh(p, folder)]
    if not candidates:
        return None
    candidates.sort(key=lambda path: path.stat().st_mtime)
    chosen = candidates[-1]
    try:
        root_res = root.resolve()
        dest_root = folder.parent.resolve()
        if root_res == dest_root or root_res in dest_root.parents:
            return chosen
    except OSError:
        pass
    # 工作区不在运行目录里：复制一份到 debug/shots/failure.png，前端/产物接口才能读。
    target = folder / 'shots' / FAILURE_SHOT_NAME
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(chosen), str(target))
        return target
    except OSError:
        return None


def _shot_rel(folder, images):
    """截图相对运行目录的路径（`rf-0/xxx.png`），前端拼产物地址用。

    相对路径而不是绝对路径：这个值会进 analysis.json 再发给浏览器，
    本机绝对路径没必要外泄，换台机器也还能用。
    """
    if not images:
        return ''
    try:
        return Path(images[-1]).relative_to(folder.parent).as_posix()
    except ValueError:
        return ''


def _analysis_shots(folder, state):
    """给 AI 的截图清单：只带失败瞬间那一张。

    每项 {path(绝对), kind('failure'), step_no, label, step_name}；
    空文件/不存在的跳过。失败前步骤的截图（shots/step-*.png）仍留在磁盘上，
    但不再塞给模型——agent 多轮调用时输入越少、变量越少越稳。
    失败瞬间图沿用 SeleniumLibrary 留下的最近一张 selenium-screenshot-*.png。
    """
    folder = Path(folder)
    out = []
    failure = _shots(folder)
    if failure:
        current = _int(state.get('current'))
        stage = state.get('stage') or ''
        label = '失败瞬间'
        if stage and stage in STAGE_NAME:
            label = '失败瞬间（%s）' % STAGE_NAME[stage]
        try:
            if Path(failure[0]).stat().st_size > 0:
                out.append({
                    'path': failure[0],
                    'kind': 'failure',
                    'step_no': current,
                    'label': label,
                    'step_name': _step_name(state.get('steps') or [], current) if current else '',
                })
        except OSError:
            pass
    for order, item in enumerate(out, 1):
        item['order'] = order
    return out


def _shots_meta(folder, shots):
    """截图清单元数据（不含绝对路径），写进 analysis.json 给前端展示缩略图。"""
    out = []
    for item in shots or []:
        try:
            rel = Path(item['path']).relative_to(Path(folder).parent).as_posix()
        except ValueError:
            rel = ''
        out.append({
            'order': item['order'],
            'path': rel,
            'kind': item['kind'],
            'step_no': item['step_no'],
            'label': item['label'],
            'step_name': item['step_name'],
        })
    return out


# ---------------------------------------------------------------- 失败瞬间探测与诊断标签

def _read_probe(folder):
    """读 listener 在失败瞬间写的 probe.json。没探测过/正在替换时返回 None。"""
    try:
        with open(Path(folder) / 'probe.json', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# 诊断标签固定枚举：由服务端按「探测事实优先，模型分类兜底」确定性映射，
# 不让模型自由措辞。前端按 tag_kind 上色，同一类问题永远同一个标签。
_CATEGORY_TAG = {
    '定位失效': ('定位失效', 'locator'),
    '元素状态': ('元素状态', 'element'),
    '等待时序': ('等待超时', 'timing'),
    '环境不可达': ('环境不可达', 'env'),
    '前置条件缺失': ('前置条件缺失', 'setup'),
    '断言过期': ('断言不符', 'assert'),
    '脚本实现错误': ('脚本实现错误', 'script'),
    '测试数据问题': ('测试数据问题', 'data'),
    '其它': ('其它', 'other'),
}


def _tag_of(probe, category):
    """定诊断标签：(tag, tag_kind)。

    探测事实优先：count 0/1/N 直接定性；count=1 再看不可见/遮挡/不可用。
    探测不可用或元素状态正常时，退回模型 category 的固定映射。
    """
    if isinstance(probe, dict) and probe.get('ok'):
        count = probe.get('count')
        if count == 0:
            return '定位未找到', 'locator'
        if isinstance(count, int) and count > 1:
            return '定位不唯一', 'locator'
        if count == 1:
            match = (probe.get('matches') or [{}])[0]
            if isinstance(match, dict):
                if match.get('visible') is False:
                    return '元素不可见', 'locator'
                if match.get('covered') is True:
                    return '元素被遮挡', 'locator'
                if match.get('enabled') is False:
                    return '元素不可用', 'locator'
    return _CATEGORY_TAG.get((category or '').strip(), ('', ''))


def _probe_summary(probe):
    """放进 analysis.json 的探测摘要（也作为响应给前端）。"""
    if not isinstance(probe, dict):
        return None
    toasts = []
    for item in probe.get('toasts') or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get('text') or '').strip()
        if not text:
            continue
        toasts.append({
            'text': text,
            'time': str(item.get('time') or ''),
            'step_no': item.get('step_no'),
            'keyword': str(item.get('keyword') or ''),
            'stage': str(item.get('stage') or ''),
        })
    return {
        'ok': bool(probe.get('ok')),
        'error': str(probe.get('error') or ''),
        'locator': str(probe.get('locator') or ''),
        'source': str(probe.get('source') or ''),
        'count': probe.get('count'),
        'matches': probe.get('matches') or [],
        'page': probe.get('page') or {},
        'toasts': toasts,
    }


# ---------------------------------------------------------------- 模型

def _model(workspace, rel_file):
    """用「录制时选的那个模型」：生成记录里这条脚本用什么生成的，就沿用哪个。

    录制面板的模型下拉最终就落在这里（`recording_generations.model`）。取不到
    （老脚本、生成记录被清理）再回落到全局默认模型。
    """
    from app.services import models_config

    return _generated_with(workspace, rel_file) or models_config.default_model()


def _generated_with(workspace, rel_file):
    from app.models import db
    from app.models.recording_generation import RecordingGeneration

    if not workspace or not rel_file:
        return ''
    try:
        row = (db.session.query(RecordingGeneration.model)
               .filter(RecordingGeneration.workspace == workspace,
                       RecordingGeneration.target_path == rel_file)
               .order_by(RecordingGeneration.created_at.desc())
               .first())
    except Exception:  # noqa: BLE001 - 查不到就当没有，别因此挡住分析
        db.session.rollback()
        return ''
    return str(row[0] or '').strip() if row else ''


# ---------------------------------------------------------------- 杂项

def _normalize(reply, error=''):
    """和批量诊断共用一套结果形状，但**按面板的字数重新收一遍**。

    提示词里写了字数上限，模型仍然会写成一段话（实测 40 字的要求被写成 200 字），
    所以长度不能只靠提示词，这里再硬裁一次。面板只露三行：报错含义、失败原因、怎么改。

    另外把「界面上已经有的东西」从依据里剔掉：报错原文在横幅里、脚本行在代码区，
    再抄一遍等于让用户读两遍。
    """
    from app.services.recording import diagnose

    # diagnose._normalize 只保留它认识的字段，error_meaning / cause 会被滤掉，
    # 所以新字段要从原始回复里取。
    raw = reply if isinstance(reply, dict) else {}
    item = diagnose._normalize(reply)  # noqa: SLF001 - 同一套 JSON 契约

    # 模型偶尔还按旧提示词返回 detail/reason，兼容一下：新字段缺了就取旧字段。
    item['error_meaning'] = _clip(
        raw.get('error_meaning') or item.get('detail'), LIMIT_ERROR_MEANING)
    item['cause'] = _clip(raw.get('cause') or item.get('reason'), LIMIT_CAUSE)
    # 旧字段也填上：已经落盘的老记录、以及还在读 detail/reason 的旧页面不用改。
    item['detail'] = item['error_meaning']
    item['reason'] = item['cause']
    item['evidence'] = [
        text for text in (_clip(line, LIMIT_EVIDENCE_CHAR)
                          for line in (item.get('evidence') or []))
        if text and not _is_noise(text, error)
    ][:LIMIT_EVIDENCE]

    fixes = []
    for fix in (raw.get('fixes') or [])[:LIMIT_FIXES]:
        if not isinstance(fix, dict):
            continue
        label = _clip(fix.get('label'), LIMIT_LABEL)
        advice = _clip(fix.get('advice') or fix.get('why'), LIMIT_ADVICE)
        if not label and not advice:
            continue
        out = {'label': label, 'advice': advice}
        verify = _clip(fix.get('verify'), LIMIT_VERIFY)
        if verify:
            out['verify'] = verify
        command = _clean_command(fix.get('command'))
        if command:
            out['command'] = command
        # 旧字段（批量诊断那套）：前端折叠区还认，没有就不写，不塞空串。
        for key in ('where', 'before', 'after'):
            value = str(fix.get(key) or '').strip()
            if value:
                out[key] = value[:600]
        patch = _clean_patch(fix.get('patch'))
        if patch:
            out['patch'] = patch
        else:
            action = _clean_action(fix.get('action'))
            if action:
                out['action'] = action
        fixes.append(out)
    item['fixes'] = fixes
    return item


def _clean_command(value):
    """需要用户手动执行的可复制命令：只做清理和长度保护；截断的命令比没有更糟，超限直接丢弃。"""
    if not isinstance(value, str):
        return ''
    text = value.replace('\r\n', '\n').replace('\r', '\n').strip()
    if not text or '\x00' in text or len(text) > LIMIT_COMMAND:
        return ''
    return text


def _clean_rel_path(value):
    """工作区相对路径：统一 `/`，挡绝对路径、盘符、`..`、NUL；空/非法返回空串。"""
    text = str(value or '').strip().replace('\\', '/')
    if not text or text.startswith('/') or '..' in text.split('/') or len(text) > 400:
        return ''
    if re.match(r'^[A-Za-z]:', text) or '\x00' in text:
        return ''
    return text.rstrip('/')


def _clean_action(action):
    """校验动作型改法（copy_file / install_library）；不合法返回 None（fix 退化为纯建议）。"""
    if not isinstance(action, dict):
        return None
    kind = str(action.get('kind') or '').strip().lower()
    if kind == 'copy_file':
        src = _clean_rel_path(action.get('from') or action.get('source'))
        dst = _clean_rel_path(action.get('to') or action.get('target'))
        if not src or not dst or src == dst:
            return None
        if src in ('venv', '.venv') or src.startswith(('venv/', '.venv/')):
            return None
        if dst.startswith(src + '/') or src.startswith(dst + '/'):
            return None
        return {'kind': 'copy_file', 'from': src, 'to': dst}
    if kind == 'install_library':
        source = _clean_rel_path(action.get('source') or action.get('path'))
        name = str(action.get('name') or action.get('package') or '').strip()
        version = str(action.get('version') or '').strip()
        if source:
            return {'kind': 'install_library', 'source': source, 'name': name, 'version': ''}
        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?$', name):
            return None
        if version and not re.match(r'^[A-Za-z0-9][A-Za-z0-9._!+\-]*$', version):
            return None
        return {'kind': 'install_library', 'name': name, 'version': version, 'source': ''}
    return None


def _clean_patch(patch):
    """校验并裁剪模型给的 patch；任何一处不合法就整条丢掉（fix 退化为纯建议）。

    宁可少给一个「执行」按钮，也不能让前端展示一个后端执行不了的补丁。
    edits 允许乱序，这里按行号排好并检查区间不重叠后返回。
    """
    if not isinstance(patch, dict):
        return None
    file = str(patch.get('file') or '').strip().replace('\\', '/')
    if not file or file.startswith('/') or '..' in file.split('/') or len(file) > 400:
        return None
    if re.match(r'^[A-Za-z]:', file) or '\x00' in file:
        return None
    edits = patch.get('edits')
    if not isinstance(edits, list) or not edits:
        return None
    out = []
    for raw in edits[:LIMIT_PATCH_EDITS]:
        if not isinstance(raw, dict):
            return None
        kind = str(raw.get('kind') or 'replace').strip().lower()
        if kind not in ('replace', 'insert'):
            return None
        try:
            line = int(raw.get('line'))
        except (TypeError, ValueError):
            return None
        if kind == 'replace':
            if line < 1:
                return None
            try:
                end_line = int(raw.get('end_line')) if raw.get('end_line') not in (None, '') else line
            except (TypeError, ValueError):
                return None
            if end_line < line or end_line - line + 1 > LIMIT_PATCH_LINES:
                return None
            before = _patch_text(raw.get('before'))
            if before is None:
                return None
            if before.count('\n') + 1 != end_line - line + 1:
                # before 的行数必须和 line..end_line 对得上，否则执行时没法逐行核对。
                return None
            after = _patch_text(raw.get('after'), allow_empty=True)
            if after is None:
                return None
            if before == after:
                continue
            edit = {'kind': 'replace', 'line': line, 'end_line': end_line,
                    'before': before, 'after': after}
        else:
            if line < 0:
                return None
            after = _patch_text(raw.get('after'))
            if after is None or not after.strip():
                return None
            edit = {'kind': 'insert', 'line': line, 'after': after}
            anchor = raw.get('anchor')
            if anchor is not None:
                anchor_text = _patch_text(anchor)
                if anchor_text is None:
                    return None
                if anchor_text:
                    edit['anchor'] = anchor_text
        out.append(edit)
    if not out:
        return None
    out.sort(key=lambda item: (item['line'], 0 if item['kind'] == 'insert' else 1,
                               item.get('end_line') or item['line']))
    if _patch_overlap(out):
        return None
    return {'file': file, 'edits': out}


def _patch_overlap(edits):
    """edits 已按行号排好：replace 区间不得重叠、insert 不得落进 replace 内部、同一行后不得插两次。"""
    for index, prev in enumerate(edits):
        prev_insert = prev['kind'] == 'insert'
        prev_end = prev['line'] if prev_insert else prev['end_line']
        for cur in edits[index + 1:]:
            cur_insert = cur['kind'] == 'insert'
            if prev_insert and cur_insert:
                if cur['line'] == prev['line']:
                    return True
                continue
            if prev_insert:
                if cur['line'] < prev['line'] < cur['end_line']:
                    return True
                continue
            if cur_insert:
                if prev['line'] < cur['line'] < prev['end_line']:
                    return True
                continue
            if cur['line'] < prev_end:
                return True
    return False


def _patch_text(value, allow_empty=False):
    """把 patch 里的一行/多行文本统一成 `\n` 换行；超长超行数返回 None（整条丢弃）。

    before 必须原样保留缩进和单元格间的多个空格，这里只统一换行、去掉末尾空行。
    """
    if value is None:
        return '' if allow_empty else None
    text = str(value).replace('\r\n', '\n').replace('\r', '\n')
    if text.endswith('\n'):
        text = text[:-1]
    if len(text) > LIMIT_PATCH_CHARS or text.count('\n') + 1 > LIMIT_PATCH_LINES:
        return None
    return text


def _clip(text, limit):
    """按字数硬裁，优先在句末断开——半句话比超长更难受。"""
    text = ' '.join(str(text or '').split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for mark in ('。', '；', '！', '？', '，', '；'):
        at = cut.rfind(mark)
        if at >= limit * 0.5:
            return cut[:at + 1]
    # 省一格给省略号：调用方按 limit 卡长度，多一个字就会溢出一行
    return text[:limit - 1].rstrip('，、 ') + '…'


def _is_noise(text, error):
    """这条依据是不是「界面上已经写着的东西」。"""
    text = (text or '').strip()
    if not text:
        return True
    # 报错原文：失败横幅第一行就是它
    if error and (text in error or error in text):
        return True
    if re.search(r'\b\w*(?:Exception|Error)\b', text):
        return True
    # 步骤 JSON、脚本行：代码区和左侧步骤表都有
    if text.startswith('{') or '"no":' in text:
        return True
    if re.match(r'^[-+]?\s*(?:Input Text|Input Password|Click Element|Wait Until|'
                r'Set Selenium|Go To|Sleep|Press Keys|\$\{|#)', text):
        return True
    return False


def _read_state(folder):
    data = _read(folder / 'state.json')
    return data if isinstance(data, dict) else {}


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data


def _write(folder, data):
    """原子写：前端每 300ms 读一次，半截 JSON 会让它拿到一个解析失败的快照。"""
    path = folder / 'analysis.json'
    tmp = path.with_suffix('.tmp')
    folder.mkdir(parents=True, exist_ok=True)
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    import os

    os.replace(str(tmp), str(path))


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _now():
    return datetime.utcnow().isoformat(timespec='seconds')
