<template>
  <div class="list-page ui-buttons run-page">
    <div class="list-head">
      <div class="list-head-main">
        <div class="head-row">
          <button type="button" class="head-back" @click="$router.push('/recording')">
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M13 8H3.5M7 3.5L2.5 8 7 12.5" />
            </svg>
            返回录制
          </button>
          <div class="eyebrow">录制 · 执行测试</div>
        </div>
        <h1 class="list-title">执行测试</h1>
        <!-- 解析中不要写「共 0 条」：那读起来像「这个项目没用例」，其实只是还没算完 -->
        <p v-if="loading && !cases.length" class="list-sub">正在解析用例…</p>
        <p v-else class="list-sub">
          共 <b>{{ cases.length }}</b> 条可执行用例<template v-if="selected.size">，已选 <b>{{ selected.size }}</b> 条</template>；
          <template v-if="framework">按 {{ frameworkLabel }} 在工作区里直接执行，产物存到 AutoCase 自己的目录，不写项目的 test-results。</template>
          <template v-else>先选工作区，再挑用例。</template>
        </p>
      </div>
      <div class="list-head-actions run-head-actions">
        <!-- 环境从标题下方挪到右侧，默认只显示一行摘要；驱动选择、下载和管理收进 popover，
             把纵向空间留给三栏工作区。 -->
        <el-popover
          v-if="workspace && driver && (driver.chrome_version || driver.driver_version)"
          v-model:visible="envOpen"
          trigger="click"
          placement="bottom-end"
          :width="390"
          popper-class="run-env-popover"
        >
          <template #reference>
            <button
              type="button"
              class="run-env-pill"
              :class="{ 'is-warn': !driver.chrome_version || !driverChip.ok }"
              :title="`${shortWorkspace(workspace)} · ${envSummary} · 点击查看驱动与环境`"
            >
              <span class="run-env-pill-k">环境</span>
              <b class="run-env-pill-proj">{{ shortWorkspace(workspace) }}</b>
              <span class="run-env-pill-sep" aria-hidden="true"></span>
              <span class="run-env-pill-dot" aria-hidden="true"></span>
              <span class="run-env-pill-main">{{ envSummary }}</span>
              <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="m3.5 6 4.5 4.5L12.5 6" />
              </svg>
            </button>
          </template>
          <div class="run-env-panel">
            <div class="run-env-panel-head">
              <span>运行环境</span>
              <span class="run-env-panel-note">自动检测</span>
            </div>
            <div class="run-env-panel-proj">
              <span class="run-env-k">项目</span>
              <b :title="workspace">{{ shortWorkspace(workspace) }}</b>
            </div>
            <div class="run-env-panel-status">
              <span :class="['chip', driver.chrome_version ? 'is-ok' : 'is-warn']"
                    :title="driver.chrome_version || '未检测到本机 Chrome'">
                Chrome {{ driver.chrome_version || '未检测到' }}
              </span>
              <span :class="['chip', driverChip.ok ? 'is-ok' : 'is-warn']"
                    :title="driver.reason || driver.driver_path || ''">
                {{ driverChip.text }}
              </span>
            </div>
            <div v-if="cachedDrivers.length" class="run-env-panel-pick">
              <span class="run-env-k">本次驱动</span>
              <el-select
                v-model="driverChoice"
                class="run-env-select"
                size="small"
                placeholder="自动匹配"
                :title="'临时选择本次执行使用的共享缓存驱动，不保存；下次打开仍按自动匹配'"
              >
                <el-option label="自动匹配（推荐）" value="" />
                <el-option
                  v-for="item in cachedDrivers"
                  :key="item.version"
                  :value="item.version"
                  :label="`${item.version}${item.matches_chrome ? ' · 匹配' : ' · 不匹配当前 Chrome'}`"
                />
              </el-select>
            </div>
            <div class="run-env-panel-actions">
              <button v-if="driverNeedsDownload" type="button" class="run-env-act run-env-act--primary"
                      :disabled="driverDownloading"
                      title="下载与本机 Chrome 同版本的 chromedriver 到共享缓存（不改项目 tools/）"
                      @click="downloadDriver">
                {{ driverDownloading ? '下载中…' : '下载匹配驱动' }}
              </button>
              <router-link :to="{ path: '/settings', query: { tab: 'drivers', ...(workspace ? { workspace } : {}) } }" class="run-env-act run-env-link">管理驱动</router-link>
            </div>
          </div>
        </el-popover>
        <el-button :icon="Refresh" :loading="loading" :disabled="!workspace" @click="reload">刷新用例</el-button>
      </div>
    </div>

    <!-- 从「生成脚本」跳过来时的定位条：说明勾了哪个文件，并给一个重扫的出口。
         找不到文件也留在这里说清楚——静默退化会让人以为是自己点错了。 -->
    <div v-if="focus.file" :class="['run-focus', { 'is-missing': !!focus.missing }]">
      <span class="run-focus-tag">来自刚才的生成</span>
      <span class="run-focus-text">
        <template v-if="focus.missing">
          没在用例列表里找到 <b>{{ baseName(focus.missing) }}</b>，可能刚写完还没被解析出来
        </template>
        <template v-else>
          已勾选 <b>{{ baseName(focus.file) }}</b><template v-if="focus.cases"> · {{ focus.cases }} 条用例</template>，确认后点「执行所选用例」
        </template>
      </span>
      <button type="button" class="run-focus-act" :disabled="focus.scanning" @click="rescanFocus">
        {{ focus.scanning ? '正在扫描…' : '重新扫描' }}
      </button>
      <button type="button" class="run-focus-act is-quiet" @click="clearFocus">知道了</button>
    </div>

    <!-- 三栏：目录 / 文件（含用例）/ 报告。
         原来是「目录 + 文件 + 用例」挤在一列，508 条用例时根本找不到文件；
         把目录单独拆一列之后，一列只看一层，勾选状态跨目录保留。 -->
    <div class="run-shell">
      <aside class="run-dirs">
        <div class="run-col-head">
          <span>目录</span>
          <span class="run-col-count">{{ cases.length }}</span>
        </div>
        <div class="run-dirs-body">
          <div v-if="!workspace" class="run-tree-empty">还没有选择工作区，回到自动化工具配置一个。</div>
          <div v-else-if="loading" class="run-tree-empty">正在解析用例…</div>
          <div v-else-if="!cases.length" class="run-tree-empty">{{ note || '这个工作区里没有找到可执行的用例' }}</div>

          <template v-else>
            <button
              type="button"
              :class="['dir-row', 'is-root', { 'is-active': activeFolder === '' && !searching, 'is-dim': searching }]"
              @click="pickFolder('')"
            >
              <span class="dir-name">全部用例</span>
              <!-- 目录级「生成」标：513 条用例里找自己生成的那几份，靠文件和用例行上的
                   小标得一层层展开；在目录这一层先亮一次，缩着的目录也能看见。 -->
              <span v-if="genTotal" class="chip is-warn dir-gen"
                    :title="`含 ${genTotal} 条录制生成的用例`">生成</span>
              <span class="dir-count">{{ cases.length }}</span>
            </button>

            <div
              v-for="row in visibleFolderRows"
              :key="row.path"
              :class="['dir-row', { 'is-active': activeFolder === row.path, 'is-dim': searching }]"
            >
              <button
                v-if="row.hasChildren"
                type="button"
                class="dir-caret"
                :class="{ 'is-open': isDirOpen(row.path) }"
                :title="isDirOpen(row.path) ? '收起子目录' : '展开子目录'"
                @click="toggleDir(row.path)"
              >›</button>
              <span v-else class="dir-caret is-blank"></span>
              <el-checkbox
                size="small"
                :model-value="checkState(row.cases) === 'all'"
                :indeterminate="checkState(row.cases) === 'some'"
                @change="value => toggleMany(row.cases, value)"
              />
              <button
                type="button"
                class="dir-label"
                :style="{ paddingLeft: (row.depth * 9) + 'px' }"
                :title="row.path"
                @click="pickFolder(row.path)"
              >
                <span class="dir-name">{{ row.name }}</span>
                <span v-if="row.gen" class="chip is-warn dir-gen"
                      :title="`含 ${row.gen} 条录制生成的用例`">生成</span>
                <span class="dir-count">{{ row.count }}</span>
              </button>
            </div>

            <div v-if="searching" class="run-tree-tip">搜索时不再按目录过滤，中间列显示全部命中。</div>
          </template>
        </div>
        <button type="button" class="run-hist-entry" @click="historyOpen = true">
          <svg class="run-hist-entry-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M3.5 12a8.5 8.5 0 1 0 2.4-5.9L3 9" />
            <path d="M3 4v5h5M12 7.5V12l3 2" />
          </svg>
          <span class="run-hist-entry-label">运行记录</span>
          <span class="run-hist-entry-count">{{ history.length }}</span>
          <span class="run-hist-entry-hint">{{ historyEntryHint }}</span>
          <span class="run-hist-entry-arrow" aria-hidden="true">›</span>
        </button>
      </aside>

      <aside class="run-files">
        <div class="run-files-head">
          <el-input
            v-model="keyword"
            size="small"
            clearable
            :prefix-icon="Search"
            placeholder="搜索用例或文件"
          />
        </div>
        <div class="run-col-head">
          <span class="run-col-title" :title="scopeLabel">{{ scopeLabel }}</span>
          <!-- 513 条里翻自己生成的那几份，靠目录/文件上的标还得一层层点。
               这个开关直接把范围收到生成用例上；没有生成用例时整颗不出现。 -->
          <button
            v-if="genTotal"
            type="button"
            :class="['gen-only', { 'is-on': onlyGen }]"
            :title="onlyGen ? '恢复显示全部用例' : `只看录制生成的 ${genTotal} 条`"
            @click="onlyGen = !onlyGen"
          >只看生成</button>
          <button
            v-if="fileGroups.length"
            type="button"
            class="list-act"
            @click="toggleScopeAll"
          >{{ scopeAllPicked ? '取消全选' : '全选' }}</button>
        </div>

        <div class="run-files-body">
          <div v-if="!workspace || loading || !cases.length" class="run-tree-empty">　</div>
          <div v-else-if="!fileGroups.length" class="run-tree-empty">
            {{ searching ? `没有匹配「${keyword}」的用例`
              : (onlyGen ? '这个目录下没有录制生成的用例' : '这个目录下没有文件') }}
          </div>

          <div v-for="file in fileGroups" :key="file.path" :class="['file-group', { 'is-focus': isFocused(file.path) }]">
            <div :class="['file-row', { 'is-open': isFileOpen(file), 'is-flat': isFlat(file) }]">
              <el-checkbox
                size="small"
                :model-value="checkState(file.cases) === 'all'"
                :indeterminate="checkState(file.cases) === 'some'"
                @change="value => toggleMany(file.cases, value)"
              />
              <button type="button" class="file-label" :title="fileTip(file)" @click="onFileClick(file)">
                <span v-if="!isFlat(file)" :class="['tree-caret', { 'is-open': isFileOpen(file) }]">›</span>
                <span class="file-text">
                  <span class="file-name">{{ file.name }}</span>
                  <span v-if="flatTitle(file)" class="file-sub">{{ flatTitle(file) }}</span>
                </span>
              </button>
              <!-- 文件级「生成」标：用例行里的那个要展开才看得见，而「哪些是我生成的」
                   恰恰是进来第一眼要找的东西。 -->
              <span v-if="fileHasGenerated(file)" class="chip is-warn file-gen"
                    title="这个文件由录制生成（头部有 @autocase 标记）">生成</span>
              <!-- 用例数和 </> 叠在同一格：左栏只有 256px，再加一个固定宽度的图标
                   会把本来就要截断的文件名再挤掉 26px。hover 时才让位数让出来。 -->
              <span :class="['file-tail', { 'is-on': codeFile && codeFile.path === file.path }]">
                <span class="file-count">{{ file.cases.length }}</span>
                <button
                  type="button"
                  :class="['file-code', { 'is-on': codeFile && codeFile.path === file.path }]"
                  :title="`查看 ${file.name} 的代码`"
                  @click.stop="openCode(file)"
                >&lt;/&gt;</button>
              </span>
            </div>

            <div v-if="isFileOpen(file)" class="case-list">
              <label
                v-for="item in file.cases"
                :key="item.id"
                :class="['case-row', { 'is-picked': selected.has(item.id) }]"
              >
                <el-checkbox
                  size="small"
                  :model-value="selected.has(item.id)"
                  @change="value => toggleOne(item.id, value)"
                />
                <span class="case-main">
                  <span class="case-title">{{ item.title }}</span>
                  <span v-if="caseMeta(item)" class="case-meta">{{ caseMeta(item) }}</span>
                </span>
                <span v-if="item.generated" class="chip is-warn case-gen">生成</span>
              </label>
            </div>
          </div>
        </div>
      </aside>

      <section class="run-report">
        <!-- 页签常驻：没有运行记录时也能从左侧文件行点 </> 看代码，
             所以它不能挂在 v-if="run" 里面。 -->
        <div class="run-bar">
          <div class="run-tabs">
            <button
              v-for="tab in REPORT_TABS"
              :key="tab.value"
              type="button"
              :class="['run-tab', { 'is-on': reportTab === tab.value }]"
              @click="pickTab(tab.value)"
            >{{ tab.label }}</button>
          </div>
          <span class="run-bar-sep" aria-hidden="true"></span>
          <template v-if="run">
            <span class="run-stamp">{{ formatTime(run.started_at) }}</span>
            <span :class="['chip', statusTone(run.status)]">{{ statusLabel(run.status) }}</span>
            <span v-if="run.duration_ms" class="run-cost">{{ seconds(run.duration_ms) }}</span>
            <span v-if="diagSummary" class="run-diag-chip">{{ diagSummary }}</span>
          </template>
          <span class="run-bar-spacer"></span>
          <el-button v-if="run && run.status === 'running'" size="small" @click="stopRun">停止</el-button>
          <el-button
            v-else-if="run"
            size="small"
            :icon="Download"
            :disabled="!run.results?.length"
            @click="exportReport"
          >导出报告</el-button>
        </div>

        <div v-if="!run && reportTab === 'report'" class="run-empty">
          <div class="run-empty-title">还没有选中的运行</div>
          <p>在左下「运行记录」里点一次历史运行，或者勾选用例后点「执行所选用例」。</p>
        </div>

        <template v-else-if="run && reportTab === 'report'">
          <!-- 这份报告是什么版本、什么运行时跑出来的。换台机器复现问题时第一个要看它 -->
          <div v-if="envLine" class="run-env">{{ envLine }}</div>
          <div v-if="run.env?.steps_trimmed" class="run-env-note">
            结果体积超过上限，已省略 {{ run.env.steps_trimmed }} 条通过用例的执行步骤；失败用例的步骤都还在。
          </div>

          <div v-if="run.status === 'running'" class="run-progress">
            <div class="run-progress-text">
              {{ run.progress?.message || '正在执行' }}
              <span v-if="run.progress?.total" class="run-progress-count">
                {{ run.progress.done }} / {{ run.progress.total }}
              </span>
            </div>
            <div class="run-progress-bar"><span :style="{ width: percent + '%' }"></span></div>
          </div>

          <div class="run-metrics">
            <div class="run-metric">
              <span class="run-metric-label">通过</span>
              <span class="run-metric-value is-ok">{{ run.passed }}</span>
            </div>
            <div class="run-metric">
              <span class="run-metric-label">失败</span>
              <span :class="['run-metric-value', { 'is-bad': run.failed }]">{{ run.failed }}</span>
            </div>
            <div class="run-metric">
              <span class="run-metric-label">跳过</span>
              <span class="run-metric-value">{{ run.skipped }}</span>
            </div>
            <!-- 重试后才通过的条数：这一栏比「失败」更能说明用例本身的稳定性 -->
            <div class="run-metric">
              <span class="run-metric-label">不稳定</span>
              <span :class="['run-metric-value', { 'is-warn': run.flaky }]">{{ run.flaky }}</span>
            </div>
            <div class="run-metric">
              <span class="run-metric-label">耗时</span>
              <span class="run-metric-value">{{ run.duration_ms ? seconds(run.duration_ms) : '—' }}</span>
            </div>
          </div>

          <div v-if="run.error" class="run-error">{{ run.error }}</div>
          <div v-if="run.diagnoses?.state === 'failed'" class="run-hint is-warn">
            AI 诊断没跑起来：{{ run.diagnoses.error || '未知原因' }}（不影响这次执行结果）
          </div>

          <!-- 状态、标签、分组方式收在同一行：少两层横条，把纵向空间留给结果 -->
          <div v-if="run.results?.length || availableTags.length" class="run-toolbar">
            <div v-if="run.results?.length" class="run-filters">
              <button
                v-for="tab in statusTabs"
                :key="tab.value"
                type="button"
                :class="['run-filter', { 'is-active': statusFilter === tab.value }]"
                @click="statusFilter = tab.value"
              >{{ tab.label }}<span v-if="tab.count" class="run-filter-count">{{ tab.count }}</span></button>
            </div>
            <div v-if="availableTags.length" class="run-tagbar">
              <span class="run-tagbar-label">标签</span>
              <button
                v-for="tag in availableTags"
                :key="tag"
                type="button"
                :class="['run-tag', { 'is-active': tagFilter.has(tag) }]"
                @click="toggleTag(tag)"
              >{{ tag }}</button>
              <button v-if="tagFilter.size" type="button" class="run-tag is-clear" @click="tagFilter.clear()">清除</button>
            </div>
            <span class="run-toolbar-spacer"></span>
            <button
              v-if="run.results?.length"
              type="button"
              :class="['run-filter', 'run-group-toggle', { 'is-active': groupByFile }]"
              :title="groupByFile ? '当前按文件分组，点一下平铺' : '当前平铺，点一下按文件分组'"
              @click="toggleGroupMode"
            >按文件分组</button>
          </div>

          <div class="run-results">
            <div v-if="!visibleResults.length" class="run-empty-line">
              {{ run.results?.length ? '当前筛选条件下没有用例。' : '这次没有执行到任何用例。' }}
            </div>

            <template v-for="group in groupedResults" :key="group.key">
              <button
                v-if="group.file"
                type="button"
                class="run-group-head"
                :title="group.file"
                @click="toggleGroup(group.key)"
              >
                <span :class="['run-group-caret', { 'is-open': !collapsedGroups.has(group.key) }]">›</span>
                <span class="run-group-name">{{ group.file }}</span>
                <span class="run-group-count">{{ group.items.length }}</span>
                <span v-if="group.failed" class="run-group-bad">{{ group.failed }} 失败</span>
              </button>

              <template v-if="!collapsedGroups.has(group.key)">
                <div
                  v-for="row in group.items"
                  :key="row.id || (row.file + row.title)"
                  :class="['run-case', 'is-' + row.status]"
                >
                  <button type="button" class="run-case-head" @click="toggleCaseCard(row)">
                    <span :class="['run-dot', 'is-' + row.status]"></span>
                    <span class="run-case-title">{{ row.title }}</span>
                    <span v-if="row.retry" class="run-retry">重试 {{ row.retry }}</span>
                    <span
                      v-if="row.steps?.length"
                      class="run-step-count"
                      :title="`共 ${row.steps.length} 步明细`"
                    >{{ stepRootCount(row) }} 步</span>
                    <span class="run-case-cost">{{ row.duration_ms ? seconds(row.duration_ms) : '' }}</span>
                  </button>
                  <div v-if="reportMeta(row)" class="run-case-file">{{ reportMeta(row) }}</div>
                  <div v-if="!isOpen(row) && row.error" class="run-case-preview">{{ firstLine(row.error) }}</div>

                  <div v-if="isOpen(row)" class="run-case-body">
                    <div v-if="row.env_error" class="run-hint is-warn">
                      目标站点不可达，这条失败可能出在环境上，不一定是脚本的问题。
                    </div>
                    <div v-if="row.where" class="run-hint">
                      失败位置 <span class="run-where">{{ row.where }}</span>
                    </div>
                    <pre v-if="row.error" class="run-case-error">{{ errorParts(row.error).main }}</pre>
                    <!-- 后置处理里的连带失败、Playwright 的 Call log：都比主错误长，
                         默认收起来，要查细节再展开。 -->
                    <div
                      v-if="errorParts(row.error).more"
                      :class="['run-err-more', { 'is-open': errorMore.has(caseKey(row)) }]"
                    >
                      <button
                        type="button"
                        class="run-err-more-head"
                        @click="toggleSet(errorMore, caseKey(row))"
                      >
                        <span class="run-err-caret">›</span>
                        {{ errorParts(row.error).label }}（{{ errorLines(row.error) }} 行）
                      </button>
                      <pre v-if="errorMore.has(caseKey(row))" class="run-err-more-body">{{ errorParts(row.error).more }}</pre>
                    </div>
                    <div v-else-if="!row.error && row.steps?.length" class="run-hint">这条用例没报错，下面是它跑过的每一步。</div>
                    <div v-else-if="!row.error" class="run-hint">这条用例没有输出错误信息。</div>

                    <!-- AI 初步诊断：只回答「为什么挂、怎么改」，绝不改脚本。
                         默认只给结论 + 一条改法 + 失败截图，依据和推理收在「展开详情」里——
                         一张卡片铺七八块，三条失败就能把报告冲垮。
                         定位类失败会明确写「需要重录」：实测模型看得见截图上的文字、
                         看不见 DOM，编出来的定位真跑还是失败，给假方案不如不给。 -->
                    <div v-if="row.diag" :class="['run-diag', 'is-' + (row.diag.status || 'done')]">
                      <div class="run-diag-head">
                        <span class="run-diag-badge">AI 诊断</span>
                        <span v-if="row.diag.category" class="run-diag-cat">{{ row.diag.category }}</span>
                        <span class="run-diag-spacer"></span>
                        <button
                          type="button"
                          class="run-diag-again"
                          :disabled="diagBusy || diagRunning"
                          @click="rediagnose(row)"
                        >重新诊断</button>
                      </div>

                      <div class="run-diag-main">
                        <div class="run-diag-main-text">
                          <p class="run-diag-reason">{{ row.diag.reason || 'AI 没有给出结论' }}</p>
                          <div v-if="primaryFix(row)" class="run-diag-fix">
                            <div class="run-diag-fix-head">
                              <span class="run-diag-fix-label">{{ primaryFix(row).label }}</span>
                              <span v-if="primaryFix(row).where" class="run-diag-fix-where">
                                {{ primaryFix(row).where }}
                              </span>
                            </div>
                            <p v-if="primaryFix(row).advice" class="run-diag-fix-advice">
                              {{ primaryFix(row).advice }}
                            </p>
                            <div v-if="primaryFix(row).before" class="run-diag-code is-before">
                              <span class="run-diag-sign">−</span>{{ primaryFix(row).before }}
                            </div>
                            <div v-if="primaryFix(row).after" class="run-diag-code is-after">
                              <span class="run-diag-sign">+</span>{{ primaryFix(row).after }}
                            </div>
                          </div>
                        </div>

                        <!-- 失败截图：诊断本身也可能失败或跳过，图照样要给——
                             模型说不清的时候，人得自己看一眼现场。 -->
                        <div v-if="shotList(row).length" class="run-diag-shots">
                          <a
                            v-for="shot in shotList(row)"
                            :key="shot"
                            :href="artifactUrl(shot)"
                            target="_blank"
                            rel="noopener"
                            class="run-diag-shot"
                            :title="shot"
                          >
                            <img :src="artifactUrl(shot)" :alt="shot" loading="lazy" @error="markShotBroken(shot)" />
                          </a>
                          <span v-if="shotCount(row) > shotList(row).length" class="run-diag-shot-more">
                            共 {{ shotCount(row) }} 张
                          </span>
                        </div>
                      </div>

                      <button
                        type="button"
                        :class="['run-diag-fold', { 'is-open': diagDetail.has(caseKey(row)) }]"
                        @click="toggleSet(diagDetail, caseKey(row))"
                      >
                        <span class="run-err-caret">›</span>
                        {{ diagDetail.has(caseKey(row)) ? '收起详情' : '展开详情' }}
                        <span class="run-diag-fold-hint">{{ diagFoldHint(row) }}</span>
                      </button>

                      <div v-if="diagDetail.has(caseKey(row))" class="run-diag-more">
                        <p v-if="row.diag.detail" class="run-diag-detail">{{ row.diag.detail }}</p>

                        <div v-if="extraFixes(row).length" class="run-diag-fixes">
                          <span class="run-diag-sec">其他改法</span>
                          <div v-for="(fix, i) in extraFixes(row)" :key="i" class="run-diag-fix">
                            <div class="run-diag-fix-head">
                              <span class="run-diag-fix-label">{{ fix.label }}</span>
                              <span v-if="fix.where" class="run-diag-fix-where">{{ fix.where }}</span>
                            </div>
                            <p v-if="fix.advice" class="run-diag-fix-advice">{{ fix.advice }}</p>
                            <div v-if="fix.before" class="run-diag-code is-before">
                              <span class="run-diag-sign">−</span>{{ fix.before }}
                            </div>
                            <div v-if="fix.after" class="run-diag-code is-after">
                              <span class="run-diag-sign">+</span>{{ fix.after }}
                            </div>
                          </div>
                        </div>

                        <div v-if="row.diag.evidence?.length" class="run-diag-ev">
                          <span class="run-diag-sec">依据</span>
                          <div v-for="(line, i) in row.diag.evidence" :key="i" class="run-diag-ev-row">{{ line }}</div>
                        </div>

                        <div class="run-diag-meta">
                          <span v-if="row.diag.confidence">置信度 {{ confidenceLabel(row.diag.confidence) }}</span>
                          <span v-if="row.diag.elapsed">耗时 {{ row.diag.elapsed }}s</span>
                          <span v-if="row.diag.model">{{ row.diag.model }}</span>
                        </div>
                        <div v-if="row.diag.fixes?.some(fix => fix.after)" class="run-diag-note">
                          带 + 的写法是 AI 的建议、没跑过验证；改完请再执行一次这条用例。
                        </div>
                      </div>
                    </div>
                    <div v-else-if="row.diagPending" class="run-diag-wait">
                      AI 正在分析这一条…
                    </div>
                    <button
                      v-else-if="FAILED_STATES.includes(row.status)"
                      type="button"
                      class="run-diag-idle"
                      :disabled="diagBusy || diagRunning"
                      @click="rediagnose(row)"
                    >
                      <span class="run-diag-idle-icon">✦</span>
                      AI 分析这条失败
                    </button>

                    <!-- 执行步骤：原始 keyword 树是代码级的（一百步里大半是 Call Method 这种胶水），
                         默认只铺顶层，点开才往下钻；失败那条路径自动展开 -->
                    <div v-if="row.steps?.length" class="run-steps">
                      <div class="run-steps-head">
                        <span>执行步骤</span>
                        <span class="run-steps-hint">{{ stepSummary(row) }}</span>
                        <button
                          v-if="hasExpandableSteps(row)"
                          type="button"
                          class="run-steps-fold"
                          @click="toggleAllSteps(row)"
                        >{{ stepsAllOpen(row) ? '收起全部' : '展开全部' }}</button>
                        <button
                          v-if="hasQuietSteps(row)"
                          type="button"
                          class="run-steps-fold"
                          @click="toggleQuietSteps(row)"
                        >{{ showQuiet.has(caseKey(row)) ? '隐藏琐碎步骤' : '显示琐碎步骤' }}</button>
                      </div>
                      <div
                        v-for="step in visibleSteps(row)"
                        :key="step.idx"
                        :title="step.error || ''"
                        :class="['run-step', {
                          'is-bad': step.status === 'failed',
                          'is-quiet': step.category === 'hook' || step.category === 'fixture'
                        }]"
                      >
                        <span
                          :class="['run-step-caret', { 'is-open': expandedSteps.has(stepKey(row, step.idx)) }]"
                          :style="{ marginLeft: (step.depth || 0) * 13 + 'px' }"
                          @click.stop="toggleStep(row, step)"
                        >{{ step.children?.length ? '›' : '' }}</span>
                        <span class="run-step-title">{{ step.title }}</span>
                        <span v-if="step.category" class="run-step-cat">{{ step.category }}</span>
                        <span class="run-step-cost">
                          {{ msText(step.duration_ms) }}
                        </span>
                      </div>
                    </div>

                    <!-- 有诊断卡时截图已经在卡里，这里不再重复；没有诊断（还没点分析）
                         才留在原处，保证「没点 AI 也能看到失败现场」。 -->
                    <div v-if="row.screenshots?.length && !row.diag" class="run-shots">
                      <template v-for="shot in row.screenshots" :key="shot">
                        <a
                          v-if="!brokenShots.has(shot)"
                          :href="artifactUrl(shot)"
                          target="_blank"
                          rel="noopener"
                          class="run-shot"
                        >
                          <img :src="artifactUrl(shot)" :alt="shot" loading="lazy" @error="markShotBroken(shot)" />
                        </a>
                        <!-- 产物只保留最近 20 次：旧运行点开时截图可能已经被清掉了，
                             不要留一个破图标在那儿。 -->
                        <span v-else class="run-shot is-missing">截图已清理</span>
                      </template>
                    </div>
                    <div v-if="row.artifacts?.length" class="run-artifacts">
                      <a
                        v-for="item in row.artifacts.filter(entry => entry.type !== 'image/png')"
                        :key="item.path"
                        :href="artifactUrl(item.path)"
                        target="_blank"
                        rel="noopener"
                        class="list-act"
                      >{{ item.name || item.path }}</a>
                    </div>
                  </div>
                </div>
              </template>
            </template>
          </div>
        </template>

        <!-- 代码页：和工作区里那个脚本一一对应，切回报告不影响这里已选的文件 -->
        <CodeView v-else :workspace="workspace" :file="codeFile" />
      </section>

      <!-- 运行记录抽屉：从目录栏底部入口打开，不再横跨前两栏占一整条高度。 -->
      <div v-if="historyOpen" class="run-hist-mask" @click="historyOpen = false"></div>
      <aside v-if="historyOpen" class="run-hist-drawer" aria-label="运行记录">
        <div class="run-hist-drawer-head">
          <div class="run-hist-drawer-title">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3.5 12a8.5 8.5 0 1 0 2.4-5.9L3 9" />
              <path d="M3 4v5h5M12 7.5V12l3 2" />
            </svg>
            <span>运行记录</span>
            <span class="run-hist-drawer-count">{{ history.length }}</span>
          </div>
          <button type="button" class="run-hist-close" title="关闭运行记录" aria-label="关闭运行记录" @click="historyOpen = false">×</button>
        </div>
        <div class="run-hist-drawer-tools">
          <div class="run-hist-scopes">
            <button
              type="button"
              :class="['run-hist-scope', { 'is-on': historyScope === 'workspace' }]"
              @click="setHistoryScope('workspace')"
            >本工作区</button>
            <button
              type="button"
              :class="['run-hist-scope', { 'is-on': historyScope === 'all' }]"
              @click="setHistoryScope('all')"
            >全部</button>
          </div>
          <button type="button" class="run-hist-refresh" title="重新拉取运行记录" @click="loadHistory()">刷新</button>
        </div>
        <div class="run-hist-body">
          <div v-if="!history.length" class="run-hist-empty">
            还没有运行记录，跑完一次就会列在这里。
          </div>
          <button
            v-for="item in history"
            :key="item.id"
            type="button"
            :class="['run-hist-row', { 'is-active': item.id === run?.id }]"
            :title="historyTitle(item)"
            @click="openRun(item.id)"
          >
            <span :class="['run-dot', 'is-' + item.status]"></span>
            <span class="run-hist-time">{{ historyTime(item) }}</span>
            <span v-if="historyScope === 'all'" class="run-hist-ws">{{ shortWorkspace(item.workspace) }}</span>
            <span class="run-hist-nums">
              <span v-if="item.status === 'running'" class="is-zero">执行中</span>
              <template v-else-if="item.passed || item.failed">
                <span class="is-ok">✓ {{ item.passed }}</span>
                <span v-if="item.failed" class="is-bad">✕ {{ item.failed }}</span>
              </template>
              <span v-else class="is-zero">—</span>
            </span>
            <span class="run-hist-cost">{{ item.duration_ms ? seconds(item.duration_ms) : '—' }}</span>
          </button>
        </div>
      </aside>

      <div class="run-foot">
        <span class="run-picked">
          已选 <b>{{ selected.size }}</b> 条<template v-if="selected.size"> · 跨 {{ selectedDirs }} 个目录</template>
        </span>
        <button v-if="selected.size" type="button" class="list-act" @click="clearSelected">清空</button>
        <span class="run-foot-spacer"></span>
        <el-button
          v-if="selected.size === 1"
          size="small"
          :loading="debugging"
          :disabled="activeRun || framework !== 'robot-selenium'"
          :title="framework !== 'robot-selenium'
            ? '调试执行目前只支持 Robot 用例'
            : '一条一条跑，能暂停、单步、失败时浏览器留在现场'"
          @click="debugExecute"
        >调试执行</el-button>
        <el-button
          type="primary"
          size="small"
          :loading="starting"
          :disabled="!selected.size || activeRun"
          @click="execute"
        >执行所选用例</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download, Refresh, Search } from '@element-plus/icons-vue'
import api from '../api'
import CodeView from '../components/CodeView.vue'
import { dockUrl } from '../utils/debugDock'

const STORAGE_KEY = 'autocase.recording.config'
const POLL_MS = 1500
// 页签顺序跟着默认走：代码在前，报告在后。跑完会自动切到报告，用户不用自己找。
const REPORT_TABS = [
  { value: 'code', label: '代码' },
  { value: 'report', label: '报告' }
]

const route = useRoute()
const router = useRouter()
const workspace = ref('')
const cases = ref([])
const framework = ref('')
const note = ref('')
const keyword = ref('')
// 「只看生成」：只过滤中间那列的显示，不动勾选——切回来时之前勾的还在。
const onlyGen = ref(false)
const loading = ref(false)
const starting = ref(false)
// 调试执行的启动态：和「执行所选用例」分开，两者互不阻塞。
const debugging = ref(false)
// 当前工作区的 Chrome / chromedriver 版本对照（只读检测）与下载态。
const driver = ref(null)
const driverDownloading = ref(false)
// 共享缓存里的驱动列表（来自 /automation/testrun/driver）。
const cachedDrivers = ref([])
// 临时选择的缓存驱动版本：空串 = 自动匹配。只在本次页面内存里，不落盘、不跨次保留。
const driverChoice = ref('')
// 标题右侧的环境摘要弹层；驱动版本选择、下载和管理都在里面。
const envOpen = ref(false)

const selected = reactive(new Set())
const expandedFiles = reactive(new Set())
const opened = reactive(new Set())
const brokenShots = reactive(new Set())
// 步骤树的展开状态（key = 用例 + 该步在 steps 里的下标）与「显示琐碎步骤」开关。
// RF 的 keyword 树是代码级的：一个登录用例能有一百步，全铺出来没法看。
const expandedSteps = reactive(new Set())
const showQuiet = reactive(new Set())
// 诊断卡默认只给结论和一条改法，依据/推理/元信息收在「展开详情」里；
// 错误原文默认只给主错误，后置的连带失败收在「其他失败」里。
const diagDetail = reactive(new Set())
const errorMore = reactive(new Set())

const activeFolder = ref('')
const expandedDirs = reactive(new Set())
const run = ref(null)
const history = ref([])
// 运行记录抽屉：默认收起，目录栏底部常驻入口和最近一次摘要；
// 点开后在主卡片内以抽屉查看，默认范围仍只看当前工作区。
const historyOpen = ref(false)
const historyScope = ref('workspace')
// 生成完脚本跳过来时的定位状态：file 是相对工作区的路径，cases 是勾上的条数。
// missing 非空表示「文件确实写了，但这一次没枚举出来」，提示条要换个说法。
const focus = reactive({ file: '', cases: 0, missing: '', scanning: false })
let pollTimer = null
// AI 诊断是跑完之后才开始的第二段异步：一条实测 20～45 秒，5 条要两三分钟。
// 跑完就停轮询的话，界面上永远看不到结论，所以单独一个轮询接力。
let diagTimer = null
let diagPolls = 0
const DIAG_POLL_MS = 4000
const DIAG_MAX_POLLS = 120
const diagBusy = ref(false)

// 报告区的筛选状态。换一次运行就重置——上一批的标签在下一批里往往不存在，
// 留着会把新结果筛成空列表，看起来像「没跑出来」。
const statusFilter = ref('all')
const groupByFile = ref(true)
const collapsedGroups = reactive(new Set())
const tagFilter = reactive(new Set())

// 右侧是「报告」还是「代码」。codeFile 独立于运行记录存在：
// 看代码不要求先跑一次，也不因为切了运行记录就丢。
// 默认落在「代码」：进这个页面的第一件事通常是看脚本长什么样，而不是读上一次的旧报告
// （那份报告往往还是上个版本、别人跑出来的）。跑完一轮才自动切到报告，见 pollOnce。
const reportTab = ref('code')
const codeFile = ref(null)
// 用户手动点过页签：这一轮跑完就别再把画面抢回报告了——
// 他多半正对着代码看到一半。下一次点「执行」重新归位。
const tabPinned = ref(false)
function pickTab(value) {
  reportTab.value = value
  tabPinned.value = true
}

// 换工作区后旧的相对路径不再有意义，直接清掉，免得留一个固定在 404 的代码页。
// 页签不跟着切：代码本来就是默认页，切到报告反而会盖住用户的意图。
watch(workspace, () => {
  codeFile.value = null
  driver.value = null
  cachedDrivers.value = []
  driverChoice.value = ''
  envOpen.value = false
  historyOpen.value = false
  if (workspace.value) loadDriver()
})

// 当前生效的驱动展示：选了缓存版本就看它，否则看自动匹配结果。
const selectedDriver = computed(() => {
  const version = driverChoice.value
  if (!version) return null
  return cachedDrivers.value.find(item => item.version === version) || null
})

const driverChip = computed(() => {
  const info = driver.value || {}
  const picked = selectedDriver.value
  if (picked) {
    const matched = picked.matches_chrome
      || (info.chrome_version && String(picked.version || '').split('.')[0] === String(info.chrome_version).split('.')[0])
    return {
      ok: !!matched,
      text: `chromedriver ${picked.version}${matched ? ' · 已匹配' : ' · 不匹配'}`
    }
  }
  if (info.match) {
    return { ok: true, text: `chromedriver ${info.driver_version || '未找到'} · 已匹配` }
  }
  if (info.source === 'cache') {
    return { ok: true, text: `chromedriver ${info.cached_version || '缓存'} · 将用缓存` }
  }
  return {
    ok: false,
    text: `chromedriver ${info.driver_version || '未找到'}${info.chrome_version ? ' · 不匹配' : ''}`
  }
})

const driverNeedsDownload = computed(() => {
  const info = driver.value
  if (!info || !info.chrome_version) return false
  if (driverChoice.value) return false
  return !info.match && info.source !== 'cache'
})

const envSummary = computed(() => {
  const info = driver.value || {}
  const chrome = info.chrome_version ? `Chrome ${String(info.chrome_version).split('.')[0]}` : 'Chrome 未检测'
  const drv = driverChip.value.ok ? '驱动已匹配' : driverNeedsDownload.value ? '驱动需下载' : '驱动需处理'
  return `${chrome} · ${drv}`
})

async function loadDriver() {
  if (!workspace.value) return
  try {
    const { data } = await api.getTestRunDriver(workspace.value)
    driver.value = data?.chrome || null
    cachedDrivers.value = Array.isArray(data?.drivers) ? data.drivers : []
    // 缓存被清掉或换工作区后，原先选的版本可能已不在列表里。
    if (driverChoice.value && !cachedDrivers.value.some(item => item.version === driverChoice.value)) {
      driverChoice.value = ''
    }
  } catch {
    driver.value = null
    cachedDrivers.value = []
  }
}

async function downloadDriver() {
  const info = driver.value
  const chrome = info?.chrome_version || ''
  if (!chrome || driverDownloading.value) return false
  driverDownloading.value = true
  try {
    const { data } = await api.downloadRecordingDriver(chrome)
    ElMessage.success(`已下载 chromedriver ${data.version || ''}，请重新点击执行`)
    await loadDriver()
    return true
  } catch (error) {
    ElMessage.error(errorText(error))
    return false
  } finally {
    driverDownloading.value = false
  }
}

// 点「执行所选用例」/「调试执行」前的版本检查：Robot 项目且驱动与 Chrome 主版本
// 不一致、又没有可用共享缓存时，先问要不要下载匹配版本；下载完不自动执行。
// 手动选了缓存驱动但与 Chrome 主版本不一致时，只确认不匹配就允许继续（不触发下载）。
// 返回 true 表示可以继续发起执行。
async function ensureDriverReady() {
  if (framework.value !== 'robot-selenium' || driverDownloading.value) {
    return true
  }
  const picked = selectedDriver.value
  if (picked) {
    const matched = driverChip.value.ok
    if (matched) return true
    try {
      await ElMessageBox.confirm(
        `所选驱动 ${picked.version} 与本机 Chrome ${driver.value?.chrome_version || ''} 主版本不一致，`
          + '执行时可能报 Runtime.evaluate 或会话创建失败。\n\n确定仍用这个版本执行？',
        '版本不匹配',
        {
          type: 'warning',
          confirmButtonText: '仍然执行',
          cancelButtonText: '取消',
          distinguishCancelAndClose: true,
        }
      )
    } catch {
      return false
    }
    return true
  }
  if (!driverNeedsDownload.value) {
    return true
  }
  const info = driver.value
  const project = shortWorkspace(workspace.value)
  const projectDriver = info.driver_version
    ? `chromedriver 为 ${info.driver_version}`
    : '没有可用的 chromedriver'
  try {
    await ElMessageBox.confirm(
      `当前项目 ${project} 的 ${projectDriver}，本机 Chrome 为 ${info.chrome_version}，主版本不一致，`
        + '执行时可能报 Runtime.evaluate 或会话创建失败。\n\n'
        + '是否下载与本机 Chrome 匹配的驱动？（下载到共享缓存，不改项目 tools/）',
      '版本不匹配',
      {
        type: 'warning',
        confirmButtonText: '下载匹配版本',
        cancelButtonText: '先不下载',
        distinguishCancelAndClose: true,
      }
    )
  } catch {
    return false
  }
  await downloadDriver()
  return false
}

const FAILED_STATES = ['failed', 'timedOut', 'interrupted', 'error']

const frameworkLabel = computed(() => ({
  'playwright-ts': 'Playwright TypeScript',
  'robot-selenium': 'Robot Framework'
}[framework.value] || framework.value))

const activeRun = computed(() => run.value && run.value.status === 'running')
const searching = computed(() => !!keyword.value.trim())

const percent = computed(() => {
  const progress = run.value?.progress
  if (!progress || !progress.total) return 8
  return Math.min(100, Math.round((progress.done / progress.total) * 100))
})

// 环境一行：版本 + 运行时 + project。换台机器复现失败时，第一眼看的就是这个。
const envLine = computed(() => {
  const env = run.value?.env || {}
  const bits = []
  if (env.tool || env.version) bits.push(`${env.tool || 'Playwright'} ${env.version || ''}`.trim())
  if (env.runtime) bits.push(env.runtime)
  if ((env.projects || []).length) bits.push(`projects ${env.projects.join(', ')}`)
  return bits.join(' · ')
})

const statusTabs = computed(() => {
  const rows = run.value?.results || []
  const count = list => rows.filter(row => list.includes(row.status)).length
  return [
    { value: 'all', label: '全部', count: rows.length },
    { value: 'failed', label: '失败', count: count(FAILED_STATES) },
    { value: 'passed', label: '通过', count: count(['passed']) },
    { value: 'skipped', label: '跳过', count: count(['skipped']) }
  ]
})

const availableTags = computed(() => {
  const tags = new Set()
  for (const row of run.value?.results || []) {
    for (const tag of row.tags || []) tags.add(String(tag))
  }
  return [...tags].sort()
})

const visibleResults = computed(() => {
  const rows = run.value?.results || []
  return rows.filter(row => {
    if (statusFilter.value === 'failed' && !FAILED_STATES.includes(row.status)) return false
    if (statusFilter.value === 'passed' && row.status !== 'passed') return false
    if (statusFilter.value === 'skipped' && row.status !== 'skipped') return false
    if (tagFilter.size && !(row.tags || []).some(tag => tagFilter.has(String(tag)))) return false
    return true
  })
})

// 分组后组内失败排前面：一个文件里十几条用例，先看到红的那几条。
const groupedResults = computed(() => {
  const rows = visibleResults.value
  if (!groupByFile.value) return [{ key: '__all', file: '', items: rows, failed: 0 }]
  const groups = new Map()
  for (const row of rows) {
    const key = row.file || '（未归属文件）'
    if (!groups.has(key)) groups.set(key, { key, file: key, items: [], failed: 0 })
    const group = groups.get(key)
    group.items.push(row)
    if (FAILED_STATES.includes(row.status)) group.failed += 1
  }
  const rank = row => (FAILED_STATES.includes(row.status) ? 0 : (row.status === 'skipped' ? 1 : 2))
  for (const group of groups.values()) group.items.sort((a, b) => rank(a) - rank(b))
  return [...groups.values()]
})

const caseIndex = computed(() => {
  const map = new Map()
  for (const item of cases.value) map.set(item.id, item)
  return map
})

// 搜索按标题 / 文件 / 标签过滤，但**不按当前目录**过滤：
// 在 500 条用例里找东西时，用户多半不知道它在哪个目录下。
const matched = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  if (!text) return cases.value
  return cases.value.filter(item => (
    item.title.toLowerCase().includes(text)
    || item.file.toLowerCase().includes(text)
    || (item.tags || []).some(tag => String(tag).toLowerCase().includes(text))
  ))
})

// 目录树按路径分段重建：后端给的是扁平的 `测试用例层/信令跟踪/N2信令分析`。
// 每个节点都挂着它下面**递归**的全部用例，父目录的勾选与计数才准。
const folderTree = computed(() => {
  const root = { path: '', name: '全部用例', children: new Map(), cases: [] }
  for (const item of cases.value) {
    root.cases.push(item)
    let node = root
    let acc = ''
    for (const part of String(item.dir || '').split('/').filter(Boolean)) {
      acc = acc ? acc + '/' + part : part
      if (!node.children.has(part)) {
        node.children.set(part, { path: acc, name: part, children: new Map(), cases: [] })
      }
      node = node.children.get(part)
      node.cases.push(item)
    }
  }
  return root
})

const folderRows = computed(() => {
  const rows = []
  const generatedAt = (list) => list.reduce((n, item) => n + (item.generated ? 1 : 0), 0)
  const walk = (node, depth) => {
    const kids = [...node.children.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh'))
    rows.push({
      path: node.path,
      name: node.name,
      depth,
      count: node.cases.length,
      // 子目录里的生成用例也算进来：上层目录才是最先被看到的那一层。
      gen: generatedAt(node.cases),
      cases: node.cases,
      hasChildren: kids.length > 0
    })
    for (const kid of kids) walk(kid, depth + 1)
  }
  const top = [...folderTree.value.children.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh'))
  for (const node of top) walk(node, 0)
  return rows
})

// 「全部用例」那一行的生成标 / 「只看生成」按钮的显示条件。
const genTotal = computed(() => cases.value.reduce((n, item) => n + (item.generated ? 1 : 0), 0))

// 71 个目录全铺开要滚很久；默认只展开一级，剩下的按需点箭头。
// 注意「折叠」只影响显示：折叠着的目录照样能整组勾选，点目录名也照样筛选右侧文件。
const visibleFolderRows = computed(() => {
  const open = new Set(expandedDirs)
  return folderRows.value.filter(row => {
    for (let depth = 0; depth < row.depth; depth += 1) {
      const parent = parentOf(row.path, depth)
      if (parent && !open.has(parent)) return false
    }
    return true
  })
})

const scopedCases = computed(() => {
  const base = searching.value
    ? matched.value
    : (!activeFolder.value
        ? cases.value
        : cases.value.filter(item => item.dir === activeFolder.value
          || item.dir.startsWith(activeFolder.value + '/')))
  // 只看生成是纯粹的显示过滤，不动勾选状态：切回来时之前勾的还在。
  return onlyGen.value ? base.filter(item => item.generated) : base
})

const fileGroups = computed(() => {
  const files = new Map()
  for (const item of scopedCases.value) {
    if (!files.has(item.file)) {
      files.set(item.file, { path: item.file, name: baseName(item.file), cases: [] })
    }
    files.get(item.file).cases.push(item)
  }
  return [...files.values()].sort((a, b) => a.path.localeCompare(b.path, 'zh'))
})

const scopeLabel = computed(() => {
  if (searching.value) return `搜索结果 · ${fileGroups.value.length} 个文件`
  const name = activeFolder.value ? baseName(activeFolder.value) : '全部用例'
  // 开了「只看生成」时先说范围：否则标题写着 330 个文件、下面只有 1 个，像出错了。
  if (onlyGen.value) return `${name} · 生成 ${fileGroups.value.length} 个文件`
  return `${name} · ${fileGroups.value.length} 个文件`
})

const scopeAllPicked = computed(() => {
  const all = fileGroups.value.flatMap(file => file.cases)
  return all.length > 0 && all.every(item => selected.has(item.id))
})

// 「跨 N 个目录」比「已选 N 条」更能说明这次选得散不散。
const selectedDirs = computed(() => {
  const dirs = new Set()
  for (const id of selected) {
    const item = caseIndex.value.get(id)
    if (item) dirs.add(item.dir || '.')
  }
  return dirs.size
})

onMounted(async () => {
  window.addEventListener('keydown', onGlobalKeydown)
  workspace.value = pickWorkspace()
  if (!workspace.value) return
  await loadCases()
  loadHistory()
  // 定位放在全量枚举之后：目录树已经建好，才切得了目录、也才滚得到那一行。
  await applyFocus()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  clearTimeout(pollTimer)
  clearTimeout(diagTimer)
})

function onGlobalKeydown(event) {
  if (event.key === 'Escape' && historyOpen.value) historyOpen.value = false
}

function pickWorkspace() {
  const fromQuery = typeof route.query.workspace === 'string' ? route.query.workspace.trim() : ''
  if (fromQuery) return fromQuery
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}')
    return String(saved.workspace || '').trim()
  } catch {
    return ''
  }
}

function normalizedPath(value) {
  return String(value || '').replace(/\\/g, '/').replace(/^\.\//, '')
}

function isFocused(path) {
  return !!focus.file && normalizedPath(path) === focus.file
}

// 生成完成跳过来时，把「哪个文件、哪几条用例」变成页面上的勾选状态。
// 不做静默失败：找不到就在提示条里说清楚，并留一个重新扫描。
async function applyFocus() {
  const file = typeof route.query.file === 'string' ? normalizedPath(route.query.file.trim()) : ''
  if (!file) return
  focus.file = file
  focus.cases = 0
  focus.missing = ''

  let hits = cases.value.filter(item => normalizedPath(item.file) === file)
  if (!hits.length) {
    // 刚写出的文件可能不在刚才那次枚举里（2 分钟缓存、或不在约定目录下）：按文件补一次。
    hits = await fetchFocused(file)
  }
  if (!hits.length) {
    focus.missing = file
    return
  }

  // 侧栏目录跟着切过去，否则中间列被目录过滤成空——勾上了也看不见。
  const dir = hits[0].dir || ''
  activeFolder.value = dir && folderRows.value.some(row => row.path === dir) ? dir : ''
  expandedFiles.add(hits[0].file)
  toggleMany(hits, true)
  // 从「生成脚本」跳过来：默认就停在代码页，顺手把这个文件的脚本摊开。
  // 不这么做，第一屏是「还没选文件」，等于白跳这一趟。
  // 路径用扫描结果里的那份（而不是 URL 里的），它才是读源码接口认的写法。
  const opened = hits[0].file || file
  codeFile.value = { path: opened, name: opened.split('/').pop() }
  focus.cases = hits.length
  await revealFocused()
}

async function fetchFocused(file) {
  focus.scanning = true
  try {
    const { data } = await api.listTestCasesIn(workspace.value, [file])
    const incoming = data.cases || []
    // 合并进全量列表：目录树和计数仍然对，新文件也能出现在中间列。
    const known = new Set(cases.value.map(item => item.id))
    for (const item of incoming) {
      if (known.has(item.id)) continue
      cases.value.push(item)
      known.add(item.id)
    }
    if ((data.missing || []).length) focus.missing = data.missing[0]
    return incoming
  } catch (error) {
    focus.missing = file
    ElMessage.error(errorText(error))
    return []
  } finally {
    focus.scanning = false
  }
}

async function revealFocused() {
  await nextTick()
  const row = document.querySelector('.file-group.is-focus')
  if (row && row.scrollIntoView) row.scrollIntoView({ block: 'center', behavior: 'smooth' })
}

async function rescanFocus() {
  if (!focus.file || focus.scanning) return
  const hits = await fetchFocused(focus.file)
  if (!hits.length) return
  focus.missing = ''
  activeFolder.value = ''
  expandedFiles.add(hits[0].file)
  toggleMany(hits, true)
  focus.cases = hits.length
  await revealFocused()
}

function clearFocus() {
  focus.file = ''
  focus.cases = 0
  focus.missing = ''
}

function baseName(path) {
  const text = String(path || '')
  const cut = text.lastIndexOf('/')
  return cut >= 0 ? text.slice(cut + 1) : text
}

function seconds(ms) {
  const value = Number(ms) / 1000
  if (!Number.isFinite(value)) return ''
  if (value < 60) return value.toFixed(1) + 's'
  const min = Math.floor(value / 60)
  return min + 'm' + String(Math.round(value - min * 60)).padStart(2, '0') + 's'
}

function formatTime(value) {
  if (!value) return '—'
  const date = new Date(value.endsWith('Z') ? value : value + 'Z')
  if (Number.isNaN(date.getTime())) return value
  const pad = num => String(num).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

const STATUS_LABELS = {
  running: '执行中',
  passed: '全部通过',
  failed: '有失败',
  stopped: '已停止',
  error: '未能执行'
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status || '—'
}

function statusTone(status) {
  if (status === 'passed') return 'is-ok'
  if (status === 'failed') return 'is-danger'
  if (status === 'running') return 'is-accent'
  if (status === 'error') return 'is-warn'
  return ''
}

/* ------------------------------------------------------------ 运行记录面板 */
// 后端存的是 UTC（datetime.utcnow），formatTime 会给缺失的时区补 Z，这里沿用同一套
function historyTime(item) {
  if (!item.started_at) return '—'
  const raw = String(item.started_at)
  const date = new Date(raw.endsWith('Z') ? raw : raw + 'Z')
  if (Number.isNaN(date.getTime())) return raw
  const pad = num => String(num).padStart(2, '0')
  const hm = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const today = new Date()
  if (date.toDateString() === today.toDateString()) return hm
  const yesterday = new Date(today)
  yesterday.setDate(today.getDate() - 1)
  if (date.toDateString() === yesterday.toDateString()) return `昨天 ${hm}`
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${hm}`
}

function shortWorkspace(path) {
  const text = String(path || '')
  return text.split(/[\\/]/).filter(Boolean).pop() || text || '—'
}

const historyEntryHint = computed(() => {
  const item = history.value[0]
  if (!item) return '暂无记录'
  if (item.status === 'running') return '执行中'
  const cost = item.duration_ms ? seconds(item.duration_ms) : ''
  return cost ? `上次 ${cost}` : `上次 ${statusLabel(item.status)}`
})

function historyTitle(item) {
  const bits = [formatTime(item.started_at), statusLabel(item.status),
                `${item.passed}/${item.total} 通过`]
  if (item.failed) bits.push(`${item.failed} 失败`)
  if (item.duration_ms) bits.push(seconds(item.duration_ms))
  bits.push(shortWorkspace(item.workspace))
  return bits.join(' · ')
}

function setHistoryScope(value) {
  if (historyScope.value === value) return
  historyScope.value = value
  loadHistory()
}

// 轮询只刷新 run 本身，列表项跟着同步一下：否则「执行中」那条会一直停在开始时的 0/0
function syncHistory(item) {
  const hit = history.value.find(row => row.id === item.id)
  if (!hit) return
  hit.status = item.status
  hit.total = item.total
  hit.passed = item.passed
  hit.failed = item.failed
  hit.duration_ms = item.duration_ms
}

function checkState(list) {
  if (!list.length) return 'none'
  let hit = 0
  for (const item of list) if (selected.has(item.id)) hit += 1
  if (hit === 0) return 'none'
  return hit === list.length ? 'all' : 'some'
}

function toggleOne(id, value) {
  if (value) selected.add(id)
  else selected.delete(id)
}

function toggleMany(list, value) {
  for (const item of list) {
    if (value) selected.add(item.id)
    else selected.delete(item.id)
  }
}

function toggleScopeAll() {
  toggleMany(fileGroups.value.flatMap(file => file.cases), !scopeAllPicked.value)
}

function clearSelected() {
  selected.clear()
}

function pickFolder(path) {
  activeFolder.value = path
  // 换目录就清搜索：否则用户会以为新目录里一条用例都没有。
  keyword.value = ''
}

function parentOf(path, depth) {
  const parts = String(path || '').split('/')
  if (parts.length <= depth + 1) return ''
  return parts.slice(0, depth + 1).join('/')
}

function isDirOpen(path) {
  return expandedDirs.has(path)
}

function toggleDir(path) {
  if (expandedDirs.has(path)) expandedDirs.delete(path)
  else expandedDirs.add(path)
}

// 搜索时直接展开命中文件：只给一串文件名的话，用户还得再点开才知道哪条命中了。
// 命中文件太多（宽泛关键词）时不展开，否则一次铺出上百条用例反而更看不清。
const searchExpands = computed(() => searching.value && fileGroups.value.length <= 30)

// 压平的文件没有「展开」这回事：只有一条用例，展开也只是把同一条用例再画一遍。
// 之前这里的判据只看 path，生成后跳过来会把命中的文件塞进 expandedFiles，
// 于是同一个文件既画了压平行、又画了子列表——看起来就像又长出一层文件夹。
function isFileOpen(file) {
  if (isFlat(file)) return false
  return searchExpands.value || expandedFiles.has(file.path)
}

// ---------- 单用例文件压平 ----------
// 工作区里 91% 的 .robot 只有一条用例（实测 328 个文件里 299 个），
// 还要点一下箭头才能看见唯一的那条，等于白点。这类文件直接当一行：
// 不显示箭头、不渲染子列表，点文件名就选中它。
function isFlat(file) {
  return file.cases.length === 1
}

function flatCase(file) {
  return file.cases.length === 1 ? file.cases[0] : null
}

// 用例名和文件名差不多时再显示一遍是噪音，只有不一样才补在第二行。
function flatTitle(file) {
  const item = flatCase(file)
  if (!item || !item.title) return ''
  return item.title === file.name.replace(/\.[^.]+$/, '') ? '' : item.title
}

function fileTip(file) {
  const item = flatCase(file)
  return item ? `${file.path}\n用例：${item.title}` : file.path
}

// 文件级「生成」标：文件里任意一条用例带标记就亮。
function fileHasGenerated(file) {
  return file.cases.some(item => item.generated)
}

function onFileClick(file) {
  const item = flatCase(file)
  if (item) {
    // 压平的行点哪儿都是「选这条用例」，没有可展开的东西。
    toggleOne(item.id, !selected.has(item.id))
    return
  }
  toggleFile(file.path)
}

function toggleFile(path) {
  if (expandedFiles.has(path)) expandedFiles.delete(path)
  else expandedFiles.add(path)
}

/** 看这个文件写的什么。勾选状态无关——没选它也能看。 */
function openCode(file) {
  codeFile.value = { path: file.path, name: file.name }
  reportTab.value = 'code'
}

// Robot 的 suite 就是目录路径，跟左边分组重复；Playwright 的 suite 是 describe 链，得留着。
function caseMeta(item) {
  const bits = []
  if (item.framework !== 'robot-selenium' && item.suite) bits.push(item.suite)
  if (item.project) bits.push(item.project)
  if ((item.tags || []).length) bits.push(item.tags.join(' / '))
  return bits.join(' · ')
}

function firstLine(text) {
  return String(text || '').split('\n').find(line => line.trim()) || ''
}

/* 错误原文拆成「主错误 + 其余」。
   RF 会把后置里的连带失败接在主错误后面（Also teardown failed: ...），
   Playwright 会接一大段 Call log —— 两样都比主错误长，全铺出来就把结论挤到屏幕外了。
   只认这两种已知格式，别的原样当主错误，不猜。 */
function errorParts(text) {
  const raw = String(text || '')
  const marks = [
    { mark: '\nAlso teardown failed', label: '其他失败' },
    { mark: '\nCall log:', label: '调用日志' }
  ]
  for (const item of marks) {
    const at = raw.indexOf(item.mark)
    if (at > 0) {
      return { main: raw.slice(0, at).trim(), more: raw.slice(at).trim(), label: item.label }
    }
  }
  return { main: raw.trim(), more: '', label: '' }
}

function errorLines(text) {
  return errorParts(text).more.split('\n').filter(line => line.trim()).length
}

function toggleSet(set, key) {
  if (set.has(key)) set.delete(key)
  else set.add(key)
}

// 诊断卡默认只放第一条改法，其余进「展开详情」：失败一多，每条两三个改法会把报告冲垮。
function primaryFix(row) {
  return (row.diag?.fixes || [])[0] || null
}

function extraFixes(row) {
  return (row.diag?.fixes || []).slice(1)
}

// 卡片里最多两张缩略图，再多就只报个数——失败截图常有四五张，
// 其中大半是后置阶段拍的，全铺出来反而看不出主现场。
function shotList(row) {
  return (row.screenshots || []).filter(shot => !brokenShots.has(shot)).slice(0, 2)
}

function shotCount(row) {
  return (row.screenshots || []).length
}

function diagFoldHint(row) {
  const diag = row.diag || {}
  const bits = []
  if (diag.detail) bits.push('推理')
  if (diag.evidence?.length) bits.push(`依据 ${diag.evidence.length} 条`)
  if (extraFixes(row).length) bits.push(`另 ${extraFixes(row).length} 条改法`)
  return bits.join(' · ')
}

// 报告行的元信息。分组视图下文件名已经在组头上，这里不重复；平铺时才补回来。
function reportMeta(row) {
  const bits = []
  if (!groupByFile.value && row.file) bits.push(row.file)
  if (row.project) bits.push(`project ${row.project}`)
  if ((row.tags || []).length) bits.push(row.tags.join(' / '))
  return bits.join(' · ')
}

// 步骤多是毫秒级，用通用格式化会全变成 0.0s
function msText(value) {
  const millis = Number(value || 0)
  return millis < 1000 ? `${millis}ms` : `${(millis / 1000).toFixed(1)}s`
}

/* ---------------------------------------------------------------- 步骤树
   RF 的 keyword 树、Playwright 的 step 树都是代码级嵌套：一个登录用例能拍出
   一百步，其中大半是 Call Method / Evaluate 这种 0ms 胶水。这里按 depth 还原成树，
   默认只铺顶层，点开才往下钻；0ms 的叶子默认藏掉，失败的永远显示。 */

const QUIET_STEP_MS = 10
const stepTreeCache = new WeakMap()

function caseKey(row) {
  return row.id || `${row.file}|${row.title}`
}

function stepKey(row, index) {
  return `${caseKey(row)}:${index}`
}

// 只数顶层不建树：用例列表每行都要用，508 条 × 上百步也不能在渲染里卡住
function stepRootCount(row) {
  let count = 0
  for (const step of row.steps || []) if (!step.depth) count += 1
  return count
}

function hasExpandableSteps(row) {
  return (row.steps || []).some(step => (step.depth || 0) > 0)
}

function hasQuietSteps(row) {
  return (row.steps || []).some(step => step.status === 'passed' && (step.duration_ms || 0) < QUIET_STEP_MS)
}

function stepTree(row) {
  const steps = row.steps || []
  const cached = stepTreeCache.get(row)
  if (cached && cached.src === steps) return cached.tree
  const roots = []
  const stack = []
  steps.forEach((step, idx) => {
    const node = { ...step, idx, children: [] }
    const depth = Math.max(0, step.depth || 0)
    const parent = depth > 0 ? stack[depth - 1] : null
    if (parent) parent.children.push(node)
    else roots.push(node)
    stack[depth] = node
    stack.length = depth + 1
  })
  stepTreeCache.set(row, { src: steps, tree: roots })
  return roots
}

// 0ms 且没有子节点的通过步骤默认不显示；有子节点的必须留着，否则整棵子树被藏没
function isQuietLeaf(node, row) {
  if (showQuiet.has(caseKey(row))) return false
  return node.status === 'passed' && (node.duration_ms || 0) < QUIET_STEP_MS && !node.children.length
}

function visibleSteps(row) {
  const out = []
  const walk = nodes => {
    for (const node of nodes) {
      if (isQuietLeaf(node, row)) continue
      out.push(node)
      if (node.children.length && expandedSteps.has(stepKey(row, node.idx))) walk(node.children)
    }
  }
  walk(stepTree(row))
  return out
}

function toggleStep(row, node) {
  if (!node.children.length) return
  const key = stepKey(row, node.idx)
  if (expandedSteps.has(key)) expandedSteps.delete(key)
  else expandedSteps.add(key)
}

function walkStepNodes(row, visit) {
  const walk = nodes => {
    for (const node of nodes) {
      visit(node)
      if (node.children.length) walk(node.children)
    }
  }
  walk(stepTree(row))
}

function stepsAllOpen(row) {
  const roots = stepTree(row).filter(node => node.children.length)
  return roots.length > 0 && roots.every(node => expandedSteps.has(stepKey(row, node.idx)))
}

function toggleAllSteps(row) {
  const open = !stepsAllOpen(row)
  walkStepNodes(row, node => {
    if (!node.children.length) return
    const key = stepKey(row, node.idx)
    if (open) expandedSteps.add(key)
    else expandedSteps.delete(key)
  })
}

function toggleQuietSteps(row) {
  const key = caseKey(row)
  if (showQuiet.has(key)) showQuiet.delete(key)
  else showQuiet.add(key)
}

function stepSummary(row) {
  const total = (row.steps || []).length
  const roots = stepRootCount(row)
  if (roots >= total) return `共 ${total} 步`
  return `${roots} 个顶层步骤 · 共 ${total} 步明细`
}

// 失败那条路径自动展开：点开用例就看到挂在哪个关键字里，不用一层层扒。
function seedFailedSteps(row) {
  const walk = (nodes, trail) => {
    for (const node of nodes) {
      if (node.status === 'failed') {
        for (const idx of trail) expandedSteps.add(stepKey(row, idx))
      }
      if (node.children.length) walk(node.children, [...trail, node.idx])
    }
  }
  walk(stepTree(row), [])
}

function toggleTag(tag) {
  if (tagFilter.has(tag)) tagFilter.delete(tag)
  else tagFilter.add(tag)
}

function toggleGroup(key) {
  if (collapsedGroups.has(key)) collapsedGroups.delete(key)
  else collapsedGroups.add(key)
}

function toggleGroupMode() {
  groupByFile.value = !groupByFile.value
  collapsedGroups.clear()
}

function exportReport() {
  if (!run.value) return
  // 接口带 Content-Disposition: attachment，浏览器会直接下载，页面不会跳走
  window.location.href = api.testRunExportUrl(run.value.id)
}

function markShotBroken(path) {
  brokenShots.add(path)
}

function isOpen(row) {
  return opened.has(row.id || row.title)
}

function toggleCaseCard(row) {
  const key = row.id || row.title
  if (opened.has(key)) opened.delete(key)
  else {
    opened.add(key)
    if (row.steps?.length) seedFailedSteps(row)
  }
}

// 失败少的时候直接把错误摊开——否则用户只看到一行红，还得再点一下才知道为什么。
// 失败多的时候（比如整批挂）全部展开会把报告冲垮，留给用户自己点。
function autoOpenFailures(data) {
  const failed = (data.results || []).filter(row => ['failed', 'timedOut', 'interrupted', 'error'].includes(row.status))
  if (!failed.length || failed.length > 3) return
  for (const row of failed) {
    opened.add(row.id || row.title)
    if (row.steps?.length) seedFailedSteps(row)
  }
}

function artifactUrl(path) {
  return api.testRunArtifactUrl(run.value.id, path)
}

async function loadCases(refresh = false) {
  loading.value = true
  try {
    const { data } = await api.listTestCases(workspace.value, refresh)
    cases.value = data.cases || []
    framework.value = data.framework || ''
    note.value = data.note || ''
    // 刷新后保留仍然存在的勾选，别把用户挑好的清掉。
    const alive = new Set(cases.value.map(item => item.id))
    for (const id of [...selected]) if (!alive.has(id)) selected.delete(id)
    if (activeFolder.value && !folderRows.value.some(row => row.path === activeFolder.value)) {
      activeFolder.value = ''
    }
    // 一级目录默认展开：进页面就能看到 17 个模块，而不是只有一行「测试用例层」。
    if (!expandedDirs.size) {
      for (const row of folderRows.value) if (row.depth === 0) expandedDirs.add(row.path)
    }
    if (!history.value.length) await loadHistory()
  } catch (error) {
    cases.value = []
    framework.value = ''
    ElMessage.error(errorText(error))
  } finally {
    loading.value = false
  }
}

function reload() {
  loadCases(true)
  loadDriver()
}

async function loadHistory() {
  if (historyScope.value === 'workspace' && !workspace.value) return
  try {
    // 「全部」不传 workspace：后端按 if workspace 过滤，不传就是跨项目
    const scope = historyScope.value === 'all' ? undefined : workspace.value
    const { data } = await api.listTestRuns(scope, 20)
    history.value = data.runs || []
    // 只在「上一轮还没跑完」时自动接着看（刷新页面后要继续显示进度），
    // 不自动加载已结束的那一条：进页面默认看的是代码，不是上一版跑出来的旧报告。
    const latest = history.value[0]
    if (!run.value && latest && latest.status === 'running') await showRun(latest.id)
  } catch {
    history.value = []
  }
}

async function openRun(id) {
  if (!id) return
  historyOpen.value = false
  // 点运行记录是「我要看这一轮的结论」，不管当前停在哪个页签都切过去；
  // 点的是已经选中的那一条也一样（可能刚在代码页翻完脚本）。
  reportTab.value = 'report'
  tabPinned.value = true
  if (id === run.value?.id) return
  await showRun(id)
}

async function showRun(id) {
  try {
    const { data } = await api.getTestRun(id)
    run.value = withDiag(data)
    // 换了运行就重置筛选：上一批的标签往往不在下一批里，留着会把结果筛成空列表。
    statusFilter.value = 'all'
    tagFilter.clear()
    collapsedGroups.clear()
    diagDetail.clear()
    errorMore.clear()
    if (data.status === 'running') {
      schedulePoll()
    } else {
      clearTimeout(pollTimer)
      autoOpenFailures(data)
      // 执行刚结束时诊断往往才开跑：接力轮询，否则回来时只看到「正在诊断」不动。
      if (data.diagnoses?.state === 'running') {
        diagPolls = 0
        scheduleDiagPoll()
      }
    }
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 诊断结果按 results 下标对应（后端就是按下标存的）。行对象会参与排序和筛选，
// 数组位置随时会变，所以下标挂在行上，不能靠位置反推。
function withDiag(data) {
  if (!data) return data
  const byIndex = new Map()
  for (const item of data.diagnoses?.items || []) byIndex.set(item.index, item)
  // 只有「这一条还没出结果」才显示进行中，不能整页失败用例一起转圈。
  const pending = new Set(data.diagnoses?.pending || [])
  ;(data.results || []).forEach((row, index) => {
    row.diagIndex = index
    row.diag = byIndex.get(index) || null
    row.diagPending = pending.has(index)
  })
  return data
}

const diagRunning = computed(() => run.value?.diagnoses?.state === 'running')

const diagSummary = computed(() => {
  const state = run.value?.diagnoses
  if (!state || state.state === 'idle') return ''
  const done = (state.items || []).filter(item => item.status === 'done').length
  if (state.state === 'running') return `AI 正在诊断（已完成 ${done} 条）`
  if (state.state === 'failed') return 'AI 诊断中断'
  if (!done) return 'AI 诊断没得出结论'
  return `AI 诊断 ${done} 条`
})

function confidenceLabel(value) {
  return ({ high: '高', medium: '中', low: '低' })[value] || value
}

function scheduleDiagPoll() {
  clearTimeout(diagTimer)
  diagTimer = setTimeout(pollDiagOnce, DIAG_POLL_MS)
}

async function pollDiagOnce() {
  const current = run.value
  if (!current || current.diagnoses?.state !== 'running') return
  // 兜底：模型卡住时最多问 120 次（约 8 分钟），别让页面一直转。
  if (diagPolls >= DIAG_MAX_POLLS) return
  diagPolls += 1
  try {
    const { data } = await api.getTestRun(current.id)
    run.value = withDiag(data)
    if (data.diagnoses?.state === 'running') scheduleDiagPoll()
  } catch {
    // 网络抖一下不该让结论永远出不来，下一轮接着问。
    scheduleDiagPoll()
  }
}

async function rediagnose(row) {
  if (!run.value || diagBusy.value) return
  const index = row.diagIndex
  if (typeof index !== 'number') return
  diagBusy.value = true
  try {
    const { data } = await api.diagnoseTestRun(run.value.id, [index])
    run.value = withDiag({ ...run.value, diagnoses: data })
    diagPolls = 0
    scheduleDiagPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    diagBusy.value = false
  }
}

function schedulePoll() {
  clearTimeout(pollTimer)
  pollTimer = setTimeout(pollOnce, POLL_MS)
}

async function pollOnce() {
  if (!run.value || run.value.status !== 'running') return
  try {
    const { data } = await api.getTestRun(run.value.id)
    run.value = withDiag(data)
    syncHistory(data)
    if (data.status === 'running') {
      schedulePoll()
    } else {
      autoOpenFailures(data)
      // 跑完才把报告推到眼前：进来时默认看代码，只有「跑完了」这个事件才值得抢焦点。
      // 用户中途自己点过页签就不抢了（他正在读代码）。
      if (!tabPinned.value) reportTab.value = 'report'
      await loadHistory()
      if (data.failed) ElMessage.warning(`执行完成：${data.failed} 条失败`)
      else ElMessage.success(`执行完成：${data.passed} 条通过`)
      if (data.diagnoses?.state === 'running') {
        diagPolls = 0
        scheduleDiagPoll()
      }
    }
  } catch {
    // 网络抖一下不该把界面卡在「执行中」，下次轮询接着来。
    schedulePoll()
  }
}

async function execute() {
  if (!selected.size || activeRun.value || driverDownloading.value) return
  if (!(await ensureDriverReady())) return
  starting.value = true
  // 新一轮开始：页签锁定清零，跑完才会自动切回报告。
  tabPinned.value = false
  try {
    const { data } = await api.startTestRun({
      workspace: workspace.value,
      framework: framework.value,
      cases: [...selected],
      ...(driverChoice.value ? { driver_version: driverChoice.value } : {})
    })
    run.value = withDiag(data)
    opened.clear()
    await loadHistory()
    schedulePoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    starting.value = false
  }
}

// 调试执行：跑生成好的脚本，一步一停。和「执行所选用例」是两条独立的路，
// 所以不占用 activeRun——它自己那套状态在 RunDebug 页里维护。
async function debugExecute() {
  if (selected.size !== 1 || debugging.value || driverDownloading.value) return
  if (!(await ensureDriverReady())) return
  const caseId = [...selected][0]
  debugging.value = true
  try {
    const { data } = await api.startDebugRun({
      workspace: workspace.value,
      framework: framework.value,
      cases: [caseId],
      mode: 'pause',
      ...(driverChoice.value ? { driver_version: driverChoice.value } : {})
    })
    // 调试栏由后端用 --app 起（无壳窗口），不受弹窗拦截，也不用抢用户手势。
    // 失败不拦路：主界面照样跳过去，调试还能在整页里单步。
    api.openDockPanel(data.run_id, dockUrl(router, {
      run: data.run_id, workspace: workspace.value, caseId,
    })).catch(() => {})
    router.push({
      path: '/testrun/debug',
      query: { run: data.run_id, workspace: workspace.value, case: caseId },
    })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    debugging.value = false
  }
}

async function stopRun() {
  if (!run.value) return
  try {
    await api.stopTestRun(run.value.id)
    ElMessage.info('已请求停止，等当前这条用例收尾')
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

function errorText(error) {
  return error?.response?.data?.error || error?.message || '操作失败'
}
</script>

<style scoped>
.run-page { height: calc(100dvh - 132px); }
/* 当前项目 + Chrome/驱动版本对照：浅底胶囊条，和环境状态一起收成一行。
   比散落的裸文字更容易一眼扫完，也不会把标题区的三行字糊在一起。 */
.run-env-line {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
  padding: 4px 8px 4px 10px;
  border: 1px solid var(--line-soft);
  border-radius: 9px;
  background: var(--bg-card);
  font-size: 12px;
  line-height: 1.5;
  color: var(--muted);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .04);
}
.run-env-proj { display: inline-flex; align-items: baseline; gap: 5px; }
.run-env-k { font-size: 11px; color: var(--faint); }
.run-env-proj b { color: var(--ink); font-weight: 600; }
.run-env-sep { width: 1px; height: 12px; background: var(--line-soft); }
.run-env-pick { display: inline-flex; align-items: center; }
.run-env-act {
  border: 0;
  background: none;
  padding: 0 2px;
  color: var(--accent);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-decoration: none;
}
.run-env-act:hover { color: var(--accent-hover); }
.run-env-act:disabled { color: var(--muted); cursor: default; }
.run-env-act--primary {
  padding: 1px 8px;
  border: 1px solid var(--accent-line);
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent-ink);
  font-weight: 500;
}
.run-env-act--primary:hover { background: var(--accent-soft-hover); color: var(--accent-ink); }
.run-env-act--primary:disabled { border-color: var(--line-soft); background: var(--bg-sunken); }
.run-env-select { width: 188px; }
.run-env-select :deep(.el-select__wrapper) { min-height: 24px; font-size: 12px; }
.run-env-link { text-decoration: none; }
/* 从「生成脚本」跳过来时的定位条：说明勾了哪个文件，并给一个重扫的出口。
   找不到文件换成警告色——静默退化会让人以为是自己点错了。 */
.run-focus {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-card);
  background: var(--accent-soft);
  font-size: 12px;
  line-height: 1.5;
}
.run-focus.is-missing { border-color: var(--warn-line); background: var(--warn-soft); }
.run-focus-tag { flex: none; color: var(--accent); font-weight: 600; }
.run-focus.is-missing .run-focus-tag { color: var(--warn); }
.run-focus-text { min-width: 0; color: var(--ink-2); }
.run-focus-text b { color: var(--ink); font-weight: 600; }
.run-focus-act {
  flex: none;
  margin-left: auto;
  border: 0;
  background: none;
  padding: 0 2px;
  color: var(--accent);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.run-focus-act.is-quiet { margin-left: 0; color: var(--muted); }
.run-focus-act:disabled { color: var(--muted); cursor: default; }

.run-shell {
  flex: 1;
  min-height: 0;
  display: grid;
  /* 两行：上面三栏工作区，下面是卡片内操作条（具体布局在文件末尾的方案 A 规则中重整） */
  grid-template-columns: 186px 256px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr) auto;
  background: var(--bg-card);
  border: 1px solid var(--line-card-soft);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-shell);
  overflow: hidden;
}

/* ---------- 目录列 ---------- */
.run-dirs {
  grid-column: 1;
  grid-row: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--line-soft);
}
.run-col-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 10px;
  border-bottom: 1px solid var(--line-faint);
  font-size: 11.5px;
  color: var(--muted);
}
.run-col-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-col-count { margin-left: auto; font-variant-numeric: tabular-nums; color: var(--faint); }
/* 目录栏用比卡片略深的底色：三栏的分工靠面差就分开了，不靠重分隔线。 */
.run-dirs {
  background: var(--bg-sunken);
}
.run-dirs-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 6px 6px 10px;
}
.run-dirs-body::-webkit-scrollbar { width: 8px; }
.run-dirs-body::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }

.run-tree-empty { padding: 18px 10px; font-size: 12px; line-height: 1.7; color: var(--muted); }
.run-tree-tip { margin-top: 8px; padding: 0 6px; font-size: 11px; line-height: 1.6; color: var(--faint); }

.dir-caret {
  flex: none;
  width: 12px;
  height: 18px;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-size: 11px;
  line-height: 18px;
  color: var(--faint);
  cursor: pointer;
  transition: transform .14s ease;
}
.dir-caret.is-open { transform: rotate(90deg); }
.dir-caret.is-blank { cursor: default; }

.dir-row {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 27px;
  padding: 1px 4px;
  border-radius: 7px;
}
.dir-row:hover { background: var(--bg-hover); }
.dir-row.is-active { background: var(--accent-soft); }
.dir-row.is-dim { opacity: .5; }
.dir-row.is-root { width: 100%; border: 0; background: none; font: inherit; cursor: pointer; text-align: left; }
.dir-row.is-root.is-active { background: var(--accent-soft); }

.dir-label {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1;
  padding: 2px 0;
  border: 0;
  background: none;
  font: inherit;
  text-align: left;
  cursor: pointer;
  color: inherit;
}
.dir-name {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dir-row.is-active .dir-name { color: var(--accent-ink); font-weight: 600; }
.dir-count {
  flex: none;
  font-size: 10.5px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}
/* 目录行上的「生成」标：比文件行那颗更矮一档。
   目录行只有 27px，20px 高的 chip 会把文字顶得上下不齐。 */
.dir-gen {
  flex: none;
  height: 15px;
  padding: 0 4px;
  border-radius: 4px;
  font-size: 10px;
}
/* 「只看生成」开关：常态是安静的描边小片，选中才亮起琥珀色。
   和旁边的「全选」文字按钮并排，所以高度也对齐到 20px。 */
.gen-only {
  flex: none;
  height: 20px;
  padding: 0 7px;
  border: 1px solid var(--line-soft);
  border-radius: 5px;
  background: none;
  color: var(--muted);
  font: inherit;
  font-size: 10.5px;
  line-height: 1;
  cursor: pointer;
  transition: background .14s ease, color .14s ease, border-color .14s ease;
}
.gen-only:hover { color: var(--warn); border-color: var(--warn-line); }
.gen-only.is-on { background: var(--warn-soft); border-color: var(--warn-line); color: var(--warn); }

/* ---------- 文件列 ---------- */
.run-files {
  grid-column: 2;
  grid-row: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--line-soft);
}
.run-files-head { flex: none; padding: 10px 10px 8px; border-bottom: 1px solid var(--line-faint); }
.run-files-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 6px 6px 10px;
}
.run-files-body::-webkit-scrollbar { width: 8px; }
.run-files-body::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }

.file-group + .file-group { margin-top: 1px; }
.file-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  padding: 2px 6px;
  border-radius: 7px;
}
.file-row:hover { background: var(--bg-hover); }
.file-row.is-open { background: var(--bg-sunken); }
/* 刚生成的那一份：左侧一条实色竖条 + 淡底，扫一眼就知道该看哪一行。 */
.file-group.is-focus .file-row {
  background: var(--accent-soft);
  box-shadow: inset 2px 0 0 var(--accent);
}
.file-label {
  display: flex;
  align-items: center;
  gap: 3px;
  min-width: 0;
  flex: 1;
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  text-align: left;
  cursor: pointer;
  color: inherit;
}
.file-name {
  min-width: 0;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 文件名 + （单用例时才有的）用例名，竖着排；两者都要能截断。 */
.file-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1;
  min-width: 0;
}
.file-text .file-name { width: 100%; }
.file-sub {
  width: 100%;
  font-size: 11px;
  line-height: 1.35;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 压平的文件行：用例数恒为 1，显示出来只是噪音。 */
.file-row.is-flat .file-count { display: none; }
.file-row.is-flat .file-tail { width: 18px; }
.file-gen { flex: none; font-size: 10px; padding: 0 4px; }
.file-count {
  flex: none;
  min-width: 14px;
  text-align: right;
  font-size: 10.5px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}
/* 用例数和 </> 叠在同一个 26px 格子里：hover（或正在看这个文件）时让位给图标。
   这样左栏宽度不变，文件名不会被再挤掉一截。 */
.file-tail {
  position: relative;
  flex: none;
  width: 26px;
  height: 18px;
}
.file-tail .file-count {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  transition: opacity .12s;
}
.file-code {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 4px;
  background: none;
  color: var(--muted);
  font: 600 9px/1 var(--mono);
  letter-spacing: -.02em;
  opacity: 0;
  cursor: pointer;
  transition: opacity .12s;
}
.file-row:hover .file-code { opacity: 1; }
.file-row:hover .file-count { opacity: 0; }
.file-tail.is-on .file-code {
  opacity: 1;
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent-ink);
}
.file-tail.is-on .file-count { opacity: 0; }
.file-code:hover { border-color: var(--line-field-hover); background: var(--bg-raised); color: var(--ink); }
.tree-caret {
  flex: none;
  width: 9px;
  font-size: 11px;
  color: var(--faint);
  transition: transform .14s ease;
}
.tree-caret.is-open { transform: rotate(90deg); }

.case-list { padding: 2px 4px 4px 24px; }
.case-row {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 4px 5px;
  border-radius: 6px;
  cursor: pointer;
}
.case-row:hover { background: var(--bg-hover); }
.case-row.is-picked { background: var(--accent-soft); }
.case-main { display: flex; flex-direction: column; gap: 1px; min-width: 0; flex: 1; }
.case-title { font-size: 12px; line-height: 1.45; color: var(--ink-2); word-break: break-word; }
.case-row.is-picked .case-title { color: var(--ink); }
.case-meta {
  font-size: 10.5px;
  color: var(--faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.case-gen { flex: none; }

/* ---------- 底部操作条 ---------- */
.run-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
  padding: 9px 12px;
  border: 1px solid var(--line-soft);
  border-radius: 11px;
  background: var(--bg-card);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .04);
}
.run-picked { font-size: 12px; color: var(--muted); }
.run-picked b { color: var(--ink-2); font-weight: 600; font-variant-numeric: tabular-nums; }
.run-foot-spacer { flex: 1; }

/* ---------- 运行记录（两列通铺在底部） ---------- */
.run-hist {
  grid-column: 1 / 3;
  grid-row: 2;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-top: 1px solid var(--line-soft);
  border-right: 1px solid var(--line-soft);
}
.run-hist-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 10px;
}
.run-hist-toggle {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-size: 12px;
  color: var(--ink-2);
  cursor: pointer;
}
.run-hist-count { font-size: 10.5px; color: var(--faint); font-variant-numeric: tabular-nums; }
/* 工作区范围切换：两个胶囊按钮比拼一个下拉省地方，一眼看到当前在看哪个范围 */
.run-hist-scope {
  padding: 1px 7px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: none;
  font: inherit;
  font-size: 10.5px;
  color: var(--faint);
  cursor: pointer;
}
.run-hist-scope.is-on {
  background: var(--accent-soft);
  border-color: var(--accent-line);
  color: var(--accent);
}
.run-hist-refresh {
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-size: 10.5px;
  color: var(--faint);
  cursor: pointer;
}
.run-hist-refresh:hover { color: var(--accent); text-decoration: underline; }
.run-hist-body {
  flex: 1;
  min-height: 0;
  max-height: 186px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 6px 6px;
}
.run-hist-body::-webkit-scrollbar { width: 8px; }
.run-hist-body::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }
.run-hist-empty { padding: 10px 8px 12px; font-size: 11.5px; line-height: 1.6; color: var(--muted); }
.run-hist-row {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 5px 6px;
  border: 0;
  border-radius: 6px;
  background: none;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.run-hist-row:hover { background: var(--bg-sunken); }
.run-hist-row.is-active { background: var(--accent-soft); }
.run-hist-time {
  flex: none;
  font-size: 11.5px;
  color: var(--ink-2);
  font-variant-numeric: tabular-nums;
}
.run-hist-ws {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 10.5px;
  color: var(--muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-hist-nums {
  display: flex;
  flex: none;
  gap: 8px;
  margin-left: auto;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.run-hist-nums .is-ok { color: var(--ok); }
.run-hist-nums .is-bad { color: var(--danger); }
.run-hist-nums .is-zero { color: var(--faint); }
.run-hist-cost {
  flex: none;
  width: 44px;
  text-align: right;
  font-size: 11px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}

/* ---------- 右侧报告 ---------- */
/* 右侧是「阅读面」：代码/报告本身带深色画布，这块底色再浅一档、和左两栏拉开，
   页签条放在浅底上，不像浮在深色代码上的补丁。 */
.run-report {
  grid-column: 3;
  grid-row: 1 / 3;
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 12px 16px 16px;
  overflow-y: auto;
  background: var(--bg-stage);
}
.run-report::-webkit-scrollbar { width: 8px; }
.run-report::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }

.run-empty { margin: auto; max-width: 360px; text-align: center; color: var(--muted); font-size: 12.5px; line-height: 1.7; }
.run-empty-title { font-size: 14px; color: var(--ink-2); margin-bottom: 6px; }

.run-bar { display: flex; align-items: center; gap: 8px; flex: none; }
/* 报告 / 代码 两个页签。做成紧凑 segmented，而不是 Element 的 radio-group：
   这里只要「当前在哪个视图」这一个信息，radio 的圆点在这种密度下太吵。 */
.run-tabs {
  display: flex;
  flex: none;
  gap: 2px;
  padding: 2px;
  border-radius: 7px;
  background: var(--bg-sunken);
}
.run-tab {
  padding: 2px 10px;
  border: 0;
  border-radius: 5px;
  background: none;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  line-height: 1.5;
  cursor: pointer;
}
.run-tab:hover { color: var(--ink-2); }
.run-tab.is-on {
  background: var(--bg-raised);
  color: var(--ink);
  box-shadow: 0 1px 2px rgba(0, 0, 0, .16);
}
.run-stamp { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.run-cost { font-size: 11.5px; color: var(--faint); font-variant-numeric: tabular-nums; }
.run-bar-spacer { flex: 1; }

.run-progress { flex: none; margin-top: 10px; }
.run-progress-text {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--ink-2);
}
.run-progress-count { color: var(--faint); font-variant-numeric: tabular-nums; }
.run-progress-bar {
  margin-top: 6px;
  height: 3px;
  border-radius: 2px;
  background: var(--bg-sunken);
  overflow: hidden;
}
.run-progress-bar span {
  display: block;
  height: 100%;
  border-radius: 2px;
  background: var(--accent);
  transition: width .3s ease;
}

.run-metrics {
  flex: none;
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin: 12px 0;
}
.run-metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 11px;
  border-radius: 10px;
  background: var(--bg-sunken);
}
.run-metric-label { font-size: 11.5px; color: var(--muted); }
.run-metric-value { font-size: 19px; line-height: 1.3; color: var(--ink); font-variant-numeric: tabular-nums; }
.run-metric-value.is-ok { color: var(--ok); }
.run-metric-value.is-bad { color: var(--danger); }
.run-metric-value.is-warn { color: var(--warn); }

/* 环境一行：压在统计卡上方，字号刻意比正文小一档，不跟结果抢注意力 */
.run-env {
  flex: none;
  margin-top: 10px;
  padding: 6px 10px;
  border-radius: 7px;
  background: var(--bg-sunken);
  color: var(--ink-2);
  font-size: 11.5px;
  line-height: 1.6;
  word-break: break-all;
}

/* 结果过大的兜底提示：说明报告里少了什么，别让人以为步骤凭空没了 */
.run-env-note {
  flex: none;
  margin-top: -4px;
  padding: 0 10px;
  font-size: 11px;
  color: var(--warn);
  line-height: 1.6;
}

/* 筛选条：一排按钮而不是下拉，常用项一次点中 */
.run-filters { flex: none; display: flex; align-items: center; gap: 6px; margin-bottom: 8px; }
.run-filter {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px;
  border: 1px solid var(--line-ctl);
  border-radius: 7px;
  background: var(--bg-card);
  color: var(--ink-2);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color .14s ease, color .14s ease, background .14s ease;
}
.run-filter:hover { border-color: var(--accent); color: var(--accent); }
.run-filter.is-active { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.run-filter-count { font-size: 10.5px; color: var(--faint); font-variant-numeric: tabular-nums; }
.run-filter.is-active .run-filter-count { color: var(--accent); }
.run-filter-spacer { flex: 1; }

.run-tagbar { flex: none; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.run-tagbar-label { font-size: 11px; color: var(--faint); }
.run-tag {
  height: 21px;
  padding: 0 8px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: none;
  color: var(--muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.run-tag:hover { border-color: var(--accent); color: var(--accent); }
.run-tag.is-active { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.run-tag.is-clear { border-style: dashed; }

/* 文件分组头：一行承担「哪个文件、几条、几条失败」，点一下收起 */
.run-group-head {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  margin-top: 6px;
  padding: 4px 2px;
  border: 0;
  background: none;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  text-align: left;
}
.run-group-head:hover { color: var(--ink-2); }
.run-group-caret {
  flex: none;
  width: 10px;
  font-size: 11px;
  color: var(--faint);
  transition: transform .14s ease;
}
.run-group-caret.is-open { transform: rotate(90deg); }
.run-group-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, Consolas, monospace;
}
.run-group-count { flex: none; font-size: 10.5px; color: var(--faint); font-variant-numeric: tabular-nums; }
.run-group-bad { flex: none; font-size: 10.5px; color: var(--danger); }

/* 步骤树：缩进表达层级，耗时分列右对齐。没有额外着色——
   耗时本来就写在行尾，超时失败那一步也已经整行标红，再加一层颜色只会互相干扰。 */
.run-steps {
  margin-top: 10px;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  overflow: hidden;
  /* 失败卡片整块是淡红底，步骤区要铺自己的底色：
     否则每一行都泡在红里，缩进层级就看不出来了。 */
  background: var(--bg-card);
  /* 一条用例可能有上百步：限高让卡片保持可读，靠内部滚动看剩下的 */
  max-height: 340px;
  overflow-y: auto;
}
.run-steps-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 6px 10px;
  background: var(--bg-sunken);
  font-size: 11.5px;
  color: var(--ink-2);
}
.run-steps-hint { font-size: 10.5px; color: var(--faint); }
.run-steps-fold {
  flex: none;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-size: 10.5px;
  color: var(--accent);
  cursor: pointer;
}
.run-steps-fold:first-of-type { margin-left: auto; }
.run-steps-fold + .run-steps-fold { margin-left: 10px; }
.run-steps-fold:hover { text-decoration: underline; }
/* 折叠三角：没有子步骤的位置留空占位，同层标题才对齐；缩进靠 marginLeft 跟着层级走 */
.run-step-caret {
  flex: none;
  width: 11px;
  text-align: center;
  color: var(--faint);
  cursor: pointer;
  user-select: none;
  transition: transform 0.12s ease;
}
.run-step-caret.is-open { transform: rotate(90deg); }
.run-step {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 3px 10px;
  border-top: 1px solid var(--line-soft);
  font-family: ui-monospace, Consolas, monospace;
  font-size: 11px;
  color: var(--ink-2);
}
.run-step.is-bad { background: var(--danger-soft); color: var(--danger); }
/* Browser launch / fixture 这类框架内部步骤淡化掉：
   真正关心的「点了哪个元素、等哪个断言」才需要跳出来。 */
.run-step.is-quiet { color: var(--faint); }
.run-step-title { flex: 0 1 auto; min-width: 0; word-break: break-word; }
/* 库名紧跟步骤名（靠左），耗时单独靠右：两个都挤到右边会读成一句话 */
.run-step-cat { flex: none; margin-right: auto; font-size: 10px; color: var(--faint); }
.run-step-cost { flex: none; margin-left: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.run-where { font-family: ui-monospace, Consolas, monospace; color: var(--accent); word-break: break-all; }

.run-error {
  flex: none;
  margin-bottom: 10px;
  padding: 9px 11px;
  border-radius: 9px;
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.run-results { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 6px; }
.run-empty-line { padding: 18px 4px; font-size: 12.5px; color: var(--muted); }

.run-case {
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 8px 11px 7px;
}
.run-case.is-failed, .run-case.is-timedOut, .run-case.is-interrupted, .run-case.is-error {
  background: var(--danger-soft);
  border-color: var(--danger-line);
}
.run-case-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.run-dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--faint); }
.run-dot.is-passed { background: var(--ok); }
.run-dot.is-failed, .run-dot.is-timedOut, .run-dot.is-interrupted, .run-dot.is-error { background: var(--danger); }
.run-dot.is-skipped { background: var(--faint); }
.run-dot.is-flaky { background: var(--warn); }
.run-dot.is-running { background: var(--accent); }
.run-case-title {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-retry { flex: none; font-size: 11px; color: var(--warn); }
/* 步骤数：告诉用户这一条点开有执行树可看（跑过的都存了） */
.run-step-count { flex: none; font-size: 11px; color: var(--faint); }
.run-case-cost { flex: none; font-size: 11px; color: var(--faint); font-variant-numeric: tabular-nums; }
.run-case-file {
  margin: 2px 0 0 16px;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-case-preview {
  margin: 3px 0 0 16px;
  font-size: 11.5px;
  color: var(--danger);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.run-case-body { margin: 8px 0 0 16px; }
.run-hint { font-size: 11.5px; color: var(--muted); }
.run-hint.is-warn { color: var(--warn); margin-bottom: 6px; }
.run-case-error {
  margin: 0;
  padding: 8px 10px;
  max-height: 220px;
  overflow: auto;
  border-radius: 8px;
  background: var(--bg-sunken);
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--ink-2);
  white-space: pre-wrap;
  word-break: break-word;
}
/* ---- AI 诊断 ---- */
/* 结论区刻意比错误块更「安静」：错误原文才是事实，AI 的话是推断，视觉上不能抢。
   默认只铺三样——结论、一条改法、失败截图；依据和推理收进「展开详情」。 */
.run-diag-chip {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 10.5px;
  white-space: nowrap;
}
.run-diag {
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line-soft);
  border-left: 2px solid var(--accent);
  border-radius: 8px;
  background: var(--bg-sunken);
}
.run-diag.is-skipped,
.run-diag.is-failed { border-left-color: var(--warn); }
.run-diag-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.run-diag-badge {
  flex: none;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--accent);
}
.run-diag-cat {
  flex: none;
  padding: 0 6px;
  border-radius: 999px;
  border: 1px solid var(--line-soft);
  background: var(--bg-card);
  font-size: 10.5px;
  color: var(--ink-2);
}
.run-diag-spacer { margin-left: auto; }
.run-diag-again,
.run-diag-idle {
  flex: none;
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid var(--line-soft);
  background: var(--bg-card);
  color: var(--muted);
  font-size: 11px;
  cursor: pointer;
}
.run-diag-again:hover:not(:disabled),
.run-diag-idle:hover:not(:disabled) { border-color: var(--accent-line); color: var(--accent); }
.run-diag-again:disabled,
.run-diag-idle:disabled { color: var(--faint); cursor: default; }
.run-diag-idle { margin-top: 8px; display: inline-flex; align-items: center; gap: 5px; }
.run-diag-idle-icon { color: var(--accent); font-size: 11px; }
.run-diag-wait { margin-top: 8px; font-size: 11.5px; color: var(--muted); }

/* 结论 + 截图并排：截图放右边，正文不被压成窄条；
   窄屏（<980px）时自动堆叠，图在结论下面。 */
.run-diag-main { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-start; margin-top: 5px; }
.run-diag-main-text { flex: 1 1 300px; min-width: 300px; }
.run-diag-shots { flex: 0 0 auto; display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.run-diag-shot {
  display: block;
  width: 120px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  overflow: hidden;
  background: var(--bg-card);
  line-height: 0;
}
.run-diag-shot img { display: block; width: 100%; height: auto; }
.run-diag-shot:hover { border-color: var(--accent-line); }
.run-diag-shot-more { font-size: 10.5px; color: var(--faint); }
.run-diag-reason {
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.55;
}
.run-diag-detail {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--ink-2);
  line-height: 1.7;
  white-space: pre-wrap;
}
.run-diag-fold {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--muted);
  font-size: 10.5px;
  cursor: pointer;
}
.run-diag-fold:hover { color: var(--accent); }
.run-diag-fold .run-err-caret { font-size: 11px; }
.run-diag-fold-hint { color: var(--faint); }
.run-diag-more { margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--line-faint); }
.run-diag-sec { display: block; margin: 8px 0 2px; font-size: 10.5px; color: var(--faint); }
.run-diag-ev { margin-top: 2px; }
.run-diag-ev-row {
  margin-top: 2px;
  padding-left: 8px;
  border-left: 1px solid var(--line-soft);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--muted);
  line-height: 1.6;
  word-break: break-word;
}
.run-diag-fixes { display: flex; flex-direction: column; gap: 7px; }
.run-diag-fix {
  margin-top: 4px;
  padding: 6px 8px;
  border-radius: 7px;
  background: var(--bg-card);
  border: 1px solid var(--line-soft);
}
.run-diag-fix-head { display: flex; align-items: baseline; gap: 7px; flex-wrap: wrap; }
.run-diag-fix-label { font-size: 11.5px; font-weight: 600; color: var(--ink-2); }
.run-diag-fix-where { font-size: 10.5px; color: var(--faint); font-family: var(--mono); }
.run-diag-fix-advice { margin: 3px 0 0; font-size: 11.5px; color: var(--muted); line-height: 1.65; }
.run-diag-code {
  margin-top: 3px;
  padding: 3px 7px;
  border-radius: 5px;
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.run-diag-code.is-before { background: var(--danger-soft); color: var(--ink-2); }
.run-diag-code.is-after { background: var(--ok-soft); color: var(--ink-2); }
.run-diag-sign { margin-right: 7px; font-weight: 600; color: var(--danger); }
.run-diag-code.is-after .run-diag-sign { color: var(--ok); }
.run-diag-meta { margin-top: 7px; display: flex; gap: 12px; flex-wrap: wrap; font-size: 10.5px; color: var(--faint); }
.run-diag-note { margin-top: 6px; font-size: 10.5px; color: var(--warn); }

/* 错误原文的「其他失败」折叠：后置连带失败、Playwright 的 Call log 都收在这里 */
.run-err-more { margin-top: 4px; }
.run-err-more-head {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--muted);
  font-size: 10.5px;
  cursor: pointer;
}
.run-err-more-head:hover { color: var(--accent); }
.run-err-caret {
  display: inline-block;
  font-size: 12px;
  line-height: 1;
  transition: transform .12s ease;
}
.run-err-more.is-open .run-err-caret,
.run-diag-fold.is-open .run-err-caret { transform: rotate(90deg); }
.run-err-more-body {
  margin: 4px 0 0;
  padding: 7px 9px;
  max-height: 200px;
  overflow: auto;
  border-radius: 6px;
  background: var(--bg-sunken);
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.6;
  color: var(--muted);
  white-space: pre-wrap;
  word-break: break-word;
}
@media (max-width: 980px) {
  .run-diag-main { flex-direction: column; }
  .run-diag-shots { width: 100%; }
}
.run-shots { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.run-shot {
  display: block;
  width: 168px;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  overflow: hidden;
  background: var(--bg-sunken);
}
.run-shot img { display: block; width: 100%; height: auto; }
.run-shot.is-missing {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 64px;
  border-style: dashed;
  font-size: 11.5px;
  color: var(--faint);
}
.run-artifacts { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 8px; }

@media (max-width: 1240px) {
  .run-shell { grid-template-columns: 164px 226px minmax(0, 1fr); }
  .run-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
/* ==================== 执行测试 · 方案 A 排版重整 ====================
   保留三栏工作流，只重新分配空间：
   · 页头环境收成右侧摘要 + popover，不再多占一整行
   · 目录 216 / 文件 312 / 报告自适应；行高和留白同步放大
   · 运行记录从左栏底部入口打开抽屉
   · 指标五卡合一、筛选与标签合并一行、底部操作条并入主卡片 */
.run-page {
  height: calc(100dvh - 112px);
  /* 不设 min-height：窗口很矮（或高倍缩放）时宁可工作区变矮、内部滚动，
     也必须让卡片内的执行按钮始终留在视口里。 */
  min-height: 0;
}
.run-page .list-head {
  align-items: center;
  gap: 20px;
  padding-bottom: 14px;
}
.run-head-actions { gap: 8px; }

/* ---------- 页头环境摘要 ---------- */
.run-env-pill {
  max-width: 360px;
  height: 36px;
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  white-space: nowrap;
  cursor: pointer;
  box-shadow: 0 1px 2px rgba(16, 24, 40, .05);
  transition: border-color .14s ease, background .14s ease;
}
.run-env-pill:hover { border-color: var(--line-field-hover); background: var(--bg-raised); }
.run-env-pill:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.run-env-pill-k { color: var(--faint); }
.run-env-pill-proj {
  max-width: 92px;
  color: var(--ink-2);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
}
.run-env-pill-sep { width: 1px; height: 14px; background: var(--line-soft); }
.run-env-pill-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-soft);
}
.run-env-pill.is-warn .run-env-pill-dot { background: var(--warn); box-shadow: 0 0 0 3px var(--warn-soft); }
.run-env-pill-main { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.run-env-pill svg { color: var(--faint); }

.run-env-panel { display: flex; flex-direction: column; gap: 10px; padding: 14px; color: var(--ink-2); }
.run-env-panel-head { display: flex; align-items: center; justify-content: space-between; color: var(--ink); font-size: 12px; font-weight: 600; }
.run-env-panel-note { color: var(--faint); font-size: 10.5px; font-weight: 400; }
.run-env-panel-proj { display: flex; align-items: baseline; gap: 7px; min-width: 0; font-size: 12px; }
.run-env-panel-proj b { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ink); font-weight: 600; }
.run-env-panel-status { display: flex; flex-wrap: wrap; gap: 6px; }
.run-env-panel-pick { display: flex; flex-direction: column; gap: 5px; }
.run-env-panel-pick .run-env-select { width: 100%; }
.run-env-panel-pick :deep(.el-select__wrapper) { min-height: 30px; font-size: 12px; }
.run-env-panel-actions { display: flex; align-items: center; gap: 12px; padding-top: 2px; }
:global(.run-env-popover.el-popper) {
  padding: 0 !important;
  border: 1px solid var(--line-card-soft) !important;
  border-radius: 12px !important;
  background: var(--bg-raised) !important;
  box-shadow: var(--shadow-dialog) !important;
  overflow: hidden;
}
:global(.run-env-popover .el-popper__arrow::before) {
  border-color: var(--line-card-soft) !important;
  background: var(--bg-raised) !important;
}

/* ---------- 三栏 + 卡片内操作条 ---------- */
.run-shell {
  position: relative;
  display: grid;
  grid-template-columns: 216px 312px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr) auto;
}
.run-dirs { grid-column: 1; grid-row: 1; }
.run-files { grid-column: 2; grid-row: 1; }
.run-report { grid-column: 3; grid-row: 1; padding: 0 18px 16px; }
.run-foot {
  grid-column: 1 / 4;
  grid-row: 2;
  height: 52px;
  margin: 0;
  padding: 0 16px;
  border: 0;
  border-top: 1px solid var(--line-soft);
  border-radius: 0;
  background: var(--bg-card);
  box-shadow: none;
}
.run-foot .run-picked { font-size: 11.5px; }
.run-foot .run-picked b { color: var(--accent-ink); font-size: 15px; }
.run-foot :deep(.el-button) { height: 34px; padding: 0 13px; border-radius: 9px; font-size: 12px; }

/* ---------- 目录列 ---------- */
.run-col-head { height: 40px; padding: 0 12px; }
.run-dirs-body { padding: 8px 8px 4px; }
.dir-row { min-height: 33px; margin-bottom: 2px; padding: 0 7px; gap: 6px; border-radius: 8px; }
.dir-row.is-root { padding: 0 8px; }
.dir-row.is-active,
.dir-row.is-root.is-active { box-shadow: inset 2px 0 0 var(--accent); }
.dir-row.is-active .dir-name { color: var(--ink); }
.dir-gen { height: 18px; padding: 0 5px; font-size: 9.5px; }
.run-hist-entry {
  flex: none;
  height: 40px;
  padding: 0 10px;
  display: flex;
  align-items: center;
  gap: 5px;
  border: 0;
  border-top: 1px solid var(--line-soft);
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
  transition: background .14s ease, color .14s ease;
}
.run-hist-entry:hover { background: var(--bg-hover); color: var(--ink-2); }
.run-hist-entry:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.run-hist-entry-icon { flex: none; color: var(--faint); }
.run-hist-entry-label { flex: none; color: var(--ink-2); font-weight: 550; white-space: nowrap; }
.run-hist-entry-count { flex: none;
  min-width: 18px;
  height: 18px;
  padding: 0 4px;
  border-radius: 5px;
  display: inline-grid;
  place-items: center;
  background: var(--chip-bg);
  color: var(--chip-ink);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}
.run-hist-entry-hint {
  flex: 1;
  margin-left: auto;
  min-width: 0;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--faint);
  font-size: 10.5px;
}
.run-hist-entry-arrow { flex: none; color: var(--faint); font-size: 14px; line-height: 1; }

/* ---------- 文件列 ---------- */
.run-files-head { padding: 12px 12px 8px; border-bottom: 0; }
.run-files-head :deep(.el-input__wrapper) { min-height: 34px; border-radius: 9px; }
.run-files .run-col-head { height: 34px; padding: 0 12px 7px; border-bottom: 1px solid var(--line-faint); }
.run-files-body { padding: 2px 6px 8px; }
.file-row {
  min-height: 38px;
  padding: 2px 8px;
  gap: 7px;
  border-bottom: 1px solid var(--line-faint);
  border-radius: 0;
}
.file-group:last-child > .file-row { border-bottom: 0; }
.file-row:hover,
.file-row.is-open,
.file-group.is-focus .file-row { border-radius: 8px; }
.file-name { font-size: 11.5px; }
.case-list { padding: 3px 4px 6px 24px; }
.case-row { padding: 6px 6px; gap: 7px; border-radius: 8px; }

/* ---------- 运行记录抽屉 ---------- */
.run-hist-mask {
  position: absolute;
  inset: 0 0 52px 0;
  z-index: 7;
  background: var(--scrim);
  backdrop-filter: blur(1px);
}
.run-hist-drawer {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 52px;
  z-index: 8;
  width: min(420px, calc(100% - 48px));
  display: flex;
  flex-direction: column;
  background: var(--bg-raised);
  border-right: 1px solid var(--line-card-soft);
  box-shadow: var(--shadow-dialog);
}
.run-hist-drawer-head {
  flex: none;
  height: 52px;
  padding: 0 12px 0 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--line-soft);
}
.run-hist-drawer-title { display: flex; align-items: center; gap: 7px; color: var(--ink); font-size: 13px; font-weight: 600; }
.run-hist-drawer-title svg { color: var(--faint); }
.run-hist-drawer-count {
  min-width: 20px;
  height: 18px;
  padding: 0 5px;
  border-radius: 5px;
  display: inline-grid;
  place-items: center;
  background: var(--chip-bg);
  color: var(--chip-ink);
  font-size: 10px;
  font-weight: 500;
}
.run-hist-close {
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
}
.run-hist-close:hover { background: var(--bg-hover); color: var(--ink); }
.run-hist-drawer-tools { flex: none; display: flex; align-items: center; gap: 8px; padding: 10px 12px 6px; }
.run-hist-scopes { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--line-soft); border-radius: 8px; background: var(--bg-sunken); }
.run-hist-drawer-tools .run-hist-scope { height: 24px; padding: 0 9px; border-radius: 6px; }
.run-hist-drawer-tools .run-hist-scope.is-on { border-color: transparent; background: var(--accent-soft); box-shadow: inset 0 0 0 1px var(--accent-line); color: var(--accent-ink); }
.run-hist-drawer-tools .run-hist-refresh { margin-left: auto; padding: 4px 7px; border-radius: 6px; color: var(--muted); }
.run-hist-drawer-tools .run-hist-refresh:hover { background: var(--bg-hover); color: var(--accent-ink); text-decoration: none; }
.run-hist-drawer .run-hist-body { flex: 1; min-height: 0; max-height: none; padding: 4px 8px 10px; }
.run-hist-drawer .run-hist-row { padding: 8px 8px; gap: 8px; border-radius: 8px; }
.run-hist-drawer .run-hist-time { font-size: 12px; }
.run-hist-drawer .run-hist-cost { width: 52px; font-size: 11.5px; }
.run-hist-drawer .run-hist-empty { padding: 20px 10px; font-size: 12px; }

/* ---------- 报告区 ---------- */
.run-bar {
  position: sticky;
  top: 0;
  z-index: 5;
  height: 52px;
  margin: 0 -18px 10px;
  padding: 0 18px;
  gap: 12px;
  border-bottom: 1px solid var(--line-soft);
  background: var(--bg-stage);
}
.run-tabs { height: 100%; gap: 18px; padding: 0; border-radius: 0; background: none; }
.run-tab {
  position: relative;
  height: 100%;
  padding: 0;
  display: inline-flex;
  align-items: center;
  border-radius: 0;
  background: none;
  font-size: 12px;
}
.run-tab.is-on { background: none; box-shadow: none; color: var(--ink); font-weight: 600; }
.run-tab.is-on::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--accent);
}
.run-bar-sep { flex: none; width: 1px; height: 18px; background: var(--line-soft); }
.run-stamp { font-size: 11.5px; }
.run-cost { font-size: 11px; }
.run-bar :deep(.el-button) { height: 30px; border-radius: 8px; font-size: 11.5px; }
.run-progress { margin: 0 0 10px; }
.run-env { margin: 0 0 8px; padding: 5px 10px; font-size: 11px; line-height: 1.5; color: var(--muted); }
.run-env-note { margin: -3px 0 8px; }

.run-metrics {
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 0;
  min-height: 48px;
  margin: 0 0 10px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
  overflow: hidden;
}
.run-metric {
  flex-direction: row;
  align-items: baseline;
  justify-content: center;
  gap: 8px;
  padding: 0 12px;
  border-radius: 0;
  background: transparent;
}
.run-metric + .run-metric { border-left: 1px solid var(--line-faint); }
.run-metric-label { font-size: 11px; }
.run-metric-value { font-size: 16px; line-height: 1; font-weight: 650; }

.run-toolbar {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  row-gap: 6px;
  margin: 0 0 10px;
}
.run-filters {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 30px;
  padding: 2px;
  margin: 0;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  background: color-mix(in srgb, var(--bg-card) 58%, transparent);
  flex: none;
}
.run-filter {
  height: 24px;
  padding: 0 9px;
  gap: 4px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 10.5px;
}
.run-filter:hover { border-color: transparent; background: var(--bg-hover); color: var(--ink-2); }
.run-filter.is-active {
  border: 0;
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-ink);
}
.run-filter-count { font-size: 10px; }
.run-filter.is-active .run-filter-count { color: var(--accent-ink); opacity: .78; }
.run-tagbar {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 5px;
  height: 30px;
  min-width: 0;
  margin: 0;
  overflow: hidden;
}
.run-tagbar-label { margin-left: 4px; font-size: 10.5px; }
.run-tag { height: 23px; padding: 0 7px; font-size: 10.5px; }
.run-toolbar-spacer { flex: 1; min-width: 4px; }
.run-group-toggle {
  flex: none;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  background: color-mix(in srgb, var(--bg-card) 55%, transparent);
  color: var(--muted);
  font-size: 10.5px;
}
.run-group-toggle:hover { border-color: var(--accent-line); background: var(--bg-hover); color: var(--accent-ink); }
.run-group-toggle.is-active {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  box-shadow: none;
  color: var(--accent-ink);
}
.run-group-head { min-height: 24px; margin-top: 0; padding: 3px 2px; }

.run-results { gap: 8px; }
.run-case { padding: 10px 13px 10px; border-radius: 12px; }
.run-case.is-failed,
.run-case.is-timedOut,
.run-case.is-interrupted,
.run-case.is-error {
  background: linear-gradient(90deg, var(--danger-soft), var(--bg-card) 42%);
  border-color: var(--danger-line);
  box-shadow: inset 3px 0 0 var(--danger);
}
.run-case-head { min-height: 20px; }
.run-case-title { font-size: 12.5px; font-weight: 600; }
.run-case-file { margin: 3px 0 0 15px; font-size: 10.5px; }
.run-case-preview { margin: 4px 0 0 15px; font-size: 11px; }
.run-case-body { margin: 9px 0 0 15px; }
.run-case-error {
  padding: 9px 11px;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  background: var(--bg-sunken);
  font-size: 11px;
  line-height: 1.65;
}

@media (max-height: 720px) {
  .run-page .list-head { padding-bottom: 8px; }
}

@media (max-width: 1320px) {
  .run-shell { grid-template-columns: 200px 288px minmax(0, 1fr); }
  .run-env-pill-proj { max-width: 72px; }
}
@media (max-width: 1120px) {
  .run-shell { grid-template-columns: 184px 264px minmax(0, 1fr); }
  .run-env-pill-k,
  .run-env-pill-proj,
  .run-env-pill-sep { display: none; }
  .run-env-pill { max-width: 220px; }
  .run-tagbar { flex-wrap: wrap; height: auto; }
}

</style>
