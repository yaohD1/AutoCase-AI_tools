<template>
  <!-- 外壳必须稳定：直接让 rail / page 当根节点、用 v-if 切换的话，路由的进场动画
       不会重播，页面会停在 opacity:0（看起来是一片空白）。 -->
  <div class="rd-shell">
  <!-- 收起态：只留一条 44px 竖轨贴在屏幕右缘。窗口本身没变窄（后端只把它推出去），
       留在屏上的是窗口最左边这一条，所以内容必须画在左侧、宽度正好 56。 -->
  <div v-if="railMode" class="rd-rail">
    <span class="rd-rail-dot" :class="state.status" :title="statusText"></span>
    <span class="rd-rail-count" :title="`第 ${state.current || 0} 步，共 ${state.total || 0} 步`">
      <b>{{ state.current || 0 }}</b><i>/{{ state.total || 0 }}</i>
    </span>
    <button type="button" class="rd-rail-btn" :disabled="!canPlay"
            :title="playTitle" @click="togglePlay">
      <span v-if="state.status === 'running' && !runningStage" class="rd-ico-pause"><i></i><i></i></span>
      <span v-else-if="runningStage" class="rd-btn-spin" aria-hidden="true"></span>
      <span v-else class="rd-ico-play"></span>
    </button>
    <button type="button" class="rd-rail-btn" title="走一步" :disabled="!canStep" @click="stepOnce">
      <span class="rd-ico-step"><i></i><b></b></span>
    </button>
    <button type="button" class="rd-rail-btn" title="停止（会关掉浏览器）"
            :disabled="!canStop" @click="stopRun">
      <span class="rd-ico-stop"></span>
    </button>
    <span v-if="state.status === 'failed'" class="rd-rail-flag" title="这一步失败，点开看原因">!</span>
    <button type="button" class="rd-rail-open" title="展开调试栏（看代码 / 步骤 / 失败原因）"
            @click="toggleDock">‹</button>
  </div>

  <!-- 调试栏是独立工具窗：App 去掉了顶栏，这里也不用给那 56px 让位。 -->
  <div v-else class="rd-page" :class="{ 'is-tool': isDockWindow, 'is-resizing-dock': dockResizing }">
    <!-- 拼接是两个顶层窗口，没有原生的 HTML 分割条；把右栏最左侧做成拖动热区，
         拖动时按屏幕坐标换算比例，让后端同步调整两块窗口。双击恢复默认 62%。 -->
    <div v-if="isDockWindow" class="rd-dock-resize" :class="{ 'is-dragging': dockResizing }"
         role="separator" aria-orientation="vertical" tabindex="0"
         :aria-label="'调整被测页面宽度，当前 ' + dockRatioPercent + '%'"
         :aria-valuemin="dockMinPercent" :aria-valuemax="dockMaxPercent"
         :aria-valuenow="dockRatioPercent"
         title="拖动调整左右宽度，双击恢复 62%"
         @pointerdown="startDockResize" @click="onDockResizeClick"
         @dblclick="onDockResizeDblclick" @keydown="onDockResizeKeydown">
      <span class="rd-dock-resize-grip" aria-hidden="true"></span>
      <span v-if="dockResizing" class="rd-dock-resize-tip" aria-hidden="true">{{ dockRatioPercent }}%</span>
    </div>
    <header class="rd-head">
      <!-- 调试栏是独立窗口，没有「上一页」可回；留个返回箭头只会让人误以为能退。 -->
      <button v-if="!isDockWindow" type="button" class="rd-back" title="返回执行页" @click="leave">←</button>
      <div class="rd-title">
        <h1>调试执行</h1>
        <span class="rd-sub">{{ state.test || '（未命名用例）' }}</span>
      </div>
      <span :class="['rd-badge', state.status]">{{ statusText }}</span>
      <span v-if="elapsedText" class="rd-elapsed" title="本次调试总耗时（含单步/断点等待）">耗时 {{ elapsedText }}</span>
      <span v-if="breakCount" class="rd-badge brk" :title="`断点在第 ${[...breaks].join('、')} 步`">
        ● {{ breakCount }} 个断点
      </span>
      <span v-if="state.drift && state.drift.length" class="rd-badge warn"
            :title="`第 ${state.drift.join('、')} 步的关键字和源码对不上，行号可能偏了`">
        ⚠ {{ state.drift.length }} 步行号对不上
      </span>
      <div class="rd-actions">
        <!-- 被测浏览器独占一块屏，调试页再全屏就互相盖住。拼接 = 浏览器缩到左边（默认 62%），
             本页开在独立的调试栏窗口里贴右边，两块铺满工作区。脚本里的
             Maximize Browser Window 会把浏览器撑回去，所以开完之后还要一直守着接缝。 -->
        <el-button v-if="!isDockWindow" size="small" :disabled="!runId" :loading="dockOpening"
                   title="被测浏览器摆左、这个调试页摆右：边看页面边单步"
                   @click="openDock">拼接</el-button>
        <el-button v-else size="small" @click="toggleDock">收起</el-button>
        <el-button v-if="isDockWindow" size="small" text @click="closeDock">退出拼接</el-button>
        <el-button size="small" :loading="restarting" @click="restart()">重新开始</el-button>
        <!-- 调试栏窗口里「退出拼接」本身就是离开，再摆一个「退出」只是让人分心。 -->
        <el-button v-if="!isDockWindow" size="small" text @click="leave">退出</el-button>
      </div>
    </header>

    <!-- 库导入失败：不判用例失败，但用到它的关键字一跑就报「找不到关键字」。
         只写在 output.xml 的 <errors> 里，先在这里说清楚，省得对着一句莫名其妙的
         「No keyword with name ... found」猜。 -->
    <div v-if="state.warnings && state.warnings.length" class="rd-warn">
      <span class="rd-warn-ico" aria-hidden="true">!</span>
      <div class="rd-warn-body">
        <div class="rd-warn-title">
          {{ state.warnings.length }} 处导入失败，用到它们的关键字会报「找不到关键字」
        </div>
        <ul class="rd-warn-list">
          <li v-for="(item, i) in state.warnings" :key="i" :title="item.text">
            <span v-if="item.file" class="rd-warn-file">{{ item.file }}</span>
            <span class="rd-warn-text">{{ item.text }}</span>
          </li>
        </ul>
      </div>
    </div>

    <!-- 暂停条：单步停住时最容易被误会的地方——登录（Suite Setup）不占步骤号，
         跑完才轮到第 1 步，界面却只有「已暂停」三个字，看起来像自己抽风停了。
         这里把「为什么停、停在哪、下一步点哪个」一次说清。 -->
    <div v-if="state.status === 'paused'" class="rd-pause">
      <span class="rd-pause-dot"></span>
      <div class="rd-pause-body">
        <div class="rd-pause-title">{{ pauseTitle }}</div>
        <!-- 进到关键字内部时，唯一的坐标来源：第几步 › 哪一层关键字。 -->
        <div v-if="insideTrail" class="rd-pause-trail" :title="insideTrail">{{ insideTrail }}</div>
        <div class="rd-pause-text">{{ pauseHint }}</div>
      </div>
      <div class="rd-pause-acts">
        <el-button size="small" @click="stepOnce">走一步</el-button>
        <el-button size="small" :disabled="!state.can_into" :title="intoHint"
                   @click="stepInto">进入</el-button>
        <el-button size="small" :disabled="!(state.focus > 0)" title="回到上一层关键字"
                   @click="stepOut">跳出</el-button>
        <el-button size="small" :type="pickOn ? 'warning' : 'default'" plain
                   :loading="pickBusy" :disabled="!canPick" :title="pickHint"
                   @click="togglePick">{{ pickOn ? '结束拾取' : '拾取元素' }}</el-button>
        <el-button size="small" type="primary" @click="togglePlay">继续</el-button>
      </div>
    </div>

    <!-- 终态结果条：调试跑完（通过 / 失败 / 停止 / 超时 / 异常）都常驻这一条——结果、步骤计数
         一眼看到，点「查看报告」在右侧浮窗里看完整报告（步骤明细、报错原文、失败截图、前置/
         后置）。失败时保留原来那排「继续执行脚本 / 拾取 / AI 分析」，报错原文完整摊开不省略：
         真正的原因往往在后半句（比如「Other element would receive the click…」）。 -->
    <section v-if="isTerminal" class="rd-result" :class="'is-' + resultTone">
      <div class="rd-result-top">
        <button type="button" class="rd-result-main"
                :title="resultTitle + ' · 点击查看测试报告'"
                :aria-label="'查看测试报告：' + resultTitle"
                @click="openReport">
          <span class="rd-result-ico" aria-hidden="true">{{ resultIcon }}</span>
          <span class="rd-result-title">{{ resultTitle }}</span>
          <span v-if="state.status === 'failed' && diagTagText" class="rd-ai-tag rd-result-tag" :class="diagnosisTagClass">{{ diagTagText }}</span>
          <span v-for="chip in reportChips" :key="chip.key" class="rd-result-chip" :class="'is-' + chip.key">{{ chip.text }}</span>
          <span v-if="failedStepLabel" class="rd-result-step" :title="failedStepLabel">{{ failedStepLabel }}</span>
          <span v-if="analysisLive" class="rd-result-live">{{ analysisLiveProgress }}</span>
        </button>
        <div class="rd-result-acts">
          <button v-if="canContinueFailed" type="button" class="rd-mini is-continue"
                  title="继续执行脚本" @click="togglePlay">继续执行脚本</button>
          <button v-if="state.status === 'failed'" type="button" class="rd-mini" :class="{ 'is-warn': pickOn }"
                  :disabled="!canPick" :title="pickHint" @click="togglePick">
            {{ pickOn ? '结束拾取' : '拾取' }}
          </button>
          <button v-if="state.status === 'failed'" type="button" class="rd-mini primary" :title="analysisHint" @click="openOrRunAnalysis">
            <span v-if="!(analyzing || analysisRunning)" class="rd-ai-spark">✦</span>
            {{ analysisActionText }}
          </button>
          <button type="button" class="rd-mini" :class="{ primary: state.status !== 'failed' }"
                  title="查看本次调试的测试报告：步骤耗时、报错原文、失败截图、前置/后置"
                  @click="openReport">查看报告</button>
        </div>
      </div>
      <div v-if="resultErrorText" class="rd-result-err" role="button" tabindex="0"
           title="点击查看测试报告"
           @click="onResultErrorClick" @keydown.enter.prevent="openReport">{{ resultErrorText }}</div>
      <div v-if="resultHintText" class="rd-result-hint">{{ resultHintText }}</div>
    </section>

    <!-- 结果浮窗（测试报告 / AI 分析）：非模态浮窗——不铺遮罩、不拦外部点击，开着它也能直接
         点「编辑」、滚代码；按住标题栏可拖动。只有 × / Esc / 关闭按钮才会关掉它。
         通过 / 停止 / 超时只摆报告；失败时多一个「AI 分析」页签。 -->
    <Teleport to="body">
      <Transition name="rd-ai-modal">
        <div v-if="analysisOpen" class="rd-ai-layer" :class="{ 'is-dock-host': isDockWindow }">
        <div class="rd-ai-pos" :style="aiPosStyle">
        <section ref="aiDialogEl" class="rd-ai-dialog" :class="['is-' + resultTone, { 'is-dock': isDockWindow, 'is-live': analysisLive && activeTab === 'ai', 'is-report': activeTab === 'report', 'is-dragging': aiDragging }]" tabindex="-1" role="dialog" aria-modal="false"
                 aria-labelledby="rd-ai-dialog-title" @keydown="onAiDialogKeydown">
          <header class="rd-diag-head rd-ai-dialog-head" :title="isDockWindow ? '' : '按住拖动浮窗'" @mousedown="startAiDrag">
            <div class="rd-ai-dialog-top">
              <span class="rd-diag-dot"></span>
              <span id="rd-ai-dialog-title" class="rd-diag-title">{{ resultTitle }}<span v-if="state.browser === 'open' && !healVerifyStarted" class="rd-diag-sub"> · 浏览器窗口还开着</span></span>
              <!-- 双页签只在失败时出现：通过 / 停止 / 超时没有可分析的东西，看报告就够了。
                   标题右侧做成分段控件，和操作按钮收在同一条 48px 头部里，不再单独占一行。 -->
              <div v-if="showAiTab" class="rd-ai-tabs" role="tablist" aria-label="结果浮窗页签">
                <button type="button" role="tab" class="rd-ai-tab" :class="{ 'is-on': activeTab === 'report' }"
                        :aria-selected="activeTab === 'report'" @click="dialogTab = 'report'">测试报告</button>
                <button type="button" role="tab" class="rd-ai-tab" :class="{ 'is-on': activeTab === 'ai' }"
                        :aria-selected="activeTab === 'ai'" @click="dialogTab = 'ai'">
                  <span class="rd-ai-spark" aria-hidden="true">✦</span>AI 分析
                  <i v-if="analysisLive" class="rd-ai-tab-dot" aria-hidden="true"></i>
                </button>
              </div>
              <div class="rd-diag-acts">
                <template v-if="activeTab === 'ai'">
                  <el-button v-if="analyzing || analysisRunning" size="small" plain loading disabled>分析中…</el-button>
                  <el-button v-else size="small" type="primary" plain :title="analysisHint" @click="analyzeFailure">
                    <span v-if="!(analyzing || analysisRunning)" class="rd-ai-spark">✦</span>
                    {{ analysis ? '重新分析' : 'AI 分析' }}
                  </el-button>
                </template>
                <button type="button" class="rd-sh-x" title="关闭" aria-label="关闭结果浮窗"
                        @click="closeAnalysisOverlay">×</button>
              </div>
            </div>
          </header>

        <div v-if="activeTab === 'report'" class="rd-diag-body">

          <!-- 测试报告页签：步骤明细、报错原文、失败截图、前置/后置，数据全来自调试现场
               （state.json 快照），不额外发请求。 -->
          <div class="rd-rep rd-ai-result-in">
            <section class="rd-rep-hero" :class="'is-' + resultTone">
              <span class="rd-rep-hero-ico" aria-hidden="true">{{ resultIcon }}</span>
              <div class="rd-rep-hero-main">
                <div class="rd-rep-hero-line">
                  <span class="rd-rep-hero-title">{{ resultTitle }}</span>
                  <span v-for="chip in reportChips" :key="chip.key" class="rd-rep-chip" :class="'is-' + chip.key">{{ chip.text }}</span>
                </div>
                <div class="rd-rep-hero-name" :title="state.test">{{ state.test || '（未命名用例）' }}</div>
                <div class="rd-rep-hero-meta">
                  <span v-if="elapsedText">耗时 {{ elapsedText }}</span>
                  <span v-if="reportRangeText">{{ reportRangeText }}</span>
                  <span v-if="state.file" class="rd-rep-hero-file" :title="state.file">{{ state.file }}</span>
                </div>
              </div>
            </section>

            <section v-if="resultErrorText" class="rd-rep-sec">
              <div class="rd-rep-sec-head">
                <span class="rd-rep-sec-title">报错原文</span>
                <button type="button" class="rd-mini" title="复制报错原文"
                        @click="copyCommand(state.error || resultErrorText, '已复制报错原文')">复制</button>
              </div>
              <div class="rd-rep-err">{{ resultErrorText }}</div>
            </section>

            <section v-if="shotUrl && !shotBroken" class="rd-rep-sec">
              <div class="rd-rep-sec-head">
                <span class="rd-rep-sec-title">失败截图</span>
                <span class="rd-rep-sec-note">点击看大图</span>
              </div>
              <button type="button" class="rd-rep-shot" title="点击在当前窗口查看大图" @click="openShotViewer(0)">
                <img :src="shotUrl" alt="失败截图" @error="shotBroken = true" />
              </button>
            </section>

            <section v-if="reportSteps.length" class="rd-rep-sec">
              <div class="rd-rep-sec-head">
                <span class="rd-rep-sec-title">步骤明细</span>
                <span class="rd-rep-sec-note">点步骤跳到代码对应行</span>
              </div>
              <ol class="rd-rep-steps">
                <li v-for="step in reportSteps" :key="step.no">
                  <button type="button" class="rd-rep-step" :class="['is-' + step.tone, { 'is-static': !step.lineno }]"
                          :title="step.tip" @click="jumpToStep(step)">
                    <span class="rd-rep-step-mark" aria-hidden="true">{{ step.mark }}</span>
                    <span class="rd-rep-step-no">{{ step.no }}</span>
                    <span class="rd-rep-step-name">{{ step.name }}</span>
                    <span class="rd-rep-step-bar" aria-hidden="true"><i :style="{ width: step.barWidth }"></i></span>
                    <span class="rd-rep-step-ms">{{ step.msText }}</span>
                  </button>
                  <div v-if="step.error" class="rd-rep-step-err">{{ step.error }}</div>
                </li>
              </ol>
            </section>

            <section v-if="reportStages.length" class="rd-rep-sec">
              <div class="rd-rep-sec-head">
                <span class="rd-rep-sec-title">前置 / 后置</span>
              </div>
              <ul class="rd-rep-stages">
                <li v-for="(st, si) in reportStages" :key="si" class="rd-rep-stage" :class="'is-' + st.tone">
                  <div class="rd-rep-stage-row">
                    <span class="rd-rep-stage-mark" aria-hidden="true">{{ st.mark }}</span>
                    <span class="rd-rep-stage-label">{{ st.label }}</span>
                    <span class="rd-rep-stage-name" :title="st.name">{{ st.name }}</span>
                    <span class="rd-rep-stage-ms">{{ st.msText }}</span>
                  </div>
                  <div v-if="st.issues.length" class="rd-rep-stage-issues">
                    <div class="rd-rep-stage-issues-k">{{ st.issueLabel }} {{ st.issueCount }} 处</div>
                    <div v-for="(it, ii) in st.issues" :key="ii" class="rd-rep-stage-issue" :title="it.message">
                      <span class="rd-rep-stage-issue-name">{{ it.keyword }}</span>
                      <span v-if="it.count > 1" class="rd-rep-stage-issue-n">×{{ it.count }}</span>
                      <span class="rd-rep-stage-issue-msg">{{ it.message }}</span>
                    </div>
                  </div>
                </li>
              </ul>
            </section>
          </div>
        </div>

        <!-- AI 分析页签：内容不变，只是从浮窗正文挪进页签里。 -->
        <div v-else class="rd-diag-body rd-ai-pane">
            <div v-if="resultHintText" class="rd-diag-hint rd-ai-hint">{{ resultHintText }}</div>
          <!-- AI 分析的头行：状态标签、模型/耗时、失败截图缩略图；不再和失败标题抢一行 -->
          <header v-if="analysis || analyzing" class="rd-ai-head">
            <span class="rd-ai-title">✦ AI 分析</span>
            <span v-if="analysisLive" class="rd-ai-live-inline"><i aria-hidden="true"></i>正在分析</span>
            <span v-else-if="analysis && analysis.status === 'failed'" class="rd-ai-state bad">失败</span>
            <template v-else-if="analysis">
              <span v-if="diagnosisTag" class="rd-ai-tag" :class="diagnosisTagClass">{{ diagnosisTag }}</span>
              <span v-else-if="analysis.category" class="rd-ai-tag">{{ analysis.category }}</span>
              <span v-if="analysis.confidence" class="rd-ai-tag muted">置信度 {{ confidenceText }}</span>
              <span v-if="analysis.tool_calls && analysis.tool_calls.length" class="rd-ai-tag muted"
                    :title="toolCallsTip">查页面 {{ analysis.tool_calls.length }} 次</span>
            </template>
            <span class="rd-ai-meta">
              {{ (analysis && analysis.model) || (analysisLive ? '正在准备模型…' : '（未记录模型）') }}<template v-if="!analysisLive && analysis && analysis.elapsed"> · {{ analysis.elapsed }}s</template>
            </span>
            <!-- 模型看到的画面：只有失败瞬间这一张。点开看原图，对不上结论时能立刻发现是「模型看错了图」还是「结论本身错」。
                 老记录没有 shots 数组时退回原来的单张 shotUrl。 -->
            <div v-if="aiShots.length" class="rd-ai-shots">
              <button v-for="(item, si) in aiShots" :key="item.order" type="button" class="rd-ai-shot"
                      :title="item.tip" :aria-label="'查看截图：' + (item.label || '截图')"
                      @click="openShotViewer(si)">
                <img :src="item.url" :alt="item.label || '截图'" />
              </button>
            </div>
            <button v-else-if="shotUrl && !shotBroken" type="button" class="rd-ai-shot"
                    :title="shotTip" aria-label="查看失败截图" @click="openShotViewer(0)">
              <img :src="shotUrl" alt="失败截图" @error="shotBroken = true" />
            </button>
            <span v-if="(aiShots.length || shotUrl) && analysis && analysis.vision === false" class="rd-ai-shot-note">模型未看图</span>
          </header>

          <!-- 分析中显示过程工作台；还没分析时只摆原始报错。 -->
          <div v-if="analysisLive" class="rd-ai-process rd-ai-result-in">
            <div class="rd-ai-process-top">
              <div class="rd-ai-process-state">
                <span class="rd-ai-live-dot" aria-hidden="true"></span>
                <b>正在分析失败现场</b>
              </div>
              <span v-if="analysisLiveElapsedText" class="rd-ai-live-time">{{ analysisLiveElapsedText }}</span>
            </div>
            <div class="rd-ai-process-track" aria-hidden="true"><span></span></div>
            <ol class="rd-ai-process-steps" aria-label="分析进度">
              <!-- 一次只亮一个圆点，按顺序走：读取现场（至少演满 2 秒）→ 按需核对页面 →
                   模型分析 → 生成结论。后一步要等前一步打勾之后才变蓝，不能一上来就
                   把「模型分析」点亮——用户看到的是流程，不是真实耗时的精确投影。 -->
              <li :class="analysisReadDone ? 'is-done' : 'is-active'">
                <span class="rd-ai-step-mark" aria-hidden="true">{{ analysisReadDone ? '✓' : '' }}</span>读取现场
              </li>
              <li :class="{ 'is-active': analysisReadDone && !analysisPageLookupDone, 'is-done': analysisPageLookupDone }">
                <span class="rd-ai-step-mark" aria-hidden="true">{{ analysisPageLookupDone ? '✓' : '' }}</span>按需核对页面
              </li>
              <li :class="{ 'is-active': analysisReadDone && analysisPageLookupDone }">
                <span class="rd-ai-step-mark" aria-hidden="true"></span>模型分析
              </li>
              <li><span class="rd-ai-step-mark" aria-hidden="true"></span>生成结论</li>
            </ol>
            <div class="rd-ai-activity" role="status" aria-live="polite">
              <span class="rd-ai-activity-mark" aria-hidden="true">✦</span>
              <div>
                <div class="rd-ai-activity-title">当前进展</div>
                <div class="rd-ai-activity-text">{{ analysisLiveProgress }}</div>
              </div>
            </div>
            <div class="rd-ai-skeleton" aria-hidden="true">
              <div class="rd-ai-skeleton-row">
                <span class="rd-ai-skeleton-k">报错</span>
                <span class="rd-ai-skeleton-lines"><i class="is-wide"></i><i class="is-mid"></i></span>
              </div>
              <div class="rd-ai-skeleton-row">
                <span class="rd-ai-skeleton-k">原因</span>
                <span class="rd-ai-skeleton-lines"><i class="is-full"></i><i class="is-wide"></i></span>
              </div>
              <div class="rd-ai-skeleton-row">
                <span class="rd-ai-skeleton-k">改法</span>
                <span class="rd-ai-skeleton-lines"><i class="is-full"></i></span>
              </div>
            </div>
          </div>
          <div v-else-if="!analysis" class="rd-ai-body">
            <div class="rd-ai-line">
              <span class="rd-ai-k">报错</span>
              <div class="rd-ai-errwrap">
                <div class="rd-ai-errbox">
                  <code class="rd-ai-errtext">{{ rawErrorText }}</code>
                  <button v-if="state.error" type="button" class="rd-mini rd-ai-errcopy"
                          title="复制原始报错" @click="copyCommand(state.error, '已复制报错原文')">复制</button>
                </div>
              </div>
            </div>
          </div>
          <div v-else-if="analysis.status === 'failed'" class="rd-ai-pending bad rd-ai-result-in">
            {{ analysis.error || '分析失败，稍后再试一次' }}
          </div>
          <div v-else class="rd-ai-body rd-ai-result-in">
            <!-- 固定几段，顺序就是排查顺序：报错（原文 + 翻译）→ 原因 → 位置 / 定位 / 提示 → 推荐改法。
                 「位置」不来自模型：文件、行号、那一行代码由服务端从现场算出，
                 模型只负责把报错翻成人话、解释为什么、给方向。 -->
            <div class="rd-ai-line">
              <span class="rd-ai-k">报错</span>
              <div class="rd-ai-errwrap">
                <div class="rd-ai-errbox">
                  <code class="rd-ai-errtext">{{ rawErrorText }}</code>
                  <button v-if="state.error" type="button" class="rd-mini rd-ai-errcopy"
                          title="复制原始报错" @click="copyCommand(state.error, '已复制报错原文')">复制</button>
                </div>
                <div v-if="errorMeaning" class="rd-ai-mean rd-ai-errmean" v-html="errorMeaningHtml"></div>
              </div>
            </div>
            <p class="rd-ai-line">
              <span class="rd-ai-k">原因</span>
              <span class="rd-ai-reason" v-html="causeHtml || '（模型没有给出结论）'"></span>
            </p>

            <div v-if="loc" class="rd-ai-line">
              <span class="rd-ai-k">位置</span>
              <span class="rd-ai-loc">
                <span class="rd-ai-file" :title="loc.file">
                  <span v-if="loc.dir" class="rd-ai-dir">{{ loc.dir }}/</span><b class="rd-ai-name">{{ loc.name }}</b>
                  <span class="rd-ai-ln">{{ locLine }}</span>
                  <span v-if="locCall" class="rd-ai-ln is-muted">{{ locCall }}</span>
                </span>
                <code v-if="loc.text" class="rd-ai-src">{{ loc.text }}</code>
              </span>
            </div>
            <p v-if="probeFacts" class="rd-ai-line">
              <span class="rd-ai-k">定位</span>
              <span class="rd-ai-probe" v-html="probeFactsHtml"></span>
            </p>
            <p v-if="toastFacts" class="rd-ai-line">
              <span class="rd-ai-k">提示</span>
              <span class="rd-ai-probe" v-html="toastFactsHtml"></span>
            </p>

            <div v-if="analysis.fixes && analysis.fixes.length" class="rd-ai-line">
              <span class="rd-ai-k">改法</span>
              <div class="rd-ai-fixes">
                <div v-for="(fix, i) in analysis.fixes" :key="i" class="rd-ai-fix-row">
                  <span class="rd-ai-num">{{ i + 1 }}</span>
                  <div class="rd-ai-fix-text">
                    <div class="rd-ai-fix-head">
                      <b v-if="fix.label" class="rd-ai-fix-label">{{ fix.label }}</b>
                      <span v-if="fix.advice" class="rd-ai-sep">·</span>
                      <span v-if="fix.advice" class="rd-ai-fix-advice">{{ fix.advice }}</span>
                      <span v-if="!fix.patch && !fix.action" class="rd-ai-advice-only"
                            title="这条改法需要人工处理（例如重新录制定位），没有可直接执行的脚本或环境修改">仅建议</span>
                    </div>
                    <!-- 纯建议也可以带一条可复制的手工命令（如缺库时的 pip install）。 -->
                    <div v-if="fix.command" class="rd-ai-command">
                      <span class="rd-ai-command-k">命令</span>
                      <code class="rd-ai-command-text">{{ fix.command }}</code>
                      <button type="button" class="rd-mini rd-ai-command-copy"
                              title="复制这条命令" @click="copyCommand(fix.command)">复制</button>
                    </div>
                    <!-- 结构化改法：写清改哪个文件、第几行、改成什么，能确定才给「执行」按钮。
                         动作型改法（copy_file / install_library）显示源→目标或包名，同样可执行/撤销；
                         纯方向建议（没有 patch/action）没有按钮，只显示文字和「仅建议」标记。 -->
                    <div v-if="fix.patch" class="rd-ai-patch">
                      <div class="rd-ai-patch-head">
                        <span class="rd-ai-patch-file" :title="fix.patch.file">{{ fix.patch.file }}</span>
                        <span class="rd-ai-patch-pos">{{ patchPosition(fix.patch) }}</span>
                        <span v-if="fix.applied && fix.reverted" class="rd-ai-patch-state is-reverted">已撤销</span>
                        <span v-else-if="fix.applied" class="rd-ai-patch-state is-done">已执行</span>
                        <button v-if="taskOfFix(i)" type="button" class="rd-sh-chip" :class="'is-' + taskOfFix(i).status"
                                  :title="'查看任务书：' + ((taskOfFix(i).brief && taskOfFix(i).brief.title) || '')"
                                  @click="openTask(taskOfFix(i))">{{ taskStatusText(taskOfFix(i).status) }}</button>
                        <div class="rd-ai-patch-acts">
                          <button v-if="fix.applied && !fix.reverted" type="button" class="rd-mini"
                                  :disabled="applyingFix === i || !canApplyFix" :title="applyHint"
                                  @click="revertFix(i)">撤销</button>
                          <button v-else-if="!fix.applied" type="button" class="rd-mini is-primary"
                                  :class="{ 'is-busy': taskBusy === 'new-' + i }"
                                  :disabled="taskBusy === 'new-' + i || !canApplyFix" :title="taskHint"
                                  @click="createTask(i)"><span v-if="taskBusy === 'new-' + i" class="rd-btn-spin" aria-hidden="true"></span>{{ taskBusy === 'new-' + i ? '生成中…' : '生成任务书' }}</button>
                        </div>
                      </div>
                      <div v-for="(edit, ei) in fix.patch.edits" :key="ei" class="rd-ai-patch-edit">
                        <div v-for="(line, li) in patchLines(edit, 'before')" :key="`b${li}`" class="rd-ai-diff is-del">
                          <span class="rd-ai-diff-ln">{{ edit.kind === 'insert' ? '' : edit.line + li }}</span>
                          <span class="rd-ai-diff-sign">-</span>
                          <code class="rd-ai-diff-src">{{ line }}</code>
                        </div>
                        <div v-for="(line, li) in patchLines(edit, 'after')" :key="`a${li}`" class="rd-ai-diff is-add">
                          <span class="rd-ai-diff-ln">{{ patchAfterLine(edit, li) }}</span>
                          <span class="rd-ai-diff-sign">+</span>
                          <code class="rd-ai-diff-src">{{ line }}</code>
                        </div>
                      </div>
                    </div>
                    <div v-else-if="fix.action" class="rd-ai-patch rd-ai-action">
                      <div class="rd-ai-patch-head">
                        <span class="rd-ai-patch-pos">{{ fix.action.kind === 'copy_file' ? '复制文件' : '安装库' }}</span>
                        <span class="rd-ai-patch-file" :title="actionSummary(fix.action)">{{ actionSummary(fix.action) }}</span>
                        <span v-if="fix.applied && fix.reverted" class="rd-ai-patch-state is-reverted">已撤销</span>
                        <span v-else-if="fix.applied" class="rd-ai-patch-state is-done">已执行</span>
                        <button v-if="taskOfFix(i)" type="button" class="rd-sh-chip" :class="'is-' + taskOfFix(i).status"
                                  :title="'查看任务书：' + ((taskOfFix(i).brief && taskOfFix(i).brief.title) || '')"
                                  @click="openTask(taskOfFix(i))">{{ taskStatusText(taskOfFix(i).status) }}</button>
                        <div class="rd-ai-patch-acts">
                          <button v-if="fix.applied && !fix.reverted" type="button" class="rd-mini"
                                  :disabled="applyingFix === i || !canApplyFix" :title="applyHint"
                                  @click="revertFix(i)">撤销</button>
                          <button v-else-if="!fix.applied" type="button" class="rd-mini is-primary"
                                  :class="{ 'is-busy': taskBusy === 'new-' + i }"
                                  :disabled="taskBusy === 'new-' + i || !canApplyFix" :title="taskHint"
                                  @click="createTask(i)"><span v-if="taskBusy === 'new-' + i" class="rd-btn-spin" aria-hidden="true"></span>{{ taskBusy === 'new-' + i ? '生成中…' : '生成任务书' }}</button>
                        </div>
                      </div>
                      <div class="rd-ai-action-body">{{ actionDetail(fix.action) }}</div>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <button v-if="hasDeep" type="button" class="rd-ai-more" @click="aiDetailOpen = !aiDetailOpen">
              {{ aiDetailOpen ? '收起依据与改法' : deepLabel }}
              <span :class="['rd-ai-caret', { 'is-open': aiDetailOpen }]">›</span>
            </button>

            <div v-if="aiDetailOpen && hasDeep" class="rd-ai-deep">
              <div v-if="analysis.evidence && analysis.evidence.length" class="rd-ai-block">
                <div class="rd-ai-label">依据</div>
                <ul class="rd-ai-list">
                  <li v-for="(item, i) in analysis.evidence" :key="i">{{ item }}</li>
                </ul>
              </div>
              <div v-if="codeFixes.length" class="rd-ai-block">
                <div class="rd-ai-label">脚本改法</div>
                <div v-for="(fix, i) in codeFixes" :key="i" class="rd-ai-fix">
                  <div v-if="fix.where" class="rd-ai-where">{{ fix.where }}</div>
                  <pre v-if="fix.before" class="rd-ai-code bad">- {{ fix.before }}</pre>
                  <pre v-if="fix.after" class="rd-ai-code good">+ {{ fix.after }}</pre>
                </div>
              </div>
            </div>
          </div>

          <!-- 用户自己的修复需求：不局限于 AI 给的改法。模型据此生成任务书（只读），确认后才走同一条自愈管线。 -->
          <div v-if="canRequestTask" class="rd-ai-req">
            <div class="rd-ai-req-head">
              <span class="rd-ai-req-title">✎ 按你的想法修</span>
              <span class="rd-ai-req-sub">不局限于上面的改法：写下你的需求，AI 生成任务书，确认后才会改文件</span>
            </div>
            <textarea v-model="requestText" class="rd-ai-req-input" rows="2" maxlength="500"
                      :disabled="requestBusy"
                      placeholder="比如：不要改测试数据，先确认第 3 步的 IMSI 是否已存在；或：这步应该先等列表加载完再断言"
                      @input="onRequestInput"
                      @keydown.ctrl.enter.prevent="createRequestTask()"
                      @keydown.meta.enter.prevent="createRequestTask()"></textarea>
            <div v-if="requestAnswer" class="rd-ai-req-answer" role="status">{{ requestAnswer }}</div>
            <div class="rd-ai-req-foot">
              <span v-if="requestError" class="rd-ai-req-err" role="alert">{{ requestError }}</span>
              <span v-else class="rd-ai-req-tip">Ctrl + Enter 生成 · 任务书只读，确认后才执行，改坏了可撤销</span>
              <button type="button" class="rd-mini primary rd-ai-req-btn"
                      :disabled="!canRequestNow || requestBusy" :title="requestHint"
                      @click="createRequestTask()">
                <span v-if="requestBusy" class="rd-btn-spin" aria-hidden="true"></span>{{ requestBusy ? 'AI 生成中…' : '生成任务书' }}
              </button>
            </div>
          </div>
        </div>

          <footer class="rd-ai-dialog-foot">
            <span v-if="activeTab === 'ai' && analysisLive" class="rd-ai-live-foot-note">收起后分析会在后台继续</span>
            <button v-if="activeTab === 'ai' && canJumpToFailureLine" type="button" class="rd-mini" @click="jumpToFailureLine">定位到代码</button>
            <button v-if="activeTab === 'report' && failedStepLineno" type="button" class="rd-mini" @click="jumpToFailedStep">定位到失败行</button>
            <button type="button" class="rd-mini primary" @click="closeAnalysisOverlay">{{ activeTab === 'ai' && analysisLive ? '收起' : '关闭' }}</button>
          </footer>
        </section>
        </div>
        </div>
      </Transition>
    </Teleport>

    <ElImageViewer v-if="shotViewer.open" :url-list="shotViewer.urls" :initial-index="shotViewer.index"
                   :z-index="3000" teleported hide-on-click-modal
                   :show-progress="shotViewer.urls.length > 1" @close="closeShotViewer" />

    <!-- 自愈 Agent：任务书（只读）→ 用户确认 → 备份 / 应用 / 审查 / 重跑验证 → 定稿或回滚。
         居中弹窗展示，不占页面纵向排版：正文自己滚，底部操作始终可见。
         不依赖 state.status === 'failed'：验证重跑会收掉旧调试现场，任务书、进度与结果要一直在。 -->
    <Teleport to="body">
      <Transition name="rd-sh-modal">
        <div v-if="activeTask" class="rd-sh-mask" @mousedown.self="dismissTask(activeTask)">
        <section class="rd-sh-dialog" :class="'is-' + activeTask.status" role="dialog" aria-modal="true" aria-labelledby="rd-sh-title">
          <header class="rd-sh-head">
            <span id="rd-sh-title" class="rd-sh-title">自愈任务书</span>
            <span class="rd-sh-chip" :class="'is-' + activeTask.status">{{ taskStatusText(activeTask.status) }}</span>
            <span class="rd-sh-name" :title="(activeTask.brief && activeTask.brief.title) || ''">{{ (activeTask.brief && activeTask.brief.title) || '修复' }}</span>
            <span class="rd-sh-meta">
              <template v-if="activeTask.model">{{ activeTask.model }} · </template>
              <template v-if="activeTask.fix_index >= 0">第 {{ activeTask.fix_index + 1 }} 条改法</template>
              <template v-else>按你的需求生成</template>
              <template v-if="activeTask.source === 'followup'"> · 后续任务书</template>
              <template v-if="activeTask.elapsed"> · {{ taskElapsedText(activeTask.elapsed) }}</template>
            </span>
            <button v-if="!isTaskTerminal(activeTask.status)" type="button" class="rd-sh-x"
                    title="收起（任务保留，可随时从右下角继续）" aria-label="收起任务书"
                    @click.stop="minimizeTask(activeTask)">—</button>
            <button v-else type="button" class="rd-sh-x" title="关闭（任务记录保留）" aria-label="关闭任务书"
                    @click.stop="closeTask(activeTask)">×</button>
          </header>

          <!-- ① 任务书：只读预览，确认后才改文件 -->
          <div v-if="activeTask.status === 'draft'" class="rd-sh-scroll">
            <div class="rd-sh-body">
              <div v-if="activeTask.source === 'request' && activeTask.requirement" class="rd-sh-block">
                <div class="rd-sh-label">你的需求</div>
                <p class="rd-sh-req">{{ activeTask.requirement }}</p>
              </div>
              <div class="rd-sh-block">
                <div class="rd-sh-label">根因</div>
                <p class="rd-sh-text">{{ activeTask.brief.root_cause || '（没有记录根因）' }}</p>
              </div>
              <div v-if="activeTask.brief.advice" class="rd-sh-block">
                <div class="rd-sh-label">补充建议</div>
                <p class="rd-sh-text">{{ activeTask.brief.advice }}</p>
              </div>
              <div v-if="activeTask.brief.evidence && activeTask.brief.evidence.length" class="rd-sh-block">
                <div class="rd-sh-label">依据</div>
                <ul class="rd-sh-list">
                  <li v-for="(item, i) in activeTask.brief.evidence" :key="i">{{ item }}</li>
                </ul>
              </div>
              <div class="rd-sh-block">
                <div class="rd-sh-label">要改什么</div>
                <div v-for="(ch, ci) in activeTask.brief.changes" :key="ci" class="rd-sh-change">
                  <span class="rd-sh-kind">{{ changeKindText(ch.kind) }}</span>
                  <code class="rd-sh-file" :title="changeTarget(ch)">{{ changeTarget(ch) }}</code>
                  <span class="rd-sh-change-sum">{{ ch.summary }}</span>
                </div>
                <div v-for="(d, di) in activeTask.brief.diffs" :key="'bd' + di" class="rd-sh-diffbox">
                  <div class="rd-sh-diff-head">
                    <code>{{ d.file }}</code>
                    <span class="rd-sh-plus">+{{ d.added || 0 }}</span>
                    <span class="rd-sh-minus">-{{ d.removed || 0 }}</span>
                  </div>
                  <div class="rd-sh-diff">
                    <div v-for="(line, li) in diffLines(d.unified)" :key="li" class="rd-sh-diff-line" :class="diffLineClass(line)">{{ line || ' ' }}</div>
                  </div>
                </div>
              </div>
              <div v-if="activeTask.brief.risks && activeTask.brief.risks.length" class="rd-sh-block">
                <div class="rd-sh-label">风险提示</div>
                <div class="rd-sh-risks">
                  <span v-for="(r, ri) in activeTask.brief.risks" :key="ri" class="rd-sh-risk" :class="'is-' + (r.level || 'warn')">
                    <b>{{ r.level === 'danger' ? '高风险' : '注意' }}</b>{{ r.text }}
                  </span>
                </div>
              </div>
              <div v-if="activeTask.brief.verify" class="rd-sh-block">
                <div class="rd-sh-label">验证方式</div>
                <div class="rd-sh-verify">
                  <div class="rd-sh-vrow"><span class="rd-sh-vk">重跑用例</span><code>{{ activeTask.brief.verify.case_id }}</code></div>
                  <div class="rd-sh-vrow"><span class="rd-sh-vk">通过标准</span><span>{{ activeTask.brief.verify.expect }}</span></div>
                  <div v-if="activeTask.brief.verify.hint" class="rd-sh-vrow"><span class="rd-sh-vk">模型建议</span><span>{{ activeTask.brief.verify.hint }}</span></div>
                </div>
              </div>
              <p class="rd-sh-rollback-note">↩ {{ activeTask.brief.rollback || '执行前自动备份，失败自动回滚' }}</p>
            </div>
          </div>

          <!-- ② 执行中：阶段 stepper + 当前步骤 + 已用时 -->
          <div v-else-if="activeTask.status === 'running'" class="rd-sh-scroll">
            <div class="rd-sh-body">
              <ol class="rd-sh-steps">
                <li v-for="s in TASK_STEPS" :key="s.key" class="rd-sh-step" :class="'is-' + taskStepState(activeTask, s.key)">
                  <span class="rd-sh-step-dot"></span>
                  <span class="rd-sh-step-name">{{ s.label }}<template v-if="s.key === 'apply' && activeTask.progress.attempt">（{{ attemptCountText(activeTask) }}）</template></span>
                </li>
              </ol>
              <div class="rd-sh-progress" :class="{ 'is-rollback': activeTask.progress.stage === 'rollback' }">
                <span class="rd-sh-spin" aria-hidden="true"></span>
                <span class="rd-sh-progress-text">{{ activeTask.progress.text || '正在执行…' }}</span>
                <span v-if="activeTask.progress.attempt" class="rd-sh-attempt-no">{{ attemptCountText(activeTask) }}尝试</span>
                <span class="rd-sh-elapsed">已用时 {{ taskElapsedText(activeTask.progress.elapsed) }}</span>
              </div>
            </div>
          </div>

          <!-- ③ 终态：结果横幅 + 修改结论/审查回滚 + 风险语句 + 执行记录 -->
          <div v-else class="rd-sh-scroll">
            <div class="rd-sh-body">
              <div class="rd-sh-result" :class="'is-' + activeTask.status">
                <div class="rd-sh-result-main">
                  <span class="rd-sh-result-ico">{{ taskResultIcon(activeTask.status) }}</span>
                  <div class="rd-sh-result-body">
                    <div class="rd-sh-result-title">{{ taskResultTitle(activeTask) }}</div>
                    <div v-if="taskResultSummary(activeTask)" class="rd-sh-result-text">{{ taskResultSummary(activeTask) }}</div>
                  </div>
                </div>
                <div v-if="taskResidual(activeTask)" class="rd-sh-followup">
                  <span class="rd-sh-followup-tag">新失败</span>
                  <div class="rd-sh-followup-text">
                    <template v-if="residualStepText(taskResidual(activeTask))">
                      重跑停在<b>{{ residualStepText(taskResidual(activeTask)) }}</b><template v-if="residualErrorText(taskResidual(activeTask))">：{{ residualErrorText(taskResidual(activeTask)) }}</template>
                    </template>
                    <template v-else>{{ residualErrorText(taskResidual(activeTask)) || '重跑用例失败，没有更多错误信息。' }}</template>
                    <span class="rd-sh-followup-note">这属于新问题，不是上一轮修复要解决的原因。</span>
                  </div>
                </div>
              </div>

              <div v-if="taskConclusionVisible(activeTask)" class="rd-sh-conclusion">
                <div class="rd-sh-col">
                  <div class="rd-sh-col-label">修改结论</div>
                  <div class="rd-sh-col-row">
                    <span class="rd-sh-col-tag" :class="taskModInfo(activeTask).cls">{{ taskModInfo(activeTask).tag }}</span>
                    <span>{{ taskChangesSummary(activeTask) || '没有记录具体改动' }}</span>
                  </div>
                  <div class="rd-sh-col-row">
                    <span class="rd-sh-col-tag" :class="taskVerifyInfo(activeTask).cls">{{ taskVerifyInfo(activeTask).tag }}</span>
                    <span>{{ taskVerifyInfo(activeTask).text }}</span>
                  </div>
                  <div v-if="taskDecisionInfo(activeTask)" class="rd-sh-col-row">
                    <span class="rd-sh-col-tag" :class="taskDecisionInfo(activeTask).cls">{{ taskDecisionInfo(activeTask).tag }}</span>
                    <span>{{ taskDecisionInfo(activeTask).text }}</span>
                  </div>
                </div>
                <div class="rd-sh-col">
                  <div class="rd-sh-col-label">审查与回滚</div>
                  <div class="rd-sh-col-row">
                    <span class="rd-sh-col-tag" :class="taskReviewInfo(activeTask).cls">{{ taskReviewInfo(activeTask).tag }}</span>
                    <span>{{ taskReviewInfo(activeTask).text }}</span>
                  </div>
                  <ul v-if="taskReviewInfo(activeTask).issues && taskReviewInfo(activeTask).issues.length" class="rd-sh-col-issues">
                    <li v-for="(it, ii) in taskReviewInfo(activeTask).issues" :key="ii">{{ it }}</li>
                  </ul>
                  <div class="rd-sh-col-row">
                    <span class="rd-sh-col-tag" :class="taskBackupInfo(activeTask).cls">{{ taskBackupInfo(activeTask).tag }}</span>
                    <span>{{ taskBackupInfo(activeTask).text }}</span>
                  </div>
                  <div v-if="taskRisks(activeTask).length" class="rd-sh-col-row">
                    <span class="rd-sh-col-tag is-warn">提示</span>
                    <span>发现 {{ taskRisks(activeTask).length }} 处风险语句，已在下方标红并由 AI 解释，可手动撤销</span>
                  </div>
                </div>
              </div>

              <div v-if="taskRisks(activeTask).length" class="rd-sh-riskbox">
                <div class="rd-sh-riskbox-head">
                  <span class="rd-sh-riskbox-badge">风险语句</span>
                  <span class="rd-sh-riskbox-title">{{ taskRisks(activeTask).length }} 处需要人工确认，可结合 AI 解释判断是否保留</span>
                </div>
                <div v-for="(r, ri) in taskRisks(activeTask)" :key="ri" class="rd-sh-risk-item">
                  <div class="rd-sh-risk-top">
                    <code v-if="r.code" class="rd-sh-risk-code">{{ r.code }}</code>
                    <span class="rd-sh-risk-text">{{ r.text || '风险语句' }}</span>
                  </div>
                  <div class="rd-sh-risk-explain"><b>AI 解释：</b>{{ r.explanation || 'AI 未给出解释，请结合 diff 和失败场景确认是否确有必要。' }}</div>
                  <div v-if="r.safer" class="rd-sh-risk-safer"><b>更稳建议：</b>{{ r.safer }}</div>
                </div>
              </div>

              <div v-if="rollbackConflicts(activeTask).length" class="rd-sh-conflicts">
                <div class="rd-sh-label">这些文件没有回滚成功（可能被外部改过，未覆盖）</div>
                <ul class="rd-sh-list">
                  <li v-for="(c, ci) in rollbackConflicts(activeTask)" :key="ci"><code>{{ c.path }}</code> · {{ c.reason }}</li>
                </ul>
              </div>

              <div v-if="activeTask.attempts && activeTask.attempts.length" class="rd-sh-attempts">
                <div class="rd-sh-label">{{ attemptsLabel(activeTask) }}</div>
                <div v-for="a in activeTask.attempts" :key="a.no" class="rd-sh-attempt" :class="'is-' + (a.outcome || 'pending')">
                  <button type="button" class="rd-sh-attempt-head" :aria-expanded="isAttemptOpen(activeTask, a)"
                          @click="toggleAttempt(activeTask, a)">
                    <span class="rd-sh-attempt-no">#{{ a.no }}</span>
                    <span class="rd-sh-attempt-src">{{ attemptSourceText(a.source) }}</span>
                    <span class="rd-sh-attempt-out">{{ attemptOutcomeText(a) }}</span>
                    <span class="rd-sh-caret" :class="{ 'is-open': isAttemptOpen(activeTask, a) }">›</span>
                  </button>
                  <div v-if="isAttemptOpen(activeTask, a)" class="rd-sh-attempt-body">
                    <div v-if="a.apply && a.apply.ok === false" class="rd-sh-att-line">
                      <span class="rd-sh-att-k">应用</span><span class="is-bad">{{ a.apply.error || '应用失败' }}</span>
                    </div>
                    <div v-if="a.review" class="rd-sh-att-line">
                      <span class="rd-sh-att-k">审查</span>
                      <span :class="reviewVerdictClass(a.review)">{{ reviewVerdictText(a.review) }}</span>
                    </div>
                    <ul v-if="a.review && a.review.issues && a.review.issues.length" class="rd-sh-issues">
                      <li v-for="(it, ii) in a.review.issues" :key="ii">{{ it }}</li>
                    </ul>
                    <div v-if="a.run" class="rd-sh-att-line">
                      <span class="rd-sh-att-k">重跑</span>
                      <span :class="runClass(a.run)">{{ runText(a.run) }}</span>
                    </div>
                    <div v-if="a.run && a.run.failed_step" class="rd-sh-att-line">
                      <span class="rd-sh-att-k">失败步</span>
                      <span class="is-bad">第 {{ a.run.failed_step.no }} 步{{ a.run.failed_step.name ? ' · ' + a.run.failed_step.name : '' }}</span>
                    </div>
                    <div v-if="a.run && (a.run.row_error || a.run.error)" class="rd-sh-att-err">{{ a.run.row_error || a.run.error }}</div>
                    <div v-for="(d, di) in a.diffs || []" :key="di" class="rd-sh-diffbox">
                      <div class="rd-sh-diff-head">
                        <code>{{ d.file }}</code>
                        <span class="rd-sh-plus">+{{ d.added || 0 }}</span>
                        <span class="rd-sh-minus">-{{ d.removed || 0 }}</span>
                      </div>
                      <div class="rd-sh-diff">
                        <div v-for="(line, li) in diffLines(d.unified)" :key="li" class="rd-sh-diff-line" :class="diffLineClass(line)">{{ line || ' ' }}</div>
                      </div>
                    </div>
                    <div v-if="!a.diffs || !a.diffs.length" class="rd-sh-att-line">
                      <span class="rd-sh-att-k">改动</span><span class="is-muted">{{ attemptChangesText(a) }}</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 底部操作固定：弹窗正文再长也不会把「执行修复 / 放弃」顶出屏幕。 -->
          <footer class="rd-sh-foot">
            <template v-if="activeTask.status === 'draft'">
              <div v-if="activeTask.source !== 'request'" class="rd-sh-note">
                <input v-model="taskNote" class="rd-sh-note-input" type="text" maxlength="500"
                       placeholder="补充要求（可选）：比如只改定位，不要动等待逻辑" @keyup.enter="startTask(activeTask)" />
              </div>
              <div class="rd-sh-acts">
                <button type="button" class="rd-mini is-primary" :disabled="!!taskBusy" @click="startTask(activeTask)">
                  {{ taskBusy === 'start-' + activeTask.id ? '启动中…' : '执行修复' }}
                </button>
                <button type="button" class="rd-mini" :disabled="!!taskBusy" @click="cancelTask(activeTask)">放弃</button>
                <span class="rd-sh-hint">确认后会关闭当前调试现场并自动重跑该用例；一份任务书只执行一次，重跑发现问题会停下交给你决定，原问题未解决或异常才自动回滚</span>
              </div>
            </template>
            <template v-else-if="activeTask.status === 'running'">
              <div class="rd-sh-acts">
                <button type="button" class="rd-mini is-danger" :disabled="taskBusy === 'cancel-' + activeTask.id || activeTask.cancel_requested"
                        @click="cancelTask(activeTask)">{{ activeTask.cancel_requested ? '正在取消并回滚…' : '取消并回滚' }}</button>
                <span class="rd-sh-hint">取消后会停止正在进行的验证运行，并自动回滚到修改前</span>
              </div>
            </template>
            <template v-else>
              <div class="rd-sh-acts">
                <template v-if="activeTask.status === 'passed'">
                  <button type="button" class="rd-mini is-primary" :disabled="!!taskBusy" @click="restartAfterHeal">重新调试</button>
                  <button type="button" class="rd-mini is-danger" :disabled="!!taskBusy" @click="rollbackTask(activeTask)">撤销这次修复</button>
                  <span class="rd-sh-hint">修改已保留；「撤销这次修复」会按备份恢复到修改前</span>
                </template>
                <template v-else-if="activeTask.status === 'fixed_with_followup'">
                  <button type="button" class="rd-mini is-danger" :disabled="!!taskBusy" @click="rollbackTask(activeTask)">撤销这次修复</button>
                  <button type="button" class="rd-mini" :disabled="!!taskBusy" @click="keepHeal(activeTask)">保留修复</button>
                  <button type="button" class="rd-mini is-primary" :disabled="!!taskBusy" @click="continueHeal(activeTask)">
                    {{ taskBusy === 'continue-' + activeTask.id ? '生成中…' : '继续修复新问题（生成新任务书）' }}
                  </button>
                  <span class="rd-sh-hint">保留会留下这次修改；继续不会自动改，先生成新任务书给你确认</span>
                </template>
                <template v-else-if="activeTask.status === 'applied_unverified'">
                  <button type="button" class="rd-mini is-danger" :disabled="!!taskBusy" @click="rollbackTask(activeTask)">撤销修改</button>
                  <span class="rd-sh-hint">修改已保留但还没验证；可以手动跑一次这条用例确认</span>
                </template>
                <template v-else-if="activeTask.status === 'rolled_back'">
                  <button type="button" class="rd-mini is-primary" :disabled="!!taskBusy" @click="retryTask(activeTask)">再试一次</button>
                  <span class="rd-sh-hint">用同一份改法重新生成任务书，再次确认后才会执行</span>
                </template>
                <template v-else>
                  <button type="button" class="rd-mini" @click="closeTask(activeTask)">关闭</button>
                </template>
              </div>
            </template>
          </footer>
        </section>
        </div>
      </Transition>
    </Teleport>

    <!-- 收起后的任务入口：仍在右下角显示进度/结果，点一下重新打开弹窗。 -->
    <button v-if="minimizedTask" type="button" class="rd-sh-dock" :class="'is-' + minimizedTask.status"
            :title="'打开自愈任务书：' + ((minimizedTask.brief && minimizedTask.brief.title) || '')"
            @click="openTask(minimizedTask)">
      <span class="rd-sh-dock-dot"></span>
      <span class="rd-sh-dock-title">{{ dockTitle(minimizedTask) }}</span>
      <span class="rd-sh-dock-text">
        <template v-if="minimizedTask.status === 'running'">
          {{ minimizedTask.progress.text || '执行中…' }} · {{ taskElapsedText(minimizedTask.progress.elapsed) }}
        </template>
        <template v-else-if="minimizedTask.status === 'fixed_with_followup'">仍有新失败 · {{ (minimizedTask.brief && minimizedTask.brief.title) || '查看' }}</template>
        <template v-else>{{ taskStatusText(minimizedTask.status) }} · {{ (minimizedTask.brief && minimizedTask.brief.title) || '查看' }}</template>
      </span>
    </button>

    <div class="rd-body">
      <aside class="rd-side" :class="{ 'is-wide': sideExpanded }">
        <div class="rd-ctrl">
          <!-- 步骤轨默认只留序号；想对照关键字名时点开，宽度从 40 撑到 180。
               偏好存在 localStorage，换一轮调试不用重新点。 -->
          <button type="button" class="rd-side-toggle"
                  :title="sideExpanded ? '收起关键字名' : '展开显示关键字名'"
                  :aria-label="sideExpanded ? '收起关键字名' : '展开显示关键字名'"
                  :aria-expanded="sideExpanded"
                  @click="toggleSide"><span class="rd-side-caret" :class="{ 'is-open': sideExpanded }"></span></button>
          <button type="button" class="rd-btn" :disabled="!canPlay"
                  :title="playTitle" @click="togglePlay">
            <span v-if="state.status === 'running' && !runningStage" class="rd-ico-pause"><i></i><i></i></span>
            <span v-else-if="runningStage" class="rd-btn-spin" aria-hidden="true"></span>
            <span v-else class="rd-ico-play"></span>
          </button>
          <button type="button" class="rd-btn" title="下一步" :disabled="!canStep" @click="stepOnce">
            <span class="rd-ico-step"><i></i><b></b></span>
          </button>
          <button type="button" class="rd-btn" title="停止（会关掉浏览器）" :disabled="!canStop" @click="stopRun">
            <span class="rd-ico-stop"></span>
          </button>
          <span class="rd-count">{{ doneCount }} / {{ state.total || 0 }}</span>
        </div>

        <!-- 收起时只留状态点 + 序号：拼接时右栏本来就窄，152px 的名字列挤掉的都是
             代码宽度。展开后（.is-wide）显示名字与耗时；完整名字/行号始终在 title 里。 -->
        <ol ref="listEl" class="rd-list">
          <li v-for="item in state.steps" :key="item.no"
              :class="['rd-step', item.status, { current: isCurrent(item),
                                                 'has-break': breaks.has(item.no) }]"
              :data-no="item.no"
              :title="`第 ${item.no} 步 · 第 ${item.lineno} 行${item.ms != null ? ' · ' + msText(item.ms) : ''}\n${item.name || ''}\n点击在这里下断点 / 取消断点`"
              :aria-label="stepAria(item)" role="button" tabindex="0"
              @click="toggleBreak(item.no)"
              @keydown.enter.prevent="toggleBreak(item.no)"
              @keydown.space.prevent="toggleBreak(item.no)">
            <span v-if="sideExpanded" class="rd-dot">
              <template v-if="item.status === 'ok'">✓</template>
              <template v-else-if="item.status === 'failed'">!</template>
              <template v-else-if="isCurrent(item)">▶</template>
            </span>
            <span class="rd-no">{{ item.no }}</span>
            <span class="rd-name">{{ item.name }}</span>
            <span v-if="item.ms != null" class="rd-ms">{{ msText(item.ms) }}</span>
          </li>
          <li v-if="!state.steps || !state.steps.length" class="rd-step is-empty">—</li>
        </ol>
      </aside>

      <section class="rd-code">
        <div class="rd-code-head">
          <span class="rd-code-file" :title="editing ? editFile : state.file">
            {{ (editing ? editFile : state.file) || '—' }}
          </span>
          <div class="rd-code-meta">
            <span v-if="editing" class="rd-code-dirty"
                  title="Ctrl+S 保存并校验语法 · Esc 取消 · Tab 缩进 2 空格｜改的是磁盘上的脚本文件，下次重新生成会覆盖">
              {{ dirty ? '已修改 · 保存会先校验语法' : '未修改' }}
            </span>
            <span v-else-if="currentStep" class="rd-code-pos">
              第 {{ currentStep.lineno }} 行 · 第 {{ currentStep.no }} 步
            </span>
            <div class="rd-code-acts">
              <template v-if="editing">
                <button type="button" class="rd-mini" v-if="editTarget" :disabled="saving"
                        title="返回编辑用例文件" @click="startEdit()">回到用例文件</button>
                <button type="button" class="rd-mini primary" :disabled="saving"
                        title="保存并校验语法（Ctrl+S）" @click="saveAndRun">
                  {{ saving ? '校验中…' : '保存' }}
                </button>
                <button type="button" class="rd-mini" :disabled="saving" @click="cancelEdit">
                  取消
                </button>
              </template>
              <template v-else>
                <button type="button" class="rd-mini" :disabled="!canEdit" :title="editHint"
                        @click="startEdit()">编辑</button>
                <button v-if="backups.length" type="button" class="rd-mini" :disabled="!canEdit"
                        title="把上一次保存前的版本放回去" @click="restorePrev()">
                  恢复上一版
                </button>
              </template>
            </div>
          </div>
        </div>
        <!-- 校验没通过：toast 三秒就消失，这里常驻一条，把 robot 的原话摊开
             （关键字名、以及它建议的正确写法），能定位到行就把行号一起标出来。 -->
        <div v-if="editing && saveFail" class="rd-save-fail">
          <span class="rd-save-fail-txt">
            <b>语法校验没通过</b>，文件没改动。
            <template v-if="saveFail.line">第 {{ saveFail.line }} 行：</template>{{ saveFail.message }}
          </span>
          <button type="button" class="rd-save-fail-x" title="关闭" @click="saveFail = null">×</button>
        </div>
        <div v-if="editing" class="rd-code-body rd-edit">
          <!-- 行号单独一列，跟着 textarea 一起滚。改代码时最需要的就是「我现在在第几行」，
               而这正是报错里给的那个数字。 -->
          <div ref="editLnEl" class="rd-edit-ln">
            <span v-for="line in editViewLines" :key="line.no"
                  :class="['rd-ln', line.cls, { 'is-bad': saveFail && saveFail.line === line.no }]">{{ line.no }}</span>
            <!-- 文本域底部有 40px 内距（留出最后一行贴着底边也能点），行号列补同样的高度，
                 否则滚到文件末尾时行号会提前停住，和代码错开。 -->
            <span class="rd-edit-ln-pad"></span>
          </div>
          <!-- 语法高亮层：和 textarea 逐像素重叠（同字体 / 行高 / 内距），文字在 textarea 里透明、
               光标和选区仍然可见；输入时实时重算，滚动由 syncEditScroll 同步。 -->
          <div class="rd-edit-main">
            <pre ref="editHlEl" class="rd-edit-hl rd-syntax" aria-hidden="true"><div v-for="line in editViewLines" :key="line.no" :class="['rd-edit-hl-line', line.cls]" v-html="line.html || ' '"></div></pre>
            <textarea ref="editEl" v-model="draft" class="rd-edit-box" spellcheck="false"
                      @scroll="syncEditScroll"
                      @keydown.tab.prevent="insertIndent"
                      @keydown.ctrl.s.prevent="saveAndRun"
                      @keydown.meta.s.prevent="saveAndRun"
                      @keydown.esc.prevent="cancelEdit"></textarea>
          </div>
        </div>
        <div v-else ref="codeEl" class="rd-code-body rd-syntax" @scroll.passive="onUserScroll">
          <div v-for="line in codeViewLines" :key="line.no"
               :class="['rd-line', lineClass(line)]" :data-line="line.no">
            <!-- 行号列兼作断点槽：只对「能执行的行」可点，悬停/已断点显红点；
                 单独一列 14px 的断点槽在拼接宽度下太贵，省给正文。 -->
            <span v-if="stepByLine[line.no]"
                  :class="['rd-ln', 'is-bp', { on: breaks.has(stepByLine[line.no].no) }]"
                  :title="breaks.has(stepByLine[line.no].no)
                    ? `取消第 ${stepByLine[line.no].no} 步断点`
                    : `在第 ${stepByLine[line.no].no} 步下断点`"
                  @click.stop="toggleBreak(stepByLine[line.no].no)">{{ line.no }}</span>
            <span v-else class="rd-ln">{{ line.no }}</span>
            <span class="rd-src" v-html="line.html"></span>
          </div>
          <div v-if="codeError" class="rd-code-error">{{ codeError }}</div>
        </div>

        <!-- 当前关键字：上半栏是用例正文，位置不动；这里单独显示「正在执行的关键字体」。
             上下分栏而不是整份源码来回滚，是因为关键字定义通常在文件后半段，
             跳过去再跳回来会让人丢掉「现在在流程的哪一步」。
             人工写的用例正文常在 Resource 里，所以这里要按 frame.file 单独加载：
             拿用例文件去切资源文件的行号，会切出一段完全无关的代码。 -->
        <section v-if="kwOpen" class="rd-kw" :style="kwStyle">
          <div class="rd-kw-head">
            <div class="rd-kw-tabs">
              <button type="button" :class="['rd-kw-badge', 'rd-kw-tab', { 'is-on': bottomTab === 'kw' }]"
                      @click="bottomTab = 'kw'">关键字内</button>
              <button type="button" :class="['rd-kw-badge', 'rd-kw-tab', { 'is-on': bottomTab === 'pick' }]"
                      @click="bottomTab = 'pick'">
                <span v-if="pickOn" class="rd-pick-dot"></span>拾取定位
              </button>
            </div>
            <template v-if="bottomTab === 'pick'">
              <span class="rd-kw-path" :title="pickTitle">{{ pickTitle }}</span>
            </template>
            <template v-else-if="frame">
              <span class="rd-kw-file" :title="frameFile || '用例文件'">{{ frameFileName }}</span>
              <span class="rd-kw-path" :title="framePath">{{ framePath }}</span>
              <span class="rd-kw-pos">{{ frame.lineno ? `第 ${frame.lineno} 行` : '行号未定位' }}</span>
            </template>
            <span v-else class="rd-kw-path">这一步没有可展示的正文</span>
            <div class="rd-kw-acts">
              <template v-if="bottomTab === 'pick'">
                <button v-if="pickOn" type="button" class="rd-mini" :disabled="pickBusy"
                        title="取消拾取（浏览器里按 Esc 也可以）" @click="togglePick">结束拾取</button>
                <button v-else type="button" class="rd-mini" :disabled="!canPick || pickBusy"
                        :title="pickHint" @click="togglePick">重新拾取</button>
                <button type="button" class="rd-mini" :title="kwExpanded ? '还原面板高度' : '展开面板'"
                        @click="kwExpanded = !kwExpanded">{{ kwExpanded ? '还原' : '展开' }}</button>
              </template>
              <template v-else>
                <button v-if="frame && frame.file && frame.file !== state.file" type="button"
                        class="rd-mini" :disabled="!canEditKeyword" :title="kwEditHint"
                        @click="startEdit(frame.file)">编辑此关键字</button>
                <button v-if="kwBackups.length" type="button" class="rd-mini"
                        :disabled="!canEditKeyword"
                        title="把上一次保存前的版本放回去" @click="restorePrev(frame.file)">
                  恢复上一版
                </button>
                <button type="button" class="rd-mini" :title="kwExpanded ? '还原关键字面板高度' : '展开关键字面板'"
                        @click="kwExpanded = !kwExpanded">{{ kwExpanded ? '还原' : '展开' }}</button>
              </template>
            </div>
          </div>
          <div v-if="bottomTab === 'pick'" class="rd-kw-body rd-pick" @scroll.passive="onUserScroll">
            <div v-if="!pickView" class="rd-kw-tip">
              停在某一步（或失败）后点「拾取元素」，再到浏览器里点一下目标元素，这里会列出 Robot/Selenium 可用的定位候选，点「插入」可直接写进当前步骤。
            </div>
            <div v-else-if="pickView.phase === 'waiting'" class="rd-pick-wait">
              <div class="rd-pick-wait-title"><span class="rd-pick-dot"></span>正在等你在浏览器里点选目标元素</div>
              <div class="rd-pick-wait-text">鼠标悬停会高亮，点击即取（默认拦截点击，按住 Alt 可真实点击）；按 Esc 或点「结束拾取」取消。</div>
            </div>
            <div v-else-if="pickView.phase === 'cancelled'" class="rd-kw-tip">已取消本次拾取。需要时再点「重新拾取」。</div>
            <div v-else-if="pickView.phase === 'error'" class="rd-kw-tip is-err">拾取失败：{{ pickView.error || '未知错误' }}</div>
            <div v-else>
              <div class="rd-pick-head">
                <span class="rd-pick-el">
                  <b>{{ pickElLabel }}</b>
                  <span v-if="pickElText" class="rd-pick-txt" :title="pickElText">「{{ pickElText }}」</span>
                </span>
                <span v-if="pickView.element && pickView.element.visible === false" class="rd-pick-tag warn">元素不可见</span>
                <span v-else-if="pickView.element && pickView.element.visible" class="rd-pick-tag ok">可见</span>
                <span v-if="pickView.phase === 'snap'" class="rd-pick-state">正在页面里核对候选…</span>
                <span v-else-if="pickView.phase === 'done' && pickView.candidates && pickView.candidates.length"
                      class="rd-pick-state">悬停候选可在页面上看红框</span>
              </div>
              <div v-if="pickView.phase === 'done' && pickView.candidates && pickView.candidates.length" class="rd-pick-toolbar">
                <label class="rd-pick-tpl" title="光标在步骤行会替换定位参数；在空行会按这个模板插入整行">
                  <span class="rd-pick-tpl-label">插入为</span>
                  <select v-model="insertTemplateId" class="rd-pick-tpl-select"
                          aria-label="插入定位时使用的关键字模板">
                    <option v-for="tpl in LOCATOR_TEMPLATES" :key="tpl.id" :value="tpl.id">
                      {{ tpl.label }} · {{ tpl.keyword || '仅定位' }}
                    </option>
                  </select>
                </label>
                <span class="rd-pick-toolbar-tip">步骤行替换定位 · 空行插入整行</span>
              </div>
              <div v-if="pickView.phase === 'done' && pickView.candidates && pickView.candidates.length" ref="pickEl" class="rd-pick-list"
                   @mouseleave="leavePreview">
                <div v-for="(item, i) in pickView.candidates" :key="i"
                     :data-key="pickKey(item, i)"
                     :class="['rd-pick-row', { 'is-best': item.recommended }]"
                     @mouseenter="hoverPick(item, i)">
                  <template v-if="item.count > 1 && item.indexable">
                    <button type="button"
                            :class="['rd-pick-badge', 'rd-pick-seq-btn', pickBadge(item).tone, { 'is-open': openSeqKey === pickKey(item, i) }]"
                            :title="openSeqKey === pickKey(item, i) ? '收起序号列表' : '展开序号列表，选第几个匹配'"
                            @click="toggleSeq(item, i)">
                      {{ pickBadge(item).text }}
                      <span class="rd-pick-seq-cur">{{ pickIndex(item, i) != null ? `第 ${pickIndex(item, i) + 1} 个` : '选序号' }}</span>
                      <span class="rd-pick-caret">▾</span>
                    </button>
                  </template>
                  <span v-else :class="['rd-pick-badge', pickBadge(item).tone]" :title="pickBadge(item).tip">{{ pickBadge(item).text }}</span>
                  <code class="rd-pick-loc" :class="{ 'is-off': item.count > 1 && !item.indexable }" :title="pickNote(item, i)">{{ pickText(item, i) }}</code>
                  <template v-if="item.count > 1 && !item.indexable">
                    <button type="button" class="rd-mini"
                            disabled title="css 选择器带不了序号：换一条 xpath 候选再复制">复制</button>
                    <button type="button" class="rd-mini rd-pick-insert"
                            disabled title="css 选择器带不了序号：换一条 xpath 候选再插入">插入</button>
                  </template>
                  <template v-else>
                    <button type="button" class="rd-mini" :title="`复制：${pickText(item, i)}`"
                            :disabled="!pickUsable(item, i)"
                            @click="copyLocator(pickText(item, i))">复制</button>
                    <button type="button" class="rd-mini rd-pick-insert"
                            :title="insertPickTitle(pickText(item, i))"
                            :disabled="!pickUsable(item, i)"
                            @click="insertLocator(pickText(item, i))">插入</button>
                  </template>
                  <div v-if="item.count > 1 && !item.indexable" class="rd-pick-hint">
                    css 选择器不能带序号，直接复制或插入只会命中第 1 个；换一条 xpath 候选再用。
                  </div>
                  <div v-else-if="item.count > 1 && item.indexable && pickIndex(item, i) == null" class="rd-pick-hint">
                    目标不在这次匹配里，请先在上面的下拉框里选第几个。
                  </div>
                  <div v-if="openSeqKey === pickKey(item, i)" class="rd-pick-menu">
                    <div v-for="opt in item.options" :key="opt.index"
                         :class="['rd-pick-opt', { 'is-on': pickIndex(item, i) === opt.index }]"
                         @mouseenter="hoverLocator(opt.locator)"
                         @mouseleave="hoverPick(item, i)">
                      <button type="button" class="rd-pick-opt-main" :title="opt.locator"
                              @click="chooseSeq(item, i, opt)">
                        <span class="rd-pick-opt-no">{{ opt.index + 1 }}</span>
                        <span class="rd-pick-opt-text">{{ opt.label }}</span>
                        <span v-if="!opt.visible" class="rd-pick-opt-tag">不可见</span>
                      </button>
                      <button type="button" class="rd-mini rd-pick-opt-cp"
                              :title="`复制第 ${opt.index + 1} 个：${opt.locator}`"
                              @click="copyLocator(opt.locator)">复制</button>
                      <button type="button" class="rd-mini rd-pick-opt-cp rd-pick-insert"
                              :title="`插入第 ${opt.index + 1} 个：${opt.locator}`"
                              @click="insertLocator(opt.locator)">插入</button>
                    </div>
                    <div v-if="item.count > (item.options || []).length" class="rd-pick-opt-more">
                      共 {{ item.count }} 个匹配，这里只列出前 {{ (item.options || []).length }} 个
                    </div>
                  </div>
                </div>
              </div>
              <div v-else-if="pickView.phase === 'done'" class="rd-kw-tip">页面上没有可用的 Robot 定位候选，换一个更具体的元素再拾取一次。</div>
              <div v-else-if="pickView.phase === 'snap'" class="rd-kw-tip">已取到元素，稍等片刻…</div>
            </div>
          </div>
          <div v-else ref="kwEl" class="rd-kw-body rd-syntax" @scroll.passive="onUserScroll">
            <!-- 停住时即使没有 frame 也不能整块收起来：这块一消失，用户就不知道
                 自己停在哪了。宁可留一行说明，也不要让版面跳动。 -->
            <div v-if="!frame" class="rd-kw-tip">{{ kwEmptyText }}</div>
            <div v-else-if="frameLoading" class="rd-kw-tip">正在读 {{ frameFileName }}…</div>
            <div v-else-if="frameError" class="rd-kw-tip is-err">{{ frameError }}</div>
            <div v-for="line in frameViewLines" :key="line.no"
                 :class="['rd-line', { current: frame && frame.lineno === line.no }]"
                 :data-kw-line="line.no">
              <span class="rd-ln">{{ line.no }}</span>
              <span class="rd-src" v-html="line.html"></span>
            </div>
          </div>
        </section>
      </section>
    </div>
  </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox, ElImageViewer } from 'element-plus'
import api from '../api'
import { dockUrl, openDockWindow } from '../utils/debugDock'
import { highlightLine } from '../utils/highlight'
import { LOCATOR_TEMPLATES, getLocatorTemplate, insertLocatorIntoRobotText } from '../utils/robotLocatorInsert'

const route = useRoute()
const router = useRouter()

const EMPTY = { status: 'starting', steps: [], index: 0, total: 0, current: null,
                error: null, drift: [], browser: null, file: '', test: '', mode: 'pause',
                breaks: [], frame: null, shot: '', analysis: null,
                stage: null, warnings: [], pick: null,
                // 「进入某一步内部」：inside 只影响文案和按钮，进度仍按顶层步号走。
                inside: false, can_into: false, focus: 0 }
const state = ref({ ...EMPTY })
const codeLines = ref([])
const codeError = ref('')
const restarting = ref(false)
const listEl = ref(null)
// 左侧步骤栏：默认 40px 序号轨，点箭头展开显示关键字名（180px）。
// 偏好存 localStorage，同一个浏览器里下次调试沿用；读不到（隐私模式）就退回收起。
const SIDE_STORE_KEY = 'ac-debug-side-expanded'
function readSideExpanded() {
  try {
    return localStorage.getItem(SIDE_STORE_KEY) === '1'
  } catch {
    return false
  }
}
const sideExpanded = ref(readSideExpanded())
function toggleSide() {
  sideExpanded.value = !sideExpanded.value
  try {
    localStorage.setItem(SIDE_STORE_KEY, sideExpanded.value ? '1' : '0')
  } catch { /* 存不了也不影响本次 */ }
}
const codeEl = ref(null)
const kwEl = ref(null)

// ---------- 就地改代码 ----------
// 两处可改：上半栏的用例文件（state.file），以及下半栏关键字正文所在的资源文件
// （frame.file，通常是页面对象层的 .resource）。editTarget 记「这次编辑改的是谁」，
// 为 null 表示当前在看用例文件；编辑关键字文件时它不是 null。
const editing = ref(false)
const draft = ref('')
const saving = ref(false)
const editEl = ref(null)
const editLnEl = ref(null)
const editHlEl = ref(null)
// 最近一次 source_of 的返回：mtime 用于乐观锁，backups 决定「恢复上一版」要不要出现。
// 用例文件与资源文件各存一份，切换编辑对象时不会串。
const source = ref({})
const frameSource = ref({})
// 正在编辑的文件：'' 表示用例文件，否则是资源文件的相对路径。
const editTarget = ref('')
// 进编辑时的那份原文（去 CRLF 后）：dirty 拿它比对，切换对象也不会误判。
const editOrig = ref('')

const editFile = computed(() => editTarget.value || state.value.file)
const editSource = computed(() => (editTarget.value ? frameSource.value : source.value))
const backups = computed(() => editSource.value?.backups || [])
// 关键字面板自己的备份列表（来自 frameCode 缓存），用于「恢复上一版」按钮。
const kwBackups = computed(() => {
  const file = frame.value?.file || ''
  if (!file || file === state.value.file) return []
  return frameCode.value[file]?.backups || []
})
// 执行中不给改：suite 早解析进内存了，改了不影响这一轮，只会让人以为生效了。
const canEdit = computed(() => ['failed', 'paused', 'breakpoint', 'done', 'stopped']
  .includes(state.value.status))
const canEditKeyword = computed(() => canEdit.value && !!frame.value && !!frame.value.file
  && frame.value.file !== state.value.file)
const editHint = computed(() => (canEdit.value
  ? '改完保存，先用项目自己的解释器校验语法，再重新开始'
  : '执行中不能改，先暂停或停止'))
const kwEditHint = computed(() => (canEdit.value
  ? '编辑当前关键字所在的资源文件；保存前先校验语法'
  : '执行中不能改，先暂停或停止'))
// 关键字面板「展开/还原」：默认和上半栏大致平分高度，展开后给到 78%（约 3/4 屏）。
// 用百分比而不是固定像素：拼接栏和全屏窗口高度差很大，百分比在两边都成立。
const kwExpanded = ref(false)
const kwStyle = computed(() => (kwExpanded.value
  ? { height: '78%' }
  : { height: '50%' }))
// 下半栏页签：关键字内 / 拾取定位。拾取开始自动切到「拾取定位」，之后可随时切回。
const bottomTab = ref('kw')
const pickBusy = ref(false)
const pickView = computed(() => state.value.pick || null)
const pickOn = computed(() => !!(pickView.value && pickView.value.on))
const canPick = computed(() => ['paused', 'breakpoint', 'failed'].includes(state.value.status)
  && state.value.browser !== 'closed')
const pickHint = computed(() => {
  if (pickOn.value) return '退出拾取（浏览器里按 Esc 也可以）'
  if (!canPick.value) {
    if (['paused', 'breakpoint', 'failed'].includes(state.value.status)) return '浏览器已关闭，没有现场可拾取'
    return '先停住（暂停 / 断点 / 失败）才能拾取'
  }
  return '在浏览器里点选一个元素，列出 Robot/Selenium 可用的定位候选；可复制或直接插入编辑器'
})
const pickTitle = computed(() => {
  const item = pickView.value
  if (!item) return '还没拾取过'
  const no = item.step ? `第 ${item.step} 步` : ''
  const step = no ? (state.value.steps || []).find(s => s.no === item.step) : null
  const name = step && step.name ? ` · ${step.name}` : ''
  return no ? `${no}${name}` : '本次调试'
})
const pickElLabel = computed(() => {
  const el = (pickView.value && pickView.value.element) || {}
  if (!el.tag) return ''
  let s = el.tag
  if (el.id) s += `#${el.id}`
  return s
})
const pickElText = computed(() => {
  const el = (pickView.value && pickView.value.element) || {}
  const text = String(el.text || '').replace(/\s+/g, ' ').trim()
  return text.length > 40 ? `${text.slice(0, 40)}…` : text
})
// 多命中候选的序号选择：key = `${pickId}:${候选自身序号}`，值为选中的 index。
// 默认选「目标元素在匹配里的那个序号」（后端 counted.index）；用户改了就用用户的。
// 只在前端记，不写库——刷新页面后回到默认，而默认本来就是目标本身，不会弄错。
const pickPicked = ref({})
function pickKey(item, i) { return `${pickView.value?.id || 0}:${item.desc || i}` }
function pickIndex(item, i) {
  const v = pickPicked.value[pickKey(item, i)]
  return v == null ? item.index : v
}
function pickText(item, i) {
  if (item.count == null || item.count < 0) return item.locator
  const idx = pickIndex(item, i)
  if (item.count > 1 && item.indexable) {
    const opt = (item.options || []).find(o => o.index === idx)
    return opt ? opt.locator : item.base || item.locator
  }
  return item.locator
}
function pickNote(item, i) {
  if (item.count == null || item.count < 0) return '这条定位在页面里执行出错'
  if (item.count <= 1) return item.locator
  if (!item.indexable) return 'css 选择器带不了序号：按原样复制只会命中第 1 个，换一条 xpath 更稳'
  if (pickIndex(item, i) == null) return '目标不在这次匹配里（可能被遮挡或位置漂了），先在下拉框里选第几个'
  return item.base || item.locator
}
const openSeqKey = ref('')
const pickEl = ref(null)
// 插入模板和上次选择记在 localStorage：下一次调试直接沿用，不用重新选。
const INSERT_TEMPLATE_KEY = 'ac-debug-insert-template'
function readInsertTemplateId() {
  try {
    const saved = localStorage.getItem(INSERT_TEMPLATE_KEY)
    if (saved && LOCATOR_TEMPLATES.some(item => item.id === saved)) return saved
  } catch (error) { /* 隐私模式下读不到就用默认 */ }
  return LOCATOR_TEMPLATES[0].id
}
const insertTemplateId = ref(readInsertTemplateId())
watch(insertTemplateId, (id) => {
  try {
    localStorage.setItem(INSERT_TEMPLATE_KEY, id)
  } catch (error) { /* 存不了也不影响本次插入 */ }
})
function toggleSeq(item, i) {
  const key = pickKey(item, i)
  openSeqKey.value = openSeqKey.value === key ? '' : key
  nextTick(() => {
    if (openSeqKey.value !== key) return
    const row = pickEl.value && pickEl.value.querySelector(`[data-key="${key}"]`)
    const act = row && row.querySelector('.rd-pick-opt.is-on')
    if (act && act.scrollIntoView) act.scrollIntoView({ block: 'nearest' })
  })
}
function chooseSeq(item, i, option) {
  pickPicked.value = { ...pickPicked.value, [pickKey(item, i)]: option.index }
  openSeqKey.value = ''
}
function pickUsable(item, i) {
  if (item.count == null || item.count <= 0) return false
  if (item.count > 1 && !item.indexable) return false
  if (item.count > 1 && pickIndex(item, i) == null) return false
  return true
}
function insertPickTitle(locator) {
  const tpl = getLocatorTemplate(insertTemplateId.value)
  const kind = tpl.keyword ? `${tpl.label}（${tpl.keyword}）` : '仅定位'
  return `插入：${locator}｜光标在步骤行会替换定位参数，空行按「${kind}」插入整行`
}
function lineRangeInText(text, lineNo) {
  const rows = String(text || '').split('\n')
  const no = Math.max(1, Math.min(rows.length, Number(lineNo) || 1))
  let start = 0
  for (let i = 0; i < no - 1; i += 1) start += rows[i].length + 1
  return { start, end: start + rows[no - 1].length, no }
}
async function insertLocator(locator) {
  const value = String(locator || '').trim()
  if (!value) return
  if (!canEdit.value) {
    ElMessage.warning(editHint.value)
    return
  }
  openSeqKey.value = ''
  let targetName = baseName(editFile.value) || '当前文件'
  if (!editing.value) {
    // 没在编辑态：自动打开「出错那一行」所在的文件。失败在资源文件关键字里时优先改资源文件；
    // 库关键字没有正文，就退回用例文件里的当前步骤行。
    const info = frame.value || {}
    const target = info.file && info.file !== state.value.file ? info.file : ''
    const targetLine = Number(info.lineno || currentStep.value?.lineno || 0)
    targetName = baseName(target || state.value.file) || '当前文件'
    const ok = await startEdit(target)
    if (!ok) return
    await nextTick()
    const el = editEl.value
    if (!el) return
    if (targetLine > 0) {
      const range = lineRangeInText(draft.value, targetLine)
      el.focus()
      el.setSelectionRange(range.end, range.end)
    } else {
      // 没有可定位的行：在文件末尾另起一行，避免误替换最后一行。
      if (draft.value && !draft.value.endsWith('\n')) draft.value += '\n'
      await nextTick()
      const end = draft.value.length
      editEl.value?.focus()
      editEl.value?.setSelectionRange(end, end)
    }
  }
  const el = editEl.value
  if (!el) return
  const result = insertLocatorIntoRobotText({
    text: draft.value,
    selectionStart: el.selectionStart,
    selectionEnd: el.selectionEnd,
    locator: value,
    templateId: insertTemplateId.value,
  })
  if (!result.ok) {
    ElMessage.warning(result.error)
    return
  }
  setDraftAndSelection(result.text, result.selectionStart, result.selectionEnd)
  nextTick(() => scrollToLine(result.line))
  ElMessage.success(`已写入 ${targetName}：${result.message}`)
}
// ---------- 定位悬停预览 ----------
// 鼠标停在候选行上：防抖后把这条定位发给调试现场，listener 在被测页面里用红框
// 圈出它命中的元素；鼠标移开就发空串收框。只在停住且浏览器还开着时发——
// 只是「看一眼」，不改页面、不滚动，也不影响拾取状态。
const PREVIEW_DELAY = 140
let previewTimer = 0
let previewSent = ''    // 最近一次发给后端的定位（'' = 已收框）
let previewWanted = ''  // 鼠标当前悬停的定位（'' = 不在任何候选上）

function stopPreviewTimer() {
  if (previewTimer) {
    clearTimeout(previewTimer)
    previewTimer = 0
  }
}
function sendPreview(locator) {
  const value = String(locator || '')
  if (value === previewSent) return
  previewSent = value
  const id = runId.value
  if (!id) return
  api.previewDebugLocator(id, value).catch(() => {
    // 预览只是辅助：调试已结束 / 网络抖动都不打扰用户，下一次悬停会再试。
    if (value) previewSent = ''
  })
}
function hoverLocator(locator) {
  const value = String(locator || '')
  if (!value || !canPick.value) return
  previewWanted = value
  stopPreviewTimer()
  previewTimer = window.setTimeout(() => {
    previewTimer = 0
    sendPreview(previewWanted)
  }, PREVIEW_DELAY)
}
function hoverPick(item, i) {
  // 未命中的候选没有可框的元素：不白发请求。
  if (item.count == null || item.count <= 0) return
  hoverLocator(pickText(item, i))
}
function leavePreview() {
  previewWanted = ''
  stopPreviewTimer()
  if (previewSent) sendPreview('')
}
function resetPreview() {
  previewWanted = ''
  previewSent = ''
  stopPreviewTimer()
}
// 继续 / 单步之后后端会把页面上的红框收掉：本地的「已发送」也要清零，
// 下次停住再悬停同一条候选还能重新画出来。
watch(canPick, (ok) => { if (!ok) resetPreview() })
function onPickDocClick(e) {
  if (!openSeqKey.value) return
  if (pickEl.value && pickEl.value.contains(e.target)) return
  openSeqKey.value = ''
}
// 新的一轮拾取（id 变了）或页面关闭时：收起下拉框、丢掉上一轮选过的序号。
watch(() => pickView.value && pickView.value.id, () => {
  openSeqKey.value = ''
  pickPicked.value = {}
  resetPreview()
})
function pickBadge(item) {
  const count = item.count
  const relation = item.relation
  if (count === 0) return { text: '未命中', tone: 'none', tip: '当前页面上没有匹配到元素' }
  if (count == null || count < 0) return { text: '数不了', tone: 'none', tip: '这条定位在页面里执行出错' }
  if (relation === 'other') return { text: '指向别人', tone: 'bad', tip: '命中的元素不是目标本身（也不是它的祖先/后代），写进脚本会点错' }
  if (relation === 'gone') return { text: '目标已不在', tone: 'none', tip: '目标元素已经从页面上消失' }
  if (count === 1) {
    if (item.recommended) return { text: '推荐', tone: 'best', tip: '唯一命中且就是目标，按 SeleniumLibrary 偏好排序第一' }
    return { text: '唯一', tone: 'ok', tip: '当前页面上只命中 1 个元素' }
  }
  if (item.indexable) {
    return { text: `多 ${count}`, tone: 'warn', tip: '当前页面上命中多个：点开下拉框选第几个（默认选目标元素所在的那个）' }
  }
  return { text: `多 ${count}`, tone: 'warn', tip: '当前页面上命中多个，且 css 不能带序号；换一条 xpath 候选更稳' }
}
async function copyLocator(text) {
  const value = String(text || '')
  if (!value) return
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value)
    } else {
      const box = document.createElement('textarea')
      box.value = value
      box.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;'
      document.body.appendChild(box)
      box.select()
      document.execCommand('copy')
      box.remove()
    }
    ElMessage.success('已复制定位')
  } catch (error) {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}
async function copyCommand(text, okMessage = '已复制命令') {
  const value = String(text || '')
  if (!value) return
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value)
    } else {
      const box = document.createElement('textarea')
      box.value = value
      box.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;'
      document.body.appendChild(box)
      box.select()
      document.execCommand('copy')
      box.remove()
    }
    ElMessage.success(okMessage)
  } catch (error) {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}
async function togglePick() {
  if (!runId.value || pickBusy.value) return
  const next = pickOn.value ? 'stop' : 'start'
  pickBusy.value = true
  try {
    const { data } = await api.debugPick(runId.value, next)
    if (data) apply(data)
    if (next === 'start') {
      bottomTab.value = 'pick'
      pickBusy.value = false
      if (!finished.value) startPoll()
    }
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    pickBusy.value = false
  }
}
// 编辑态逐行高亮：和只读态共用 highlightLine / lineClass，颜色、失败行底色、
// 当前步标记都跟着输入实时刷新。
const editLang = computed(() => (editTarget.value
  ? (frameSource.value?.language || langFromPath(editTarget.value))
  : codeLang.value))
const editViewLines = computed(() => {
  const name = testName.value
  return draft.value.split('\n').map((text, i) => {
    const no = i + 1
    return {
      no,
      text,
      cls: lineClass({ no, isTitle: !!name && text.trim() === name }),
      html: highlightLine(text, editLang.value),
    }
  })
})
// 校验没通过时留在代码区：toast 三秒就没了，用户回头想「刚才是哪行」就没了依据。
// line 是能定位到的那一行（关键字不存在时按关键字名反查），定位不到就是 0。
const saveFail = ref(null)
watch(draft, () => { if (saveFail.value) saveFail.value = null })
const dirty = computed(() => editing.value && draft.value !== editOrig.value)
// 断点：步骤号集合。前端是唯一真相，每次增删都把完整列表推给后端，
// 不做增量——连点两下时增量容易丢事件，而断点是用户能直接看见的东西。
const breaks = ref(new Set())
const breakCount = computed(() => breaks.value.size)

const runId = computed(() => route.query.run || '')
const workspace = computed(() => route.query.workspace || '')

// ---------- 调试拼接 ----------
// 被测浏览器是 robot 的子孙进程拉起的，本页是另一个顶层窗口。Win32 里没有「把 A 嵌进
// B 的客户区」的安全做法（跨进程 SetParent 会丢焦点、缩放和 DPI 全乱），所以拼接就是
// 两块窗口摆齐（默认浏览器 62%、调试页 38%，可拖动调整），看起来是一整块。
//
// 真正的难点不是第一次摆位，而是脚本自己会把浏览器撑满——被测项目的登录前置里就有
// Maximize Browser Window。所以摆位是幂等的，refresh 之后按节流反复调，被撑大就按回去。
const isDockWindow = computed(() => route.query.dock === '1')
// 调试栏窗口（dock=1）和系统调试页共用本组件，但弹窗是两套皮肤：给 <html> 打一个宿主
// 标记，CSS 用 html[data-rd-host="dock"] 单独写调试栏的样式——改系统页的浮窗就不会再
// 带到调试栏里（弹窗 Teleport 到 body，挂在组件根节点上的 class 管不到它）。
function syncHostMark(dock) {
  const root = document.documentElement
  if (dock) root.dataset.rdHost = 'dock'
  else if (root.dataset.rdHost === 'dock') delete root.dataset.rdHost
}
watch(isDockWindow, syncHostMark, { immediate: true })
const dockOpening = ref(false)
const dockWin = ref(null)
const DOCK_RATIO_STORE_KEY = 'ac-dock-ratio'
const DOCK_DEFAULT_RATIO = 0.62
const DOCK_MIN_RATIO = 0.35
const DOCK_MAX_RATIO = 0.85
const dockLimits = ref({ min: DOCK_MIN_RATIO, max: DOCK_MAX_RATIO })
function readStoredDockRatio() {
  try {
    const raw = localStorage.getItem(DOCK_RATIO_STORE_KEY)
    if (raw == null || raw === '') return DOCK_DEFAULT_RATIO
    const value = Number(raw)
    if (!Number.isFinite(value)) return DOCK_DEFAULT_RATIO
    return Math.max(DOCK_MIN_RATIO, Math.min(DOCK_MAX_RATIO, value))
  } catch (error) {
    return DOCK_DEFAULT_RATIO
  }
}
function persistDockRatio(value) {
  try {
    localStorage.setItem(DOCK_RATIO_STORE_KEY, String(value))
  } catch (error) {
    // 隐私模式 / 存储禁用时只影响下次记住偏好，不影响本次拖动。
  }
}
function clampDockRatio(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return DOCK_DEFAULT_RATIO
  return Math.max(dockLimits.value.min, Math.min(dockLimits.value.max, number))
}
const dockRatio = ref(readStoredDockRatio())
const dockResizing = ref(false)
let dockUserAdjusted = false
let dockScreenWidth = 0
const dockRatioPercent = computed(() => Math.round(dockRatio.value * 100))
const dockMinPercent = computed(() => Math.round(dockLimits.value.min * 100))
const dockMaxPercent = computed(() => Math.round(dockLimits.value.max * 100))
function syncDockRatioFromStorage() {
  if (dockResizing.value) return
  const next = readStoredDockRatio()
  if (Math.abs(next - dockRatio.value) > 0.001) dockRatio.value = next
}
function applyDockResponse(data, syncRatio = true) {
  if (!data) return
  // 后端给的是物理像素；除以当前窗口的 DPR 就是拖动要用的 CSS 宽度，
  // 比 screen.availWidth 在多屏 / 缩放场景下更准。
  const areaWidth = Array.isArray(data.area) ? Number(data.area[2]) : 0
  const dpr = Number(window.devicePixelRatio) || 1
  if (areaWidth > 0 && dpr > 0) dockScreenWidth = areaWidth / dpr
  const min = Number(data.min_ratio)
  const max = Number(data.max_ratio)
  if (Number.isFinite(min) && Number.isFinite(max) && min > 0 && max >= min) {
    dockLimits.value = { min, max }
  }
  if (dockResizing.value) {
    // 后端算出当前屏幕的实际可拖范围后，拖动中的百分比也立即跟着收口。
    const clamped = clampDockRatio(dockRatio.value)
    if (Math.abs(clamped - dockRatio.value) > 0.001) {
      dockRatio.value = clamped
      persistDockRatio(clamped)
    }
    return
  }
  if (!syncRatio) return
  const actual = Number(data.ratio)
  if (!Number.isFinite(actual)) return
  const next = clampDockRatio(actual)
  if (Math.abs(next - dockRatio.value) > 0.001) {
    dockRatio.value = next
    persistDockRatio(next)
  }
}
function onDockRatioStorage(event) {
  if (event.key !== DOCK_RATIO_STORE_KEY || event.newValue == null || dockResizing.value) return
  const next = readStoredDockRatio()
  if (Math.abs(next - dockRatio.value) > 0.001) dockRatio.value = next
}
function applyDockRatio(value) {
  const next = clampDockRatio(value)
  if (Math.abs(next - dockRatio.value) < 0.001) return false
  dockRatio.value = next
  dockUserAdjusted = true
  persistDockRatio(next)
  return true
}

// 拖动分割线：右栏最左侧是拖动热区，按屏幕坐标换算左右比例；后端每次最多
// 调整两块窗口，节流到约 70ms，避免鼠标移动时把 SetWindowPos 打成暴雨。
let dockResizeState = null
let dockResizeTimer = null
let dockResizeInFlight = false
let dockResizeQueued = false
let dockResizeLastSent = 0
let lastDockDragMoved = false
function sendDockRatio(force = false) {
  if (!runId.value || !isDockWindow.value) return
  if (dockResizeInFlight) {
    dockResizeQueued = true
    return
  }
  const wait = force ? 0 : Math.max(0, 70 - (performance.now() - dockResizeLastSent))
  if (wait > 0) {
    if (!dockResizeTimer) {
      dockResizeTimer = setTimeout(() => {
        dockResizeTimer = null
        sendDockRatio(true)
      }, wait)
    }
    return
  }
  if (dockResizeTimer) {
    clearTimeout(dockResizeTimer)
    dockResizeTimer = null
  }
  dockResizeInFlight = true
  dockResizeLastSent = performance.now()
  const ratio = dockRatio.value
  api.debugDock(runId.value, ratio, false).then(({ data }) => {
    // 拖动过程中或者已经有更新比例排队时，不能让旧响应把 dockRatio 改回去；
    // 否则最后一次请求会拿着旧比例发出去，松手后又弹回原位。
    applyDockResponse(data, !dockResizeQueued && !dockResizing.value)
  }).catch(() => {}).finally(() => {
    dockResizeInFlight = false
    if (dockResizeQueued) {
      dockResizeQueued = false
      sendDockRatio(true)
    }
  })
}
function onDockResizeMove(event) {
  if (!dockResizeState || event.pointerId !== dockResizeState.pointerId) return
  const screenX = Number(event.screenX)
  if (!Number.isFinite(screenX)) return
  const delta = (screenX - dockResizeState.startScreenX) / dockResizeState.screenWidth
  if (applyDockRatio(dockResizeState.startRatio + delta)) {
    dockResizeState.moved = true
    sendDockRatio(false)
  }
}
function finishDockResize(event) {
  if (!dockResizeState) return
  if (event && event.pointerId !== dockResizeState.pointerId) return
  const { captureEl, pointerId, moved } = dockResizeState
  lastDockDragMoved = moved
  try {
    if (captureEl && captureEl.hasPointerCapture && captureEl.hasPointerCapture(pointerId)) {
      captureEl.releasePointerCapture(pointerId)
    }
  } catch (error) {
    // 指针捕获可能已经被浏览器释放，忽略即可。
  }
  window.removeEventListener('pointermove', onDockResizeMove)
  window.removeEventListener('pointerup', finishDockResize)
  window.removeEventListener('pointercancel', finishDockResize)
  dockResizeState = null
  dockResizing.value = false
  persistDockRatio(dockRatio.value)
  if (moved) sendDockRatio(true)
}
function stopDockResize() {
  if (dockResizeTimer) {
    clearTimeout(dockResizeTimer)
    dockResizeTimer = null
  }
  dockResizeQueued = false
  if (dockResizeState) {
    const { captureEl, pointerId } = dockResizeState
    try {
      if (captureEl && captureEl.hasPointerCapture && captureEl.hasPointerCapture(pointerId)) {
        captureEl.releasePointerCapture(pointerId)
      }
    } catch (error) { /* 忽略已释放的指针捕获 */ }
    window.removeEventListener('pointermove', onDockResizeMove)
    window.removeEventListener('pointerup', finishDockResize)
    window.removeEventListener('pointercancel', finishDockResize)
    dockResizeState = null
  }
  dockResizing.value = false
}
function startDockResize(event) {
  if (event.button !== 0 || event.isPrimary === false || dockCollapsed.value) return
  event.preventDefault()
  const screenWidth = Math.max(1, dockScreenWidth
    || Number(window.screen && window.screen.availWidth) || Number(window.innerWidth) || 1)
  const startScreenX = Number(event.screenX)
  dockResizeState = {
    pointerId: event.pointerId,
    startScreenX: Number.isFinite(startScreenX) ? startScreenX : 0,
    startRatio: dockRatio.value,
    screenWidth,
    captureEl: event.currentTarget,
    moved: false,
  }
  dockResizing.value = true
  try {
    event.currentTarget.setPointerCapture?.(event.pointerId)
  } catch (error) { /* 不支持 pointer capture 时仍可靠 window 监听 */ }
  window.addEventListener('pointermove', onDockResizeMove)
  window.addEventListener('pointerup', finishDockResize)
  window.addEventListener('pointercancel', finishDockResize)
}
function resetDockRatio() {
  if (applyDockRatio(DOCK_DEFAULT_RATIO)) sendDockRatio(true)
}
function onDockResizeClick(event) {
  // 某些浏览器在 pointerdown preventDefault 后不再派发 dblclick，click.detail 仍可靠。
  if (event.detail === 2 && !lastDockDragMoved) resetDockRatio()
}
function onDockResizeDblclick() {
  if (!lastDockDragMoved) resetDockRatio()
}
function onDockResizeKeydown(event) {
  if (dockCollapsed.value) return
  const step = event.shiftKey ? 0.05 : 0.02
  let next = null
  if (event.key === 'ArrowLeft') next = dockRatio.value - step
  else if (event.key === 'ArrowRight') next = dockRatio.value + step
  else if (event.key === 'Home') next = DOCK_DEFAULT_RATIO
  else if (event.key === 'End') next = dockLimits.value.max
  if (next == null) return
  event.preventDefault()
  if (applyDockRatio(next)) sendDockRatio(true)
}

// 只有「正在跑」才收成 56px 竖轨，把宽度全还给被测页面。启动中、暂停、失败、跑完都
// 展开——停住却只剩一条轨，用户根本不知道脚本卡在哪、为什么停。
const dockCollapsed = ref(false)
const railMode = computed(() => isDockWindow.value && dockCollapsed.value)
// 只有主动开过拼接才守护；否则每次打开调试页都去动别人的窗口，很讨厌。
let dockArmed = false
let dockTick = 0
// 见过活跃态才启用结束自动关闭：直接打开一条早就跑完的记录不该把窗口关掉。
let dockAutoCloseArmed = false

// 每个 run 只允许「首次拼接」把窗口提到前台一次，记在 sessionStorage 里：调试栏
// 刷新（包括 healBlankDock 的自动重载）不会再从用户手里抢一次焦点。
function claimDockRaise(id) {
  const key = 'ac-dock-raised-' + String(id || '').slice(0, 8)
  try {
    if (sessionStorage.getItem(key)) return false
    sessionStorage.setItem(key, '1')
    return true
  } catch (error) {
    return true
  }
}

function dockPayload() {
  return { run: runId.value, workspace: workspace.value, caseId: route.query.case }
}

// 由后端用 `--app` 起窗口：普通弹窗自带标签栏和地址栏，拼接缝上会横着一条浏览器
// 外壳。后端起不来（没有 Edge、非 Windows）时退回弹窗，功能还是能用，只是不好看。
async function openDock() {
  if (!runId.value) return
  syncDockRatioFromStorage()
  const url = dockUrl(router, dockPayload())
  // 主动点「拼接」是想看调试栏，不是想再收成一条；自动带出的那个窗口才默认收起。
  dockCollapsed.value = false
  dockOpening.value = true
  // 用户主动点「拼接」：这次允许把两块窗口提到前台（同一个 run 只记一次）。
  claimDockRaise(runId.value)
  try {
    const { data } = await api.openDockPanel(runId.value, url)
    if (data && data.found) {
      dockArmed = true
      pumpDock(0, true)
      return
    }
    const win = openDockWindow(url)
    if (!win) {
      ElMessage.warning('调试栏窗口被浏览器拦住了：允许本站弹窗后再点一次')
      return
    }
    dockWin.value = win
    win.focus()
    dockArmed = true
    pumpDock(0, true)
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    dockOpening.value = false
  }
}

// 浏览器是 suite setup 里才拉起来的：点「拼接」时它可能还没出现，也可能正在最大化。
// 找不到就退让重试 12 秒，之后交给轮询里的守护继续等——它一出现就会被摆进来。
function pumpDock(tries, forceRaise = false) {
  dockOpening.value = tries === 0
  api.debugDock(runId.value, dockRatio.value, dockCollapsed.value, forceRaise).then(({ data }) => {
    dockOpening.value = false
    // 首次/重试摆位可以校准实际比例，但用户已经手动拖过之后就不能拿旧响应盖回去。
    applyDockResponse(data, !dockUserAdjusted && !dockResizing.value)
    if (data && data.supported === false) {
      ElMessage.info('当前系统不支持窗口摆位，拼接用不了；可以在副屏上手动排一下')
      dockArmed = false
      return
    }
    if (data && data.found && data.panel) return
    // 首次拼接的 forceRaise 要一直带到真正摆好为止：浏览器是 suite setup 里才
    // 拉起来的，第一次调时它常常还没出现；摆好之后守护轮询就不再带 raise 了。
    if (tries < 24) setTimeout(() => pumpDock(tries + 1, forceRaise), 500)
  }).catch(() => {
    dockOpening.value = false
    // 开窗那几秒后端会撞上「窗口还没出来 / 还没登记」，一次失败就放弃的话，
    // 窗口留在边缘位置不再被摆回来。和「没找到」一样继续退让重试。
    if (tries < 24) setTimeout(() => pumpDock(tries + 1, forceRaise), 500)
  })
}

// 轮询 300ms 一次，摆位 1.5 秒一次就够：被 Maximize 撑大后最多 1.5 秒按回去，
// 又不至于每秒都去碰 SetWindowPos。守护只静默摆位（不带 raise），不抢前台。
// 只有「正在跑」才收起——那时用户要看被测页面。任何停下来的状态（暂停、失败、断点、
// 跑完）都自动展开：停住却只剩一条竖轨，用户根本不知道脚本卡在哪、为什么停。
//
// 但收起 / 展开会同时挪被测浏览器窗口（running 时浏览器铺满，停下来缩回 62%），
// 所以不能拿一次轮询的结果直接切：state.json 偶发读失败、或旧响应晚到，都可能让
// status 抖一拍（running → starting → running），浏览器窗口就会在两个尺寸之间来回跳。
// 这里只认稳定态，并且等 400ms 确认后才真正收起/展开；starting 这类过渡态直接忽略。
const DOCK_SETTLED_STATUSES = new Set(['running', 'paused', 'breakpoint', 'failed', 'done', 'stopped', 'timeout', 'error'])
let dockCollapseTimer = null
function cancelDockCollapse() {
  if (dockCollapseTimer) {
    clearTimeout(dockCollapseTimer)
    dockCollapseTimer = null
  }
}
watch(() => state.value.status, (status) => {
  if (!dockArmed || !isDockWindow.value) return
  if (!DOCK_SETTLED_STATUSES.has(status)) return
  const next = status === 'running'
  cancelDockCollapse()
  if (next === dockCollapsed.value) return
  dockCollapseTimer = setTimeout(() => {
    dockCollapseTimer = null
    if (!dockArmed || !isDockWindow.value) return
    const now = state.value.status
    if (!DOCK_SETTLED_STATUSES.has(now)) return
    setDockCollapsed(now === 'running')
  }, 400)
})

function guardDock() {
  // 只有调试栏窗口能决定收不收：主窗口的 dockCollapsed 是按开窗那一刻算的，
  // 之后没人更新它，拿它去守护就等于每 1.5 秒把窗口按回收起状态——而调试栏页面
  // 自己已经展开了，结果是窗口只露出最左一条、看着整片白（重新开始后就是这一出）。
  if (!dockArmed || !runId.value || !isDockWindow.value || dockResizing.value) return
  if (++dockTick % 5) return
  // 必须带上当前收起状态：不然守护每 1.5 秒把窗口按回展开，用户刚收起来又自己弹开。
  api.debugDock(runId.value, dockRatio.value, dockCollapsed.value)
    // 守护只同步实际可拖范围，不拿轮询响应覆盖用户刚拖到的比例。
    .then(({ data }) => applyDockResponse(data, false))
    .catch(() => {})
}

// 后端按 `AutoCase 调试栏 <run 前 8 位>` 找这个窗口，标题必须定死；用应用默认标题
// 的话，桌面上任何一个标签页都可能被当成调试栏摆走。用例名只作后缀，不影响前缀匹配，
// 但能让人在任务栏上认出这是哪条用例。
// 调试栏窗口偶尔会开成一片空白：进程在、URL 对、数据也正常，按一下 Ctrl+R 立刻恢复
// ——卡住的是首屏那一次渲染（路由进场动画把页面留在 opacity:0 是这个仓库的老毛病）。
// 这里兜一次：渲染完还没内容就自己重新加载，每个窗口只救一次，避免真出错时无限刷新。
function healBlankDock() {
  if (!isDockWindow.value) return
  setTimeout(() => {
    const shell = document.querySelector('.rd-page, .rd-rail')
    const box = shell ? shell.getBoundingClientRect() : null
    const opacity = shell ? Number(getComputedStyle(shell).opacity) : 0
    if (box && box.width > 10 && box.height > 10 && opacity > 0.05) return
    if (sessionStorage.getItem('ac-dock-heal')) return
    sessionStorage.setItem('ac-dock-heal', '1')
    window.location.reload()
  }, 900)
}

// 在 setup 里就排好，不等 onMounted：挂载流程里任何一步抛错，兜底都还得在。
healBlankDock()

function syncDockTitle() {
  if (!isDockWindow.value) return
  const key = runId.value.slice(0, 8)
  const name = state.value.test
  document.title = name ? `AutoCase 调试栏 ${key} · ${name}` : `AutoCase 调试栏 ${key}`
}

// 收起 / 展开：后端移窗口（窗口宽度不变，只把左边界推出屏 / 推回来），页面这边换布局。
// 先切本地状态再发请求：窗口位移动画有延迟，等接口回来才换布局会先看到半截空白。
async function setDockCollapsed(next) {
  if (dockCollapsed.value === next) return
  dockCollapsed.value = next
  try {
    const { data } = await api.debugDock(runId.value, dockRatio.value, next)
    applyDockResponse(data, false)
  } catch (error) {
    // 失败不回滚：回滚会让「页面按收起排版、窗口其实已经展开」——整页只剩一条竖轨，
    // 看起来就是白屏。摆位是幂等的，下一轮 guardDock 会带着同一个意图重发，自己会好。
  }
}

function toggleDock() {
  setDockCollapsed(!dockCollapsed.value)
}

// 「重新开始」建的是一个新的 run：旧的调试栏窗口对着旧 run，已经没用了。
// 主界面要关旧窗、开一个新窗；正在调试栏窗口里点的，窗口不换，把标题和后端登记
// 换绑到新 run 上再重新摆位。两种情况都要保证停住时有工具栏可点。
async function reattachDock(oldId, newId) {
  syncDockRatioFromStorage()
  if (isDockWindow.value) {
    // 标题要在路由换完之后再改：syncDockTitle 读的是 runId 这个 computed。
    syncDockTitle()
    if (oldId && oldId !== newId) {
      await api.rebindDockPanel(newId, oldId).catch(() => {})
    }
    dockCollapsed.value = state.value.status === 'running'
    // 「重新开始」是用户主动点的：新 run 的第一次拼接允许提到前台一次。
    claimDockRaise(newId)
    pumpDock(0, true)
    return
  }
  if (oldId && oldId !== newId) {
    api.closeDockPanel(oldId).catch(() => {})
    api.undockDebug(oldId).catch(() => {})
  }
  if (dockWin.value && !dockWin.value.closed) {
    dockWin.value.close()
    dockWin.value = null
  }
  const url = dockUrl(router, {
    run: newId, workspace: workspace.value, caseId: route.query.case,
  })
  dockOpening.value = true
  try {
    const { data } = await api.openDockPanel(newId, url)
    if (data && data.found) {
      dockArmed = true
      dockCollapsed.value = state.value.status === 'running'
      claimDockRaise(newId)
      pumpDock(0, true)
      return
    }
    const win = openDockWindow(url)
    if (win) {
      dockWin.value = win
      win.focus()
      dockArmed = true
      dockCollapsed.value = state.value.status === 'running'
      claimDockRaise(newId)
      pumpDock(0, true)
    }
  } catch (error) {
    // 工具栏起不来不该挡住调试本身：主界面照样能单步。
  } finally {
    dockOpening.value = false
  }
}

function closeDock() {
  const id = runId.value
  dockArmed = false
  dockAutoCloseArmed = false
  cancelDockCollapse()
  api.closeDockPanel(id).catch(() => {})
  api.undockDebug(id).catch(() => {})
  // --app 窗口不是 window.open 开的，close 可能被拒；上面那条终止进程才是主路径，
  // 这里只是收一下同源弹窗。
  window.close()
}

// 跑到终态后调试栏窗口没有留下来的意义：被测浏览器已经关闭，屏上光剩右栏很怪。
// 自动关掉的范围：正常跑完 / 手动停止 / 超时 / 进程异常退出；失败(failed)和暂停/断点
// 都保留窗口——那几种情况下用户还要看现场、点继续或 AI 分析。
const AUTO_CLOSE_STATUSES = ['done', 'stopped', 'timeout', 'error']
// 失败但浏览器还开着要保留现场；失败后继续跑完收尾、浏览器已关闭时，
// 这次调试也已经结束，调试栏应该和被测窗口一起收掉。
function isRunEnded() {
  const status = state.value.status
  return AUTO_CLOSE_STATUSES.includes(status)
    || (status === 'failed' && state.value.browser === 'closed')
}

function maybeCloseFinishedDock() {
  const dockOn = isDockWindow.value || dockArmed || !!dockWin.value
  if (!dockOn) return
  if (!isRunEnded()) {
    // paused / breakpoint / failed / running / starting 都算还在用，标记为“结束要关”。
    dockAutoCloseArmed = true
    return
  }
  if (!dockAutoCloseArmed) return
  dockAutoCloseArmed = false
  dockArmed = false
  const id = runId.value
  api.closeDockPanel(id).catch(() => {})
  api.undockDebug(id).catch(() => {})
  if (dockWin.value && !dockWin.value.closed) dockWin.value.close()
  dockWin.value = null
}

// 后置执行期间没有单步闸门，暂停命令不会生效；单独标出来，界面改成「后置执行中」并禁用暂停键。
const runningStage = computed(() => state.value.status === 'running' && !!state.value.stage)
const stageRunText = computed(() => {
  const stage = state.value.stage || ''
  if (stage.endsWith('teardown')) return '后置执行中'
  if (stage.endsWith('setup')) return '前置执行中'
  return ''
})
const finished = computed(isRunEnded)

// ---------- AI 分析 ----------
// 失败横幅右边那个按钮：把这一行的现场（错误、脚本原文、失败截图）交给模型，
// 只出结论和改法，不写脚本——但现场还活着时模型能调只读页面工具查真实元素、验证定位。
// 模型用「录制时选的那个」：后端从生成记录里取，取不到再回落设置里的默认模型。
const analysis = computed(() => state.value.analysis || null)
const analyzing = ref(false)
// 诊断内容默认收在当前窗口的浮层里，页面打开时先让代码区完整显示。
const analysisOpen = ref(false)
// 结果浮窗的页签：'report' 测试报告 / 'ai' AI 分析。只有失败时才有 AI 页签（见 activeTab）。
const dialogTab = ref('report')
const aiDialogEl = ref(null)
let aiOverlayTrigger = null
const shotViewer = ref({ open: false, urls: [], index: 0 })
let shotViewerTrigger = null
// 依据和代码改法默认收起来：面板上只留「报错什么意思 / 为什么 / 怎么改」三行。
// 想看证据（比如想确认那 518ms 是不是等待没生效）再点开。
const aiDetailOpen = ref(false)
const CONF_TEXT = { high: '高', medium: '中', low: '低' }
const confidenceText = computed(() => CONF_TEXT[analysis.value?.confidence] || '')
// 四段按固定顺序展示：报错翻译、出错位置、原因分析、推荐改法。
// 老记录只有 detail/reason，取不到新字段时退回旧字段，历史分析不会变成一片空白。
const errorMeaning = computed(() => (analysis.value?.error_meaning || analysis.value?.detail || '').trim())
const causeText = computed(() => (analysis.value?.cause || analysis.value?.reason || '').trim())
const loc = computed(() => analysis.value?.location || null)
const locLine = computed(() => {
  const item = loc.value
  if (!item) return ''
  if (item.line) return `第 ${item.line} 行`
  if (item.kw_start) {
    return item.kw_end && item.kw_end !== item.kw_start
      ? `关键字第 ${item.kw_start}~${item.kw_end} 行`
      : `第 ${item.kw_start} 行`
  }
  return '行号未定位'
})
// 出错行在资源文件里时，再补一句「用例第几行在调它」——改脚本要先找到调用处。
const locCall = computed(() => {
  const item = loc.value
  if (!item || item.in_case || !item.case_line) return ''
  return `用例第 ${item.case_line} 行调用`
})
const canJumpToFailureLine = computed(() => {
  const item = loc.value
  return !!(item && (item.line || item.kw_start))
})
// AI 文本里最值得一眼看到的词：界面和脚本里的关键字、变量、定位、提示原文。
// 只做「转义后再包一层 span」，不解析 Markdown/HTML，模型输出的标签不会生效。
function escapeText(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}
// 关键字名（Click Element / Input Text / Wait Until ... 这些 SeleniumLibrary 常见词）、
// Robot 变量、XPath 定位。只认固定词表，避免把普通英文单词加粗；
// 匹配对象是转义后的文本，所以 &{x} 在这里是 &amp;{x}。
const AI_KEYWORDS = [
  'Click Element', 'Click Link', 'Click Button', 'Click Image', 'Double Click Element',
  'Input Text', 'Input Password', 'Press Keys', 'Press Key', 'Select Checkbox',
  'Unselect Checkbox', 'Select From List By Value', 'Select From List By Label',
  'Select From List By Index', 'Wait Until Element Is Visible',
  'Wait Until Element Is Not Visible', 'Wait Until Element Contains',
  'Wait Until Element Is Enabled', 'Wait Until Element Is Not Enabled',
  'Wait Until Page Contains', 'Wait Until Page Contains Element',
  'Wait Until Page Does Not Contain', 'Wait Until Keyword Succeeds',
  'Element Should Be Visible', 'Element Should Not Be Visible', 'Element Should Contain',
  'Element Should Not Contain', 'Element Text Should Be', 'Element Should Be Enabled',
  'Element Should Be Disabled', 'Element Should Be Focused', 'Element Attribute Value Should Be',
  'Page Should Contain Element', 'Page Should Not Contain Element', 'Get Text', 'Get Value',
  'Get Element Attribute', 'Scroll Element Into View', 'Drag And Drop', 'Mouse Over', 'Focus',
  'Run Keyword If', 'Run Keyword And Return Status', 'Run Keyword And Ignore Error',
  'Run Keywords', 'Open Browser', 'Close Browser', 'Close All Browsers',
  'Maximize Browser Window', 'Capture Page Screenshot', 'Go To', 'Sleep', 'Set Selenium Speed',
  'Set Selenium Implicit Wait', 'Set Selenium Timeout',
  'Register Keyword To Run On Failure', 'Switch Window', 'Switch Frame',
  'Input Text Into Alert', 'Choose File'
].map(word => word.replace(/ /g, '\\s+')).join('|')
const KEYWORD_RE = new RegExp(
  '(\\$\\{[^}]{1,60}\\}|&amp;\\{[^}]{1,60}\\}|@\\{[^}]{1,60}\\}|\\b(?:'
    + AI_KEYWORDS
    + ')\\b|//(?:tbody|html|div|span|button|input|a|li|ul|tr|td|i|label|select|option)\\b[^\\s，。；、"\'<>]{2,})',
  'g'
)
function prettyAiText(raw) {
  const text = String(raw || '')
  if (!text) return ''
  const esc = escapeText(text)
  return esc
    .replace(KEYWORD_RE, (match) => `<b class="rd-kw">${match}</b>`)
    .replace(/(「[^」]{1,40}」)/g, '<b class="rd-quote">$1</b>')
}
const errorMeaningHtml = computed(() => prettyAiText(errorMeaning.value))
const causeHtml = computed(() => prettyAiText(causeText.value))
// 失败瞬间探测（listener 写 probe.json，后端随 /debug/<id> 轮询带回）：
// 压成一行说明原定位在失败那一刻命中几个、是否可见/被遮挡。
const probe = computed(() => state.value.probe || analysis.value?.probe || null)
const probeFacts = computed(() => {
  const item = probe.value
  if (!item) return ''
  if (!item.ok) return item.error ? `探测不可用：${item.error}` : ''
  const count = item.count
  let text = count === 0 ? '原定位命中 0 个' : `原定位命中 ${count} 个`
  if (count === 1) {
    const match = (item.matches || [])[0] || {}
    if (match.visible === false) {
      text += ' · 不可见'
    } else {
      text += ' · 可见'
      if (match.covered === true) {
        text += match.covered_by ? ` · 被 ${match.covered_by} 遮挡` : ' · 被遮挡'
      } else if (match.enabled === false) {
        text += ' · 不可用'
      }
    }
  } else if (count > 1) {
    text += ' · 不唯一'
  }
  return text
})
const probeFactsHtml = computed(() => prettyAiText(probeFacts.value))
// 失败前页面弹出过的提示（listener 在页面里采集）：截图看不到时也能还原业务报错。
const toastFacts = computed(() => {
  const list = probe.value?.toasts
  if (!Array.isArray(list) || !list.length) return ''
  // 同一条提示可能弹多次（重复点击保存），只看最近几条并去重。
  const seen = new Set()
  const picked = []
  for (const item of list.slice(-3).reverse()) {
    if (!item || !item.text || seen.has(item.text)) continue
    seen.add(item.text)
    picked.unshift(item)
  }
  return picked.map(item => {
    const where = item.step_no ? `（第 ${item.step_no} 步${item.keyword ? ' ' + item.keyword : ''}）` : ''
    return `「${item.text}」${where}`
  }).join('；')
})
const toastFactsHtml = computed(() => prettyAiText(toastFacts.value))
// 固定枚举的诊断标签（后端按探测事实 + AI 分类映射），颜色按 tag_kind 分大类。
const diagnosisTag = computed(() => (analysis.value?.tag || '').trim())
const diagnosisKind = computed(() => (analysis.value?.tag_kind || '').trim())
const diagnosisTagClass = computed(() => (diagnosisKind.value ? `is-${diagnosisKind.value}` : ''))
const rawErrorText = computed(() => String(state.value.error || '').trim() || '这一步执行失败')
const diagTagText = computed(() => diagnosisTag.value || String(analysis.value?.category || '').trim())
// 后端在跑分析时按钮也要转：POST 立刻返回（202），只靠 analyzing 会一秒就停，
// 看起来像点了个寂寞。
const analysisRunning = computed(() => analysis.value?.status === 'running')
const analysisLive = computed(() => analyzing.value || analysisRunning.value)
const localAnalysisStartedAt = ref(0)
const analysisClockNow = ref(Date.now())
let analysisClockTimer = null

function analysisStartedMs(value) {
  const raw = String(value || '').trim()
  if (!raw) return 0
  const normalized = raw.includes('T') ? raw : raw.replace(' ', 'T')
  const ms = Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(normalized) ? normalized : normalized + 'Z')
  return Number.isFinite(ms) ? ms : 0
}

const analysisLiveStartMs = computed(() => analysisStartedMs(analysis.value?.started_at) || localAnalysisStartedAt.value)
const analysisLiveElapsedText = computed(() => {
  if (!analysisLive.value) return ''
  const start = analysisLiveStartMs.value
  if (!start) return ''
  const seconds = Math.max(0, Math.floor((analysisClockNow.value - start) / 1000))
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}分${String(seconds % 60).padStart(2, '0')}秒`
})
const analysisLiveProgress = computed(() => {
  const text = String(analysis.value?.progress || '').trim()
  if (text) return text
  if (analyzing.value && !analysis.value) return '正在提交失败现场，准备分析…'
  return '模型正在阅读报错、脚本上下文和失败截图；需要时会直接查询当前页面…'
})
// 「读取现场」这一步实际不到 1 秒就做完了，一打开就全绿用户根本看不出流程。
// 至少演满 2 秒再打勾——这是给人看的节奏，不影响任何真实耗时。
// 从「前端第一次看到分析开始跑」起算，而不是 started_at：后者是秒级时间戳
// （被截掉小数秒），拿它算 2 秒会提前 0~1 秒打勾。
const ANALYSIS_READ_MIN_MS = 2000
const analysisLiveSeenAt = ref(0)
const analysisReadDone = computed(() => {
  if (!analysisLive.value || !analysisLiveSeenAt.value) return false
  return analysisClockNow.value - analysisLiveSeenAt.value >= ANALYSIS_READ_MIN_MS
})
const analysisPageLookupDone = computed(() => {
  const text = String(analysis.value?.progress || '').trim()
  return text.startsWith('已拿到页面查询结果') || !!((analysis.value?.tool_calls || []).length)
})

function syncAnalysisClock(active) {
  if (active) {
    analysisClockNow.value = Date.now()
    if (!analysisClockTimer) {
      analysisLiveSeenAt.value = Date.now()
      // 250ms 一跳：秒数显示不受影响，但「读取现场」2 秒打勾能卡在 2.0~2.25s，
      // 不用等下一个整秒。
      analysisClockTimer = setInterval(() => { analysisClockNow.value = Date.now() }, 250)
    }
    return
  }
  if (analysisClockTimer) {
    clearInterval(analysisClockTimer)
    analysisClockTimer = null
  }
}
watch(analysisLive, active => syncAnalysisClock(active), { immediate: true })

const analysisActionText = computed(() => {
  if (analyzing.value || analysisRunning.value) return '分析中…'
  if (analysis.value?.status === 'done') return '查看分析'
  if (analysis.value?.status === 'failed') return '重试分析'
  return 'AI 分析'
})

function showAnalysisOverlay() {
  if (!analysisOpen.value) {
    const active = document.activeElement
    aiOverlayTrigger = active && typeof active.focus === 'function' ? active : null
  }
  analysisOpen.value = true
  nextTick(() => aiDialogEl.value?.focus?.())
}

// 报错原文要能选中复制：拖选文字时别顺手把结果浮窗点开。
function onResultErrorClick() {
  const sel = window.getSelection ? String(window.getSelection() || '') : ''
  if (sel) return
  openReport()
}

function closeAnalysisOverlay() {
  if (!analysisOpen.value) return
  analysisOpen.value = false
  const trigger = aiOverlayTrigger
  aiOverlayTrigger = null
  nextTick(() => {
    if (trigger && document.contains(trigger)) trigger.focus?.()
  })
}

// 非模态浮窗：不再把 Tab 困在浮窗里（要能 Tab 到页面上的编辑 / 保存按钮），
// 只有焦点在浮窗内按 Esc 才收起。
function onAiDialogKeydown(event) {
  if (event.key !== 'Escape') return
  if (shotViewer.value.open) return
  event.stopPropagation()
  closeAnalysisOverlay()
}

// ---------- AI 浮窗拖动（非模态） ----------
// 偏移作用在外层 .rd-ai-pos 上：不跟进场动画的 transform 打架，也不改浮窗自身尺寸。
const aiPos = ref({ x: 0, y: 0 })
const aiDragging = ref(false)
const aiPosStyle = computed(() => (
  aiPos.value.x || aiPos.value.y
    ? { transform: `translate(${aiPos.value.x}px, ${aiPos.value.y}px)` }
    : null
))
let aiDrag = null

function startAiDrag(event) {
  if (isDockWindow.value) return
  if (event.button !== 0) return
  const target = event.target
  // 标题栏里的按钮（重新分析 / 关闭）不触发拖动。
  if (target && target.closest && target.closest('button, a, input, textarea, select, [role="button"]')) return
  const dialog = aiDialogEl.value
  if (!dialog) return
  aiDrag = {
    startX: event.clientX,
    startY: event.clientY,
    baseX: aiPos.value.x,
    baseY: aiPos.value.y,
  }
  aiDragging.value = true
  window.addEventListener('mousemove', onAiDragMove)
  window.addEventListener('mouseup', endAiDrag)
  event.preventDefault()
}

function onAiDragMove(event) {
  if (!aiDrag) return
  const dialog = aiDialogEl.value
  if (!dialog) return
  const rect = dialog.getBoundingClientRect()
  // 无偏移时的矩形（居中位置），拿它算夹取边界，拖到哪都不会出视口。
  const baseLeft = rect.left - aiPos.value.x
  const baseTop = rect.top - aiPos.value.y
  let x = aiDrag.baseX + (event.clientX - aiDrag.startX)
  let y = aiDrag.baseY + (event.clientY - aiDrag.startY)
  const minX = 8 - baseLeft
  const maxX = window.innerWidth - 8 - baseLeft - rect.width
  x = maxX >= minX ? Math.min(Math.max(x, minX), maxX) : minX
  // 纵向也要整个留在视口里：浮窗本来就和视口差不多高时拖不动，而不是把底部按钮拖出去。
  const minY = 8 - baseTop
  const maxY = window.innerHeight - 8 - baseTop - rect.height
  y = maxY >= minY ? Math.min(Math.max(y, minY), maxY) : minY
  aiPos.value = { x, y }
}

function endAiDrag() {
  aiDrag = null
  aiDragging.value = false
  window.removeEventListener('mousemove', onAiDragMove)
  window.removeEventListener('mouseup', endAiDrag)
}

// 窗口尺寸变了（比如从拼接切回整屏）：偏移可能把浮窗留在视口外，直接回到居中。
function resetAiPos() {
  if (!aiPos.value.x && !aiPos.value.y) return
  aiPos.value = { x: 0, y: 0 }
}

function openOrRunAnalysis() {
  dialogTab.value = 'ai'
  showAnalysisOverlay()
  if (!analysis.value || analysis.value.status === 'failed') analyzeFailure()
}
// 依据 / 代码改法只在「真有东西」时才给入口：模型经常两样都不给。
const codeFixes = computed(() => (analysis.value?.fixes || [])
  .filter(fix => fix.before || fix.after || fix.where))
const hasDeep = computed(() => !!((analysis.value?.evidence || []).length || codeFixes.value.length))
const deepLabel = computed(() => {
  const parts = []
  const n = (analysis.value?.evidence || []).length
  if (n) parts.push(`依据 ${n} 条`)
  if (codeFixes.value.length) parts.push('脚本改法')
  return parts.join(' · ') || '详情'
})
// 分析时用的那张失败截图。后端只回相对运行目录的路径，这里拼成产物地址
// （和运行记录页同一个读图接口，<img> 能直接用）。
// 老的分析结果没有 shot 字段，退回 state.shot——不然重分析之前面板上什么都不显示。
const shotUrl = computed(() => {
  const rel = analysis.value?.shot || state.value?.shot || ''
  return rel && runId.value ? api.testRunArtifactUrl(runId.value, rel) : ''
})
// 产物只留最近 20 次运行：老运行的截图已经被清掉了，别在头行留一个破图标。
const shotBroken = ref(false)
watch(shotUrl, () => { shotBroken.value = false })
const shotTip = computed(() => (analysis.value?.vision === false
  ? '失败时的画面。当前模型没有开启图片输入，这次结论只依据文字'
  : '失败时的画面，AI 分析参考的就是这一张；点击在当前窗口查看大图'))
// 后端只给失败瞬间这一张（老记录可能还带步骤图），这里拼成可点的缩略图。
const aiShots = computed(() => {
  const list = analysis.value?.shots
  if (!Array.isArray(list) || !list.length || !runId.value) return []
  const blind = analysis.value?.vision === false
  return list.filter(item => item && item.path).slice(0, 4).map(item => ({
    ...item,
    url: api.testRunArtifactUrl(runId.value, item.path),
    tip: `${item.label || '截图'}${item.step_name ? ` · ${item.step_name}` : ''}`
      + (blind ? '（当前模型没有开启图片输入，这次结论只依据文字）' : '；AI 分析参考的就是这张画面，点击在当前窗口查看大图'),
  }))
})
function openShotViewer(index = 0) {
  const urls = aiShots.value.length
    ? aiShots.value.map(item => item.url)
    : (shotUrl.value && !shotBroken.value ? [shotUrl.value] : [])
  if (!urls.length) return
  const safeIndex = Math.max(0, Math.min(Number(index) || 0, urls.length - 1))
  shotViewerTrigger = document.activeElement
  shotViewer.value = { open: true, urls, index: safeIndex }
}

function closeShotViewer() {
  shotViewer.value = { open: false, urls: [], index: 0 }
  const trigger = shotViewerTrigger
  shotViewerTrigger = null
  nextTick(() => {
    if (trigger && document.contains(trigger)) trigger.focus?.()
  })
}
const toolCallsTip = computed(() => (analysis.value?.tool_calls || [])
  .map((item) => (item.tool === 'find_elements' ? '查页面元素'
    : item.tool === 'get_candidates' ? '生成并验证候选定位'
      : item.tool === 'check_locator' ? '验证定位' : item.tool))
  .join(' → '))
const analysisHint = computed(() => (analyzing.value || analysisRunning.value
  ? '正在分析，别重复点'
  : '让模型看这一步的错误、脚本原文和失败瞬间截图；页面还在时会直接查元素、验证定位，给出原因和可一键执行的改法'))

// ---------- AI 改法：结构化 patch 的展示与执行 ----------
// 只有带 patch（文件 + 行 + 原文/新内容）的改法才可执行；执行走 /apply-fix，
// 后端重新读文件核对 before、备份、语法校验，前端只传序号，不能构造任意修改。
const applyingFix = ref(-1)
const canApplyFix = computed(() => ['failed', 'paused', 'breakpoint', 'done', 'stopped']
  .includes(state.value.status))
const applyHint = computed(() => {
  if (!canApplyFix.value) return '调试正在执行，先暂停或停止再改'
  if (editing.value && dirty.value) return '当前有未保存的编辑草稿，先保存或取消编辑再执行'
  return '按这条改法修改文件（自动备份，可撤销；改完可重新开始调试生效）'
})
// 一个 edit 的 diff 行：before 只对 replace 有；after 对 replace/insert 都有。
function patchLines(edit, side) {
  const text = side === 'before' ? (edit.kind === 'insert' ? '' : edit.before) : edit.after
  if (text == null || text === '') return []
  return String(text).replace(/\r\n/g, '\n').split('\n')
}
function patchAfterLine(edit, li) {
  if (edit.kind === 'insert') return ''
  return (edit.line || 0) + li
}
function patchPosition(patch) {
  const edits = patch.edits || []
  if (!edits.length) return ''
  const first = edits[0]
  const last = edits[edits.length - 1]
  if (first.kind === 'insert' && first.line === 0) return '插到文件最前'
  const parts = []
  for (const edit of edits) {
    if (edit.kind === 'insert') {
      parts.push(edit.line ? `第 ${edit.line} 行后插入` : '插到文件最前')
    } else if (edit.end_line && edit.end_line !== edit.line) {
      parts.push(`第 ${edit.line}~${edit.end_line} 行`)
    } else {
      parts.push(`第 ${edit.line} 行`)
    }
  }
  return parts.length <= 2 ? parts.join('、') : `${parts[0]} 等 ${parts.length} 处`
}
// 动作型改法（copy_file / install_library）的摘要文案。
function actionSummary(action) {
  if (!action) return ''
  if (action.kind === 'copy_file') return `${action.from} → ${action.to}`
  if (action.kind === 'install_library') {
    if (action.source) return action.source
    return `${action.name}${action.version ? `==${action.version}` : ''}`
  }
  return action.kind || ''
}
function actionDetail(action) {
  if (!action) return ''
  if (action.kind === 'copy_file') {
    return `把工作区里的 ${action.from} 复制到 ${action.to}（覆盖前自动备份，可撤销）`
  }
  if (action.kind === 'install_library') {
    return `用工作区 venv 执行 pip install ${actionSummary(action)}（失败不会标记成功；可撤销时自动卸载）`
  }
  return ''
}
// 执行/撤销后刷新代码视图：改的是用例文件刷新 codeLines，改的是资源文件清缓存重拉。
async function refreshAfterFix(file) {
  if (!file) return
  // venv / site-packages 里的文件不在当前代码视图里，不用刷新。
  if (file.startsWith('venv/') || file.startsWith('.venv/') || file.includes('/site-packages/')) return
  if (file === state.value.file) {
    await loadCode()
  } else {
    const next = { ...frameCode.value }
    delete next[file]
    frameCode.value = next
    await loadFrameCode(file)
  }
}
function applyFixSummary(fix) {
  if (fix.action) {
    if (fix.action.kind === 'copy_file') return `复制文件：\n${fix.action.from} → ${fix.action.to}`
    return `安装库（工作区 venv）：\n${actionSummary(fix.action)}`
  }
  const patch = fix.patch || {}
  const lines = (patch.edits || []).map(edit => (
    edit.kind === 'insert'
      ? (edit.line ? `第 ${edit.line} 行后插入 ${patchLines(edit, 'after').length} 行` : '在文件最前插入')
      : (edit.end_line && edit.end_line !== edit.line
        ? `第 ${edit.line}~${edit.end_line} 行替换为 ${patchLines(edit, 'after').length} 行`
        : `第 ${edit.line} 行改为新内容`)
  ))
  return `${patch.file}\n${lines.join('\n')}`
}
async function applyFix(index, fix) {
  if (applyingFix.value >= 0 || !runId.value) return
  if (!canApplyFix.value) {
    ElMessage.warning('调试正在执行，先暂停或停止再改')
    return
  }
  if (editing.value && dirty.value) {
    ElMessage.warning('当前有未保存的编辑草稿，先保存或取消编辑再执行')
    return
  }
  const confirmText = fix.action
    ? `将执行：\n${applyFixSummary(fix)}\n\n执行前会自动备份（安装库会记录新增包，便于撤销）。`
    : `将修改文件：\n${applyFixSummary(fix)}\n\n执行前会自动备份；改坏了可以撤销。`
  try {
    await ElMessageBox.confirm(
      confirmText,
      fix.action ? '执行 AI 环境修改' : '执行 AI 改法',
      { type: 'warning', confirmButtonText: '执行修改', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  applyingFix.value = index
  try {
    const { data } = await api.applyDebugFix(runId.value, index)
    if (data && data.analysis) state.value = { ...state.value, analysis: data.analysis }
    const target = (fix.patch && fix.patch.file) || (fix.action && fix.action.to) || ''
    // 正在编辑的就是这个文件：磁盘已被改，编辑草稿作废，退出编辑态并重新加载。
    if (editing.value && editFile.value === target) {
      editing.value = false
      editTarget.value = ''
      draft.value = ''
      editOrig.value = ''
    }
    await refreshAfterFix(target)
    if (fix.action) {
      ElMessage.success(fix.action.kind === 'copy_file'
        ? `已复制到 ${fix.action.to}，重新开始调试后生效`
        : `已安装 ${actionSummary(fix.action)}，重新开始调试后生效`)
    } else {
      ElMessage.success(`已修改 ${baseName(target)}，重新开始调试后生效`)
    }
    const restartMsg = fix.action
      ? '已按 AI 改法完成环境修改。现在重新开始调试以应用修改吗？'
      : '已按 AI 改法修改并校验通过。现在重新开始调试以应用修改吗？'
    const restartNow = await askRestartAfterSave(restartMsg)
    if (restartNow) await restart({ keepBreaks: false })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    applyingFix.value = -1
  }
}
async function revertFix(index) {
  if (applyingFix.value >= 0 || !runId.value) return
  if (!canApplyFix.value) {
    ElMessage.warning('调试正在执行，先暂停或停止再改')
    return
  }
  const preview = (state.value.analysis?.fixes || [])[index] || {}
  const confirmText = preview.action
    ? `撤销这条动作改法？${preview.action.kind === 'install_library' ? '会卸载本次安装的包。' : '会恢复/删除复制过去的目标。'}`
    : '把文件恢复成执行这条改法之前的内容？执行后新改的内容会丢。'
  try {
    await ElMessageBox.confirm(
      confirmText,
      '撤销 AI 改法',
      { type: 'warning', confirmButtonText: '撤销修改', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  const fix = preview
  applyingFix.value = index
  try {
    const { data } = await api.revertDebugFix(runId.value, index)
    if (data && data.analysis) state.value = { ...state.value, analysis: data.analysis }
    const target = (fix.patch && fix.patch.file) || (fix.applied && fix.applied.path)
      || (fix.action && fix.action.to) || ''
    await refreshAfterFix(target)
    ElMessage.success(fix.action ? `已撤销：${fix.label || '动作'}` : '已恢复到修改前，重新开始调试可生效')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    applyingFix.value = -1
  }
}
// 保存/执行成功后问一次：立即重新开始调试，还是稍后手动开始。
async function askRestartAfterSave(message, title = '保存成功') {
  try {
    await ElMessageBox.confirm(message, title, {
      type: 'success',
      confirmButtonText: '立即重新开始',
      cancelButtonText: '稍后手动开始',
      distinguishCancelAndClose: true,
    })
    return true
  } catch {
    return false
  }
}

async function analyzeFailure() {
  if (analyzing.value || analysisRunning.value || !runId.value) return
  localAnalysisStartedAt.value = Date.now()
  analysisClockNow.value = localAnalysisStartedAt.value
  analyzing.value = true
  dialogTab.value = 'ai'
  showAnalysisOverlay()
  aiDetailOpen.value = false
  try {
    const { data } = await api.analyzeDebugRun(runId.value)
    // 后端立刻回「运行中」的快照，先摆上去：按钮转着、界面什么都不变会让人以为没点到。
    if (data) state.value = { ...state.value, analysis: data }
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    analyzing.value = false
  }
}

// ---------- 自愈 Agent：任务书 → 自动修复 → 重跑验证 → 定稿 / 回滚 ----------
// 任务书只读：点「生成任务书」不改文件；确认「执行修复」后由后端 agent 线程
// 备份 → 应用 → 审查（只提示）→ 重跑失败用例；一份任务书只执行一次，
// 通过或原问题已解决但仍有新失败则保留修改，原问题未解决 / 取消 / 异常自动回滚。
// 前端只负责展示与轮询：任务状态落在后端 JSON 里，刷新页面按 run 重新加载。
const fixTasks = ref([])
const activeTaskId = ref('')
const taskBusy = ref('')
const taskNote = ref('')
const taskExpanded = ref({})
// 用户点过「保留修复」的任务：只在当前页面会话里从右下角入口隐藏，不改后端记录。
const keptTaskIds = ref([])
let taskPollTimer = null
let tasksForRun = ''
// 「按你的想法修」：用户自己写修复需求 → AI 生成任务书（只读，确认后走同一条自愈管线）。
const requestText = ref('')
const requestBusy = ref(false)
const requestAnswer = ref('')
const requestError = ref('')
function onRequestInput() {
  requestError.value = ''
  requestAnswer.value = ''
}

const TASK_TERMINAL = ['passed', 'rolled_back', 'cancelled', 'applied_unverified', 'fixed_with_followup', 'failed']
const TASK_STATUS_TEXT = {
  draft: '待确认', running: '执行中', passed: '已通过', rolled_back: '已回滚',
  cancelled: '已取消', applied_unverified: '未验证', fixed_with_followup: '修复已生效', failed: '失败',
}
const TASK_STEPS = [
  { key: 'backup', label: '备份' },
  { key: 'apply', label: '应用修改' },
  { key: 'review', label: '审查改动' },
  { key: 'verify', label: '运行验证' },
  { key: 'done', label: '判定' },
]
const TASK_STAGE_INDEX = { backup: 0, apply: 1, review: 2, verify: 3, revise: 3, done: 4 }

const activeTask = computed(() => fixTasks.value.find(t => t.id === activeTaskId.value) || null)
// 弹窗收起后仍留一个右下角入口：优先执行中的，其次待确认的，最后是最近一次终态结果。
const minimizedTask = computed(() => {
  if (activeTaskId.value || !fixTasks.value.length) return null
  const live = fixTasks.value.filter(t => !keptTaskIds.value.includes(t.id))
  if (!live.length) return null
  const running = live.filter(t => t.status === 'running')
  if (running.length) return running[running.length - 1]
  const drafts = live.filter(t => t.status === 'draft')
  if (drafts.length) return drafts[drafts.length - 1]
  return live[live.length - 1]
})
// 验证重跑一开始旧调试现场（浏览器）就被收掉了；旧 run 的 state.json 仍是 failed/browser=open，
// 靠任务记录判断「是否已经接管」，免得横幅继续说「浏览器窗口还开着」。
const healVerifyStarted = computed(() => fixTasks.value.some(t =>
  (t.attempts || []).some(a => a.run)
  || (t.status === 'running' && t.progress && t.progress.stage === 'verify')
  || ['passed', 'applied_unverified', 'fixed_with_followup'].includes(t.status)))
const canContinueFailed = computed(() => state.value.status === 'failed'
  && state.value.browser !== 'closed' && !healVerifyStarted.value)
const canPlay = computed(() => {
  if (state.value.status === 'running') return !runningStage.value
  if (state.value.status === 'failed') return canContinueFailed.value
  return ['paused', 'breakpoint'].includes(state.value.status)
})
const canStep = computed(() => ['paused', 'breakpoint'].includes(state.value.status)
  || (state.value.status === 'failed' && canContinueFailed.value))
const canStop = computed(() => !finished.value && state.value.status !== 'starting')
const playTitle = computed(() => {
  if (state.value.status === 'failed') return canContinueFailed.value ? '继续执行脚本' : '调试已结束'
  if (state.value.status === 'running') return runningStage.value ? (stageRunText.value || '执行中') : '暂停'
  return '继续'
})

function isTaskTerminal(status) { return TASK_TERMINAL.includes(status) }
function taskStatusText(status) { return TASK_STATUS_TEXT[status] || status || '' }
// 一条改法可能先后生成多份任务书（回滚后「再试一次」）：列表行上的徽标取最新一份。
function taskOfFix(index) {
  const list = fixTasks.value.filter(t => t.fix_index === index)
  return list.length ? list[list.length - 1] : null
}
const taskHint = computed(() => {
  if (!canApplyFix.value) return '调试正在执行，先暂停或停止再生成任务书'
  if (editing.value && dirty.value) return '当前有未保存的编辑草稿，先保存或取消编辑再生成'
  return '生成任务书：先看真实 diff 和验证方式，确认后才改文件'
})
// 「按你的想法修」：分析完成后才显示输入框；调试在跑或有未保存草稿时不能生成。
const canRequestTask = computed(() => !!analysis.value && analysis.value.status === 'done' && !analysisLive.value)
const canRequestNow = computed(() => canApplyFix.value && !(editing.value && dirty.value) && !!requestText.value.trim())
const requestHint = computed(() => {
  if (!canApplyFix.value) return '调试正在执行，先暂停或停止再生成任务书'
  if (editing.value && dirty.value) return '当前有未保存的编辑草稿，先保存或取消编辑再生成任务书'
  if (!requestText.value.trim()) return '先写下你的修复需求，再生成任务书'
  return 'AI 按你的需求生成任务书（只读）：先看 diff 和验证方式，确认后才会改文件'
})

function upsertTask(task) {
  if (!task || !task.id) return
  const list = fixTasks.value.slice()
  const idx = list.findIndex(t => t.id === task.id)
  if (idx >= 0) list[idx] = task
  else list.push(task)
  fixTasks.value = list
}

function openTask(task) {
  if (!task) return
  activeTaskId.value = task.id
  taskNote.value = task.note || ''
  if (fixTasks.value.some(t => t.status === 'running')) startTaskPoll()
}
function closeTask(task) {
  if (task && task.status === 'running') return
  if (!task || activeTaskId.value === task.id) activeTaskId.value = ''
}
// 收起不是取消/放弃：不改后端任务状态，只关闭弹窗，右下角入口可随时再打开。
function minimizeTask(task) {
  if (!task || taskBusy.value) return
  if (activeTaskId.value === task.id) activeTaskId.value = ''
}
function dismissTask(task) {
  if (!task || taskBusy.value) return
  if (isTaskTerminal(task.status)) closeTask(task)
  else minimizeTask(task)
}

async function createTask(index, note) {
  if (!runId.value || taskBusy.value === 'new-' + index) return
  if (!canApplyFix.value) {
    ElMessage.warning('调试正在执行，先暂停或停止再生成任务书')
    return
  }
  if (editing.value && dirty.value) {
    ElMessage.warning('当前有未保存的编辑草稿，先保存或取消编辑再生成任务书')
    return
  }
  taskBusy.value = 'new-' + index
  try {
    const payload = { index, note: typeof note === 'string' ? note : '' }
    const { data } = await api.createFixTask(runId.value, payload)
    if (!data || !data.id) throw new Error('生成任务书失败')
    upsertTask(data)
    activeTaskId.value = data.id
    taskNote.value = data.note || ''
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    taskBusy.value = ''
  }
}

// 用户自己写需求 → AI 生成任务书（只读）。requirement 传字符串时是「再试一次」复用原需求。
async function createRequestTask(requirement) {
  if (!runId.value || requestBusy.value) return
  const fromInput = typeof requirement !== 'string'
  const text = (fromInput ? requestText.value : requirement).trim()
  if (!text) {
    ElMessage.warning('先写下你的修复需求')
    return
  }
  if (!canApplyFix.value) {
    ElMessage.warning('调试正在执行，先暂停或停止再生成任务书')
    return
  }
  if (editing.value && dirty.value) {
    ElMessage.warning('当前有未保存的编辑草稿，先保存或取消编辑再生成任务书')
    return
  }
  requestBusy.value = true
  requestError.value = ''
  requestAnswer.value = ''
  try {
    const { data } = await api.createRequestFixTask(runId.value, { requirement: text })
    // 查信息类问题（账号/密码/某步调用等）只回 answer，不生成任务书。
    if (data && data.answer) {
      requestAnswer.value = data.answer
      return
    }
    if (!data || !data.id) throw new Error('生成任务书失败')
    upsertTask(data)
    activeTaskId.value = data.id
    taskNote.value = data.note || ''
    if (fromInput) requestText.value = ''
    ElMessage.success('已按你的需求生成任务书，确认后才会执行')
  } catch (error) {
    const msg = errorText(error)
    if (fromInput) requestError.value = msg
    else ElMessage.error(msg)
  } finally {
    requestBusy.value = false
  }
}

async function startTask(task) {
  if (!task || !runId.value || task.status !== 'draft' || taskBusy.value) return
  if (!canApplyFix.value) {
    ElMessage.warning('调试正在执行，先暂停或停止再执行修复')
    return
  }
  try {
    await ElMessageBox.confirm(
      '执行修复会结束当前暂停的调试现场（浏览器关闭），并自动重跑该用例验证。'
      + '流程：备份 → 应用修改 → 审查改动 → 重跑验证；一份任务书只执行一次，'
      + '重跑若原问题已解决但出现新失败会保留修改交给你决定；原问题未解决、取消或异常会自动回滚到修改前。',
      '执行自愈修复',
      { type: 'warning', confirmButtonText: '执行修复', cancelButtonText: '取消' }
    )
  } catch { return }
  taskBusy.value = 'start-' + task.id
  try {
    let cur = task
    const note = (taskNote.value || '').trim()
    if (task.source !== 'request' && note !== (task.note || '')) {
      // 补充要求通过同一个 draft 写回：后端复用未开始的任务书并更新 note，不会新建任务。
      const { data } = await api.createFixTask(runId.value, { index: task.fix_index, note })
      if (data && data.id) { cur = data; upsertTask(data) }
    }
    const { data } = await api.startFixTask(runId.value, cur.id)
    upsertTask(data || { ...cur, status: 'running' })
    activeTaskId.value = cur.id
    startTaskPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    taskBusy.value = ''
  }
}

async function cancelTask(task) {
  if (!task || !runId.value) return
  if (taskBusy.value === 'cancel-' + task.id) return
  const running = task.status === 'running'
  if (running) {
    try {
      await ElMessageBox.confirm(
        '取消后会停止正在进行的验证运行，并自动回滚到修改前。',
        '取消并回滚',
        { type: 'warning', confirmButtonText: '取消并回滚', cancelButtonText: '继续执行' }
      )
    } catch { return }
  }
  taskBusy.value = 'cancel-' + task.id
  try {
    const { data } = await api.cancelFixTask(runId.value, task.id)
    if (data && data.id) upsertTask(data)
    if (running) {
      startTaskPoll()
      ElMessage.info('正在取消并回滚…')
    } else {
      ElMessage.info('已放弃任务书，没有改动任何文件')
    }
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    taskBusy.value = ''
  }
}

async function rollbackTask(task) {
  if (!task || !runId.value || taskBusy.value) return
  const text = task.status === 'passed'
    ? '撤销这次修复，把文件和环境恢复成修改前的内容？撤销后要重新调试才会用回旧脚本。'
    : '撤销这次修复，把文件和环境恢复成修改前的内容？'
  try {
    await ElMessageBox.confirm(text, '撤销这次修复', {
      type: 'warning', confirmButtonText: '撤销修改', cancelButtonText: '取消',
    })
  } catch { return }
  taskBusy.value = 'rollback-' + task.id
  try {
    const { data } = await api.rollbackFixTask(runId.value, task.id)
    if (data && data.id) upsertTask(data)
    await refreshTaskFiles(data || task)
    ElMessage.success((data && data.result && data.result.message) || '已撤销修改，文件恢复为修改前内容')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    taskBusy.value = ''
  }
}

async function retryTask(task) {
  if (!task) return
  // fix_index < 0 的是「按你的需求」生成的任务书（含它的后续任务书）：按原需求重新生成一份
  if (task.fix_index < 0) return createRequestTask(task.requirement || task.note || '')
  await createTask(task.fix_index, task.note || '')
}

// 「保留修复」只是确认保留当前修改，不回滚也不再改文件。
function keepHeal(task) {
  if (!task) return
  if (!keptTaskIds.value.includes(task.id)) keptTaskIds.value = [...keptTaskIds.value, task.id]
  if (activeTaskId.value === task.id) activeTaskId.value = ''
  ElMessage.success('已保留这次修复，不再改动文件')
}

// 「继续修复新问题」只生成下一份 draft 任务书（只读，不执行），仍需用户再次确认。
async function continueHeal(task) {
  if (!task || !runId.value || taskBusy.value) return
  taskBusy.value = 'continue-' + task.id
  try {
    const { data } = await api.continueFixTask(runId.value, task.id, { note: (taskNote.value || '').trim() })
    if (!data || !data.id) throw new Error('生成后续任务书失败')
    upsertTask(data)
    activeTaskId.value = data.id
    taskNote.value = data.note || ''
    ElMessage.success('已生成后续任务书，确认后才会执行')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    taskBusy.value = ''
  }
}

async function restartAfterHeal() {
  await restart({ keepBreaks: false })
}

// 执行/回滚/取消之后：把任务涉及的文件从磁盘重新读一遍，代码视图不会停在旧内容上。
async function refreshTaskFiles(task) {
  const files = new Set()
  for (const ch of (task && task.brief && task.brief.changes) || []) {
    if (ch.kind === 'patch' && ch.file) files.add(ch.file)
    else if (ch.action && ch.action.to) files.add(ch.action.to)
  }
  // 旧修订或后续任务可能改到任务书之外的 writable 文件：执行记录和最终结果里的 diff 也算上。
  for (const a of (task && task.attempts) || []) {
    for (const d of a.diffs || []) if (d.file) files.add(d.file)
  }
  for (const d of (task && task.result && task.result.diffs) || []) if (d.file) files.add(d.file)
  for (const f of files) await refreshAfterFix(f)
  await loadCode()
}

async function loadTasks() {
  const rid = runId.value
  if (!rid) {
    tasksForRun = ''
    fixTasks.value = []
    activeTaskId.value = ''
    taskNote.value = ''
    keptTaskIds.value = []
    stopTaskPoll()
    return
  }
  if (tasksForRun !== rid) {
    tasksForRun = rid
    fixTasks.value = []
    activeTaskId.value = ''
    taskNote.value = ''
    keptTaskIds.value = []
    stopTaskPoll()
  }
  try {
    const { data } = await api.listFixTasks(rid)
    if (runId.value !== rid) return
    const items = (data && data.items) || []
    fixTasks.value = items
    if (!items.length) { activeTaskId.value = ''; return }
    const cur = items.find(t => t.id === activeTaskId.value)
    if (!cur) {
      // 刷新/重进页面：执行中、待确认的任务自动打开；历史终态只放在右下角入口，不自动弹窗打扰。
      const running = items.filter(t => t.status === 'running')
      const drafts = items.filter(t => t.status === 'draft')
      const pick = running.length ? running[running.length - 1] : (drafts.length ? drafts[drafts.length - 1] : null)
      activeTaskId.value = pick ? pick.id : ''
      taskNote.value = pick ? (pick.note || '') : ''
    }
    if (items.some(t => t.status === 'running')) startTaskPoll()
  } catch (error) {
    // 任务列表读不到不该打断调试主流程；重新进入页面或下一轮操作时会再读。
  }
}

function stopTaskPoll() {
  if (taskPollTimer) { clearInterval(taskPollTimer); taskPollTimer = null }
}
function startTaskPoll() {
  stopTaskPoll()
  taskPollTimer = setInterval(pollRunningTasks, 1000)
}
async function pollRunningTasks() {
  const rid = runId.value
  if (!rid) { stopTaskPoll(); return }
  const running = fixTasks.value.filter(t => t.status === 'running')
  if (!running.length) { stopTaskPoll(); return }
  for (const item of running) {
    try {
      const { data } = await api.getFixTask(rid, item.id)
      if (runId.value !== rid) return
      if (!data || !data.id) continue
      const prev = fixTasks.value.find(t => t.id === item.id)
      upsertTask(data)
      if (isTaskTerminal(data.status)) await onTaskFinished(prev, data)
    } catch (error) {
      if (error && error.response && error.response.status === 404) {
        fixTasks.value = fixTasks.value.filter(t => t.id !== item.id)
        if (activeTaskId.value === item.id) activeTaskId.value = ''
      }
      // 网络抖动：下一轮再试。
    }
  }
  if (!fixTasks.value.some(t => t.status === 'running')) stopTaskPoll()
}

async function onTaskFinished(prev, task) {
  if (!task) return
  await refreshTaskFiles(task)
  if (prev && prev.status === 'running') {
    const status = task.status
    const msg = (task.result && task.result.message) || ''
    if (status === 'passed') ElMessage.success(msg || '已修改并通过重跑验证')
    else if (status === 'fixed_with_followup') ElMessage.warning(msg || '原问题已解决，但用例仍有新失败，修改已保留')
    else if (status === 'applied_unverified') ElMessage.warning(msg || '修改已应用，但验证运行没能跑起来')
    else if (status === 'rolled_back') ElMessage.warning(msg || '没有通过验证，已恢复原文件')
    else if (status === 'cancelled') ElMessage.info(msg || '已取消并回滚到修改前')
    else if (status === 'failed') ElMessage.error(msg || '自愈任务失败')
  }
  // 旧调试现场可能已经被验证运行收掉（state 变 stopped），重新读一次页面状态。
  refresh()
}

function taskElapsedText(sec) {
  const n = Number(sec)
  if (!Number.isFinite(n) || n < 0) return '0s'
  if (n < 60) return `${Math.round(n)}s`
  const m = Math.floor(n / 60)
  const s = Math.round(n - m * 60)
  return `${m}m${String(s).padStart(2, '0')}s`
}
function taskStepState(task, key) {
  const stage = (task && task.progress && task.progress.stage) || ''
  if (stage === 'done') return 'done'
  if (stage === 'rollback') return 'pending'
  const cur = TASK_STAGE_INDEX[stage]
  if (cur == null) return 'pending'
  const idx = TASK_STEPS.findIndex(s => s.key === key)
  if (idx < cur) return 'done'
  if (idx === cur) return 'active'
  return 'pending'
}
function taskMaxAttempts(task) {
  const n = Number(task && task.progress && task.progress.max_attempts)
  if (Number.isFinite(n) && n > 0) return n
  const count = (task && task.attempts && task.attempts.length) || 0
  return Math.max(1, count)
}
function attemptCountText(task) {
  const n = Number(task && task.progress && task.progress.attempt) || 0
  const max = taskMaxAttempts(task)
  return max > 1 ? `第 ${n}/${max} 次` : `第 ${n} 次`
}
function attemptsLabel(task) {
  const count = (task && task.attempts && task.attempts.length) || 0
  const max = taskMaxAttempts(task)
  return max > 1 ? `尝试记录（${count} / ${max}）` : `执行记录（${count} 次）`
}
function attemptSourceText(source) {
  if (source === 'revision') return 'AI 修订'
  if (source === 'followup') return '后续任务书'
  if (source === 'request') return '按你的需求'
  return '任务书初版'
}
function taskResultTitle(task) {
  const r = (task && task.result) || {}
  if (r.headline) return r.headline
  const s = task && task.status
  if (s === 'passed') return '已修改并通过重跑验证'
  if (s === 'fixed_with_followup') return '原问题已解决，但用例仍未通过'
  if (s === 'rolled_back') return '已恢复原文件'
  if (s === 'cancelled') return '已取消'
  if (s === 'applied_unverified') return '修改已应用，但还没验证'
  if (s === 'failed') return '任务失败'
  return taskStatusText(s)
}
function taskResultSummary(task) {
  const r = (task && task.result) || {}
  return r.summary || r.message || ''
}
function taskResultIcon(status) {
  if (status === 'passed' || status === 'fixed_with_followup') return '✓'
  if (status === 'applied_unverified') return '!'
  if (status === 'failed') return '✕'
  if (status === 'rolled_back') return '↩'
  if (status === 'cancelled') return '–'
  return '·'
}
function taskResidual(task) {
  if (!task || task.status !== 'fixed_with_followup') return null
  const r = task.result && task.result.residual
  if (!r || typeof r !== 'object') return null
  const step = r.failed_step || {}
  if (!r.error && !r.run_error && !r.row_error && !step.no && !step.name) return null
  return r
}
function residualStepText(residual) {
  const step = (residual && residual.failed_step) || {}
  if (!step.no && !step.name) return ''
  return `第 ${step.no || '?'} 步${step.name ? '「' + step.name + '」' : ''}`
}
function residualErrorText(residual) {
  const text = String((residual && (residual.error || residual.run_error || residual.row_error)) || '').trim()
  return text.length > 320 ? text.slice(0, 320) + '…' : text
}
function taskRisks(task) {
  const list = task && task.result && task.result.risks
  return Array.isArray(list) ? list : []
}
function taskChanges(task) {
  const brief = (task && task.brief) || {}
  if (Array.isArray(brief.changes) && brief.changes.length) return brief.changes
  const first = (task && task.attempts && task.attempts[0]) || {}
  return Array.isArray(first.changes) ? first.changes : []
}
function taskChangesSummary(task) {
  return taskChanges(task).map(ch => {
    const summary = String((ch && ch.summary) || '').trim()
    if (summary) return summary
    if (ch && ch.action) return changeKindText(ch.kind) + ' ' + (ch.action.to || ch.action.name || '')
    return String((ch && ch.file) || '').trim()
  }).filter(Boolean).join('；')
}
function taskConclusionVisible(task) {
  if (!task || !task.result) return false
  const r = task.result
  return !!(r.headline || r.summary || typeof r.resolved === 'boolean' || r.review || (Array.isArray(r.risks) && r.risks.length))
}
function taskModInfo(task) {
  const s = task && task.status
  if (['passed', 'fixed_with_followup', 'applied_unverified'].includes(s)) return { tag: '已生效', cls: 'is-good' }
  if (s === 'rolled_back' || s === 'cancelled') return { tag: '已撤销', cls: 'is-muted' }
  return { tag: '未生效', cls: 'is-muted' }
}
function taskVerifyInfo(task) {
  const r = (task && task.result) || {}
  const s = task && task.status
  if (s === 'passed') return { tag: '已验证', cls: 'is-good', text: '用例重跑通过，原失败步骤已通过' }
  if (s === 'fixed_with_followup') return { tag: '已验证', cls: 'is-good', text: '原失败原因已消除，重跑已越过原失败点' }
  if (s === 'applied_unverified') return { tag: '未验证', cls: 'is-warn', text: '修改已应用，但验证运行没有完成' }
  if (s === 'rolled_back') {
    if (r.headline === '已撤销这次修复') return { tag: '已撤销', cls: 'is-muted', text: '修复已手动撤销，文件和环境已恢复' }
    if (r.resolved === false) return { tag: '未解决', cls: 'is-bad', text: '重跑仍是原来的失败原因，修改未保留' }
    return { tag: '未通过', cls: 'is-warn', text: '没有通过验证，已恢复原文件' }
  }
  if (s === 'cancelled') return { tag: '已取消', cls: 'is-muted', text: '没有完成验证，修改已恢复' }
  if (s === 'failed') return { tag: '未完成', cls: 'is-bad', text: '任务异常结束，没有可用的验证结果' }
  return { tag: '结果', cls: 'is-muted', text: taskResultSummary(task) }
}
function taskDecisionInfo(task) {
  const s = task && task.status
  if (s === 'fixed_with_followup') return { tag: '待决定', cls: 'is-warn', text: '用例仍被新问题阻塞，保留或继续修复由你决定' }
  if (s === 'passed') return { tag: '已定稿', cls: 'is-good', text: '修改已保存，可重新调试或手动撤销' }
  if (s === 'applied_unverified') return { tag: '待确认', cls: 'is-warn', text: '修改已保留，可手动跑一次确认或撤销' }
  if (s === 'rolled_back') return { tag: '已回滚', cls: 'is-muted', text: '文件和环境已恢复为修改前' }
  if (s === 'cancelled') return { tag: '已取消', cls: 'is-muted', text: '已停止运行并回滚到修改前' }
  if (s === 'failed') return { tag: '未完成', cls: 'is-bad', text: '任务异常结束，未留下有效修复' }
  return null
}
function taskReviewInfo(task) {
  const r = (task && task.result) || {}
  const review = r.review
  if (!review) return { tag: '审查', cls: 'is-muted', text: '这次任务没有保留审查结论', issues: [] }
  const issues = Array.isArray(review.issues) ? review.issues.filter(Boolean) : []
  if (review.verdict === 'approve') return { tag: '审查', cls: 'is-good', text: 'reviewer 通过，未发现绕过失败的修改', issues }
  if (review.verdict === 'flag') return { tag: '审查', cls: 'is-warn', text: '有审查意见（仅提示，不拦截运行）', issues }
  if (review.verdict === 'skipped') return { tag: '审查', cls: 'is-muted', text: '未完成 AI 审查' + (review.error ? '：' + review.error : ''), issues }
  return { tag: '审查', cls: 'is-muted', text: review.verdict || '没有审查结论', issues }
}
function taskBackupInfo(task) {
  const s = task && task.status
  const rb = task && task.result && task.result.rollback
  if (rb && Array.isArray(rb.conflicts) && rb.conflicts.length) {
    return { tag: '回滚', cls: 'is-bad', text: `有 ${rb.conflicts.length} 个文件未回滚成功，详见下方` }
  }
  if (['passed', 'fixed_with_followup', 'applied_unverified'].includes(s)) {
    return { tag: '回滚', cls: 'is-good', text: '执行前已保存备份，可随时撤销这次修复' }
  }
  if (s === 'rolled_back') return { tag: '回滚', cls: 'is-good', text: '已按备份恢复原文件和环境' }
  if (s === 'cancelled') return { tag: '回滚', cls: 'is-good', text: '已取消并按备份恢复原文件' }
  if (s === 'failed') return { tag: '回滚', cls: 'is-muted', text: '任务失败，没有留下需要撤销的修改' }
  return { tag: '回滚', cls: 'is-muted', text: '执行前会自动备份' }
}
function attemptOutcomeText(a) {
  const out = (a && a.outcome) || ''
  const map = {
    passed: '通过，已定稿',
    fixed_with_followup: '原问题已解决，仍有新失败',
    failed: '重跑失败',
    rejected: '审查拦截，未运行（旧流程）',
    apply_failed: '应用失败，未运行',
    unverified: '环境问题，未完成验证',
    error: '环境问题，未完成验证',
  }
  return map[out] || out || '进行中'
}
function reviewVerdictText(review) {
  if (!review) return ''
  if (review.verdict === 'approve') return '通过'
  if (review.verdict === 'flag') return '有审查意见（仅提示）'
  if (review.verdict === 'skipped') return '未审查' + (review.error ? `（${review.error}）` : '')
  return review.verdict || ''
}
function reviewVerdictClass(review) {
  if (!review) return ''
  if (review.verdict === 'approve') return 'is-good'
  if (review.verdict === 'flag') return 'is-warn'
  return 'is-muted'
}
function runClass(run) {
  const s = run && run.status
  if (s === 'passed') return 'is-good'
  if (['env_error', 'error', 'timeout', 'cancelled'].includes(s)) return 'is-warn'
  return 'is-bad'
}
function dockTitle(task) {
  const s = task && task.status
  if (s === 'running') return '自愈修复中'
  if (s === 'draft') return '任务书待确认'
  if (s === 'fixed_with_followup') return '修复已生效 · 待决定'
  return '自愈任务'
}
function runText(run) {
  if (!run) return ''
  const map = { passed: '通过', failed: '失败', env_error: '环境错误', error: '运行异常', cancelled: '已取消', timeout: '超时' }
  let text = map[run.status] || run.status || ''
  if (run.elapsed) text += ` · 用时 ${taskElapsedText(run.elapsed)}`
  return text
}
function attemptChangesText(a) {
  const list = (a && a.changes) || []
  return list.map(c => c.summary).filter(Boolean).join('；') || '（没有可展示的 diff）'
}
function rollbackConflicts(task) {
  const rb = task && task.result && task.result.rollback
  return (rb && rb.conflicts) || []
}
function diffLines(text) {
  return String(text || '').replace(/\r\n/g, '\n').split('\n')
}
function diffLineClass(line) {
  if (line.startsWith('+++') || line.startsWith('---')) return 'is-file'
  if (line.startsWith('@@')) return 'is-hunk'
  if (line.startsWith('+')) return 'is-add'
  if (line.startsWith('-')) return 'is-del'
  return 'is-ctx'
}
function changeKindText(kind) {
  if (kind === 'patch') return '改脚本'
  if (kind === 'copy_file') return '复制文件'
  if (kind === 'install_library') return '安装库'
  return kind || '修改'
}
function changeTarget(ch) {
  if (!ch) return ''
  if (ch.kind === 'patch') return ch.file || ''
  const a = ch.action || {}
  if (a.kind === 'copy_file') return `${a.from || ''} → ${a.to || ''}`
  if (a.kind === 'install_library') {
    if (a.source) return a.source
    return `${a.name || ''}${a.version ? `==${a.version}` : ''}`
  }
  return ch.summary || ''
}
function attemptKey(taskId, no) { return `${taskId}:${no}` }
// 默认展开最后一次尝试：失败原因和 diff 一眼能看到，前面的尝试点一下再展开。
function isAttemptOpen(task, a) {
  const key = attemptKey(task.id, a.no)
  if (key in taskExpanded.value) return !!taskExpanded.value[key]
  const list = task.attempts || []
  return list.length > 0 && a.no === list[list.length - 1].no
}
function toggleAttempt(task, a) {
  const key = attemptKey(task.id, a.no)
  taskExpanded.value = { ...taskExpanded.value, [key]: !isAttemptOpen(task, a) }
}

const doneCount = computed(() => (state.value.steps || [])
  .filter(item => item.status === 'ok' || item.status === 'failed').length)

const STATUS_TEXT = {
  starting: '准备中', running: '运行中', paused: '已暂停', breakpoint: '断点',
  failed: '失败', done: '已通过', stopped: '已停止', timeout: '执行超时', error: '执行异常',
}
// 调试总耗时：只在终态有值（后端在进入 done/failed/stopped/timeout/error 时落盘）。
// 超过 60 秒写成「1m23s」，不四舍五入到小数点——一眼要能看出大概跑了多久。
const elapsedText = computed(() => {
  const ms = Number(state.value.elapsed_ms)
  if (!Number.isFinite(ms) || ms < 0) return ''
  const sec = ms / 1000
  if (sec < 60) return `${sec.toFixed(1)}s`
  const min = Math.floor(sec / 60)
  return `${min}m${String(Math.round(sec - min * 60)).padStart(2, '0')}s`
})
// 前置/后置不占步骤号（它不在用例正文里），失败时 current 还是 0。
// 不换成这套名字，界面会显示「第 0 步失败」——比没有信息更让人困惑。
const STAGE_TEXT = {
  suite_setup: '套件前置失败', test_setup: '用例前置失败',
  suite_teardown: '套件后置失败', test_teardown: '用例后置失败',
}
const failTitle = computed(() => STAGE_TEXT[state.value.stage]
  || `第 ${state.value.current || '?'} 步失败`)
const failHint = computed(() => {
  if (healVerifyStarted.value) {
    return '旧调试现场已被自愈验证运行收掉（浏览器已关闭）；修复进度和重跑结果见下方任务卡片。'
  }
  const stage = state.value.stage || ''
  if (stage.endsWith('setup')) {
    return '前置失败，用例主体没有执行；点「继续执行脚本」会运行收尾并结束，点「停止」直接收工。'
  }
  if (stage.endsWith('teardown')) {
    return '后置执行失败，现场已保留；点「继续执行脚本」继续收尾并结束，点「停止」直接收工。'
  }
  return '失败现场已保留；点「继续执行脚本」运行后置清理，点「停止」直接收工。'
})
const statusText = computed(() => {
  const status = state.value.status
  if (status === 'failed') return STAGE_TEXT[state.value.stage] || `第 ${state.value.current || '?'} 步失败`
  if (status === 'running' && stageRunText.value) return stageRunText.value
  if (status === 'breakpoint') return `断点 · 第 ${state.value.current || '?'} 步`
  // 「已暂停」在单步和手动暂停下是同一个词，但用户的理解完全不同：
  // 步骤还没开始（pending）说明是单步闸门停的，标出来省得以为脚本抽风。
  if (status === 'paused') {
    if (state.value.inside) return '已暂停 · 内部'
    const step = currentStep.value
    return step && step.status === 'running' ? '已暂停' : '已暂停 · 单步'
  }
  return STATUS_TEXT[status] || status
})

// ---------- 测试报告（终态结果条 + 结果浮窗的报告页签） ----------
// 数据全来自调试现场 state.json：steps 带每步状态 / 耗时 / 行号 / 报错，elapsed_ms 与
// started_at / finished_at 是收尾时落的总账，stage_trace 是前置 / 后置。轮询本来就把
// 这些带回来了，报告只是把它们摊开给人看，不额外发请求。
const TERMINAL_STATUSES = ['done', 'failed', 'stopped', 'timeout', 'error']
const isTerminal = computed(() => TERMINAL_STATUSES.includes(state.value.status))
// 通过=绿，失败 / 超时 / 异常=红，手动停止=灰。
const resultTone = computed(() => {
  const s = state.value.status
  if (s === 'done') return 'ok'
  if (s === 'stopped') return 'muted'
  return 'bad'
})
const resultIcon = computed(() => {
  const s = state.value.status
  if (s === 'done') return '✓'
  if (s === 'failed') return '✕'
  if (s === 'stopped') return '■'
  if (s === 'timeout') return '⏱'
  if (s === 'error') return '!'
  return '·'
})
const resultTitle = computed(() => {
  const s = state.value.status
  if (s === 'done') return '通过'
  if (s === 'failed') return failTitle.value
  if (s === 'stopped') return '已停止'
  if (s === 'timeout') return '执行超时'
  if (s === 'error') return '执行异常'
  return statusText.value
})
const reportCounts = computed(() => {
  const steps = state.value.steps || []
  let passed = 0
  let failed = 0
  let notRun = 0
  for (const item of steps) {
    if (item.status === 'ok') passed += 1
    else if (item.status === 'failed') failed += 1
    else notRun += 1
  }
  return { passed, failed, notRun, total: steps.length }
})
// 摘要条 / 报告头的小胶囊：只摆非零项，通过 5 · 失败 1 · 未执行 3。
const reportChips = computed(() => {
  const c = reportCounts.value
  const list = []
  if (c.passed) list.push({ key: 'ok', text: `通过 ${c.passed}` })
  if (c.failed) list.push({ key: 'bad', text: `失败 ${c.failed}` })
  if (c.notRun) list.push({ key: 'skip', text: `未执行 ${c.notRun}` })
  return list
})
const failedStepInfo = computed(() => (state.value.steps || [])
  .find(item => item.status === 'failed') || null)
const failedStepLabel = computed(() => {
  const step = failedStepInfo.value
  return step ? String(step.name || '').trim() : ''
})
const failedStepLineno = computed(() => Number(failedStepInfo.value?.lineno) || 0)
// 失败 / 超时 / 异常把报错原文摆出来；通过和手动停止没有「报错」可摆。
const resultErrorText = computed(() => {
  const s = state.value.status
  if (s === 'stopped' || s === 'done') return ''
  if (s === 'failed') return rawErrorText.value
  return String(state.value.error || '').trim() || '调试执行没有正常结束'
})
const resultHintText = computed(() => {
  const s = state.value.status
  if (s === 'failed') {
    if (healVerifyStarted.value) return failHint.value
    // 只有明确 closed 才算现场收尾；老状态文件没有 browser 字段时按「还在」处理，和「继续执行脚本」按钮的判断一致。
    if (state.value.browser === 'closed') {
      return '失败现场已收尾（浏览器已关闭）；点「重新开始」可以再跑一次，历史记录在「执行记录」里。'
    }
    return failHint.value
  }
  if (s === 'stopped') return '已手动停止，浏览器已关闭；已执行到的步骤留在测试报告里。'
  if (s === 'timeout' || s === 'error') {
    return '进程已收尾、浏览器已关闭；可以重新开始，或到「执行记录」查看本次结果。'
  }
  return ''
})
// 起止时间只取时分秒：日期对一次调试没意义，反而把一行撑满。
function clockText(value) {
  const m = String(value || '').trim().match(/(\d{2}:\d{2}:\d{2})/)
  return m ? m[1] : ''
}
const reportRangeText = computed(() => {
  const a = clockText(state.value.started_at)
  const b = clockText(state.value.finished_at)
  if (a && b) return `${a} → ${b}`
  return a || b || ''
})
// 报告里的步骤行：状态点、序号、名字、相对耗时条、耗时；失败步下面再摊开它自己的报错。
const reportSteps = computed(() => {
  const steps = state.value.steps || []
  let maxMs = 0
  for (const item of steps) {
    const ms = Number(item.ms)
    if (Number.isFinite(ms) && ms > maxMs) maxMs = ms
  }
  return steps.map(item => {
    const ms = Number(item.ms)
    const hasMs = item.ms != null && Number.isFinite(ms) && ms >= 0
    const tone = item.status === 'ok' ? 'ok'
      : item.status === 'failed' ? 'bad'
        : item.status === 'running' ? 'run' : 'skip'
    const mark = tone === 'ok' ? '✓' : tone === 'bad' ? '✕' : tone === 'run' ? '▶' : '·'
    const statusWord = tone === 'ok' ? '已完成' : tone === 'bad' ? '失败' : tone === 'run' ? '执行中' : '未执行'
    const parts = [`第 ${item.no} 步`, statusWord]
    if (item.lineno) parts.push(`第 ${item.lineno} 行`)
    if (item.name) parts.push(item.name)
    if (hasMs) parts.push(msText(ms))
    if (item.lineno) parts.push('点击跳到代码对应行')
    return {
      no: item.no,
      name: item.name || `第 ${item.no} 步`,
      lineno: Number(item.lineno) || 0,
      tone,
      mark,
      msText: hasMs ? msText(ms) : '',
      barWidth: hasMs && maxMs > 0 ? `${Math.max(3, Math.round((ms / maxMs) * 100))}%` : '0%',
      error: item.status === 'failed' ? String(item.error || '').trim() : '',
      tip: parts.join(' · '),
    }
  })
})
const STAGE_LABEL = {
  suite_setup: '套件前置', test_setup: '用例前置',
  suite_teardown: '套件后置', test_teardown: '用例后置',
}
// 前置 / 后置阶段的摘要（listener 写在 state.json 的 stage_trace）：耗时 + 被忽略的失败。
const reportStages = computed(() => {
  const list = Array.isArray(state.value.stage_trace) ? state.value.stage_trace : []
  return list.filter(block => block && typeof block === 'object').map(block => {
    const status = String(block.status || '').toUpperCase()
    const raw = Array.isArray(block.issues) ? block.issues : []
    const issues = raw.slice(0, 3).map(issue => ({
      keyword: String(issue.keyword || ''),
      count: Number(issue.count) || 1,
      message: String(issue.message || '').trim(),
    }))
    const ms = Number(block.ms)
    return {
      label: STAGE_LABEL[block.stage] || String(block.stage || '阶段'),
      name: String(block.name || ''),
      tone: status === 'PASS' ? 'ok' : 'bad',
      mark: status === 'PASS' ? '✓' : '✕',
      msText: block.ms != null && Number.isFinite(ms) ? msText(ms) : '',
      issueCount: raw.length,
      issues,
      issueLabel: status === 'PASS' ? '阶段内失败被忽略' : '阶段内失败',
    }
  })
})
// 只有失败才有可分析的东西：通过 / 停止 / 超时 / 异常不摆「AI 分析」页签。
const showAiTab = computed(() => state.value.status === 'failed')
const activeTab = computed(() => (dialogTab.value === 'ai' && showAiTab.value ? 'ai' : 'report'))
function openReport() {
  dialogTab.value = 'report'
  showAnalysisOverlay()
}
// 点报告里的某一步：收起浮窗（别挡住代码）→ 滚到那一行。
function jumpToStep(step) {
  const lineNo = Number(step && step.lineno) || 0
  if (!lineNo) return
  closeAnalysisOverlay()
  nextTick(() => {
    const box = codeEl.value
    const line = box?.querySelector(`[data-line="${lineNo}"]`)
    if (line && box) smoothScroll(line, box)
  })
}
function jumpToFailedStep() {
  jumpToStep(failedStepInfo.value)
}
// 跑完自动弹测试报告：只有本页亲眼看着它跑（还没结束过）才弹——刷新后停在终态的老记录
// 不抢屏，摘要条上的「查看报告」随时能点开。拼接用的调试栏窗口不弹：它跑完自己就关，
// 报告留给主窗口。
let sawLiveRun = false
function maybeAutoOpenReport() {
  if (!isRunEnded()) {
    sawLiveRun = true
    return
  }
  if (!sawLiveRun) return
  sawLiveRun = false
  if (isDockWindow.value || !pageActive) return
  if (analysisOpen.value) return
  // 自愈任务接管期间（执行修复会主动收掉旧现场）不抢屏：任务书弹窗才是主角。
  if (healVerifyStarted.value || fixTasks.value.some(t => t.status === 'running')) return
  openReport()
}

// 当前步：失败时停在失败那一步，运行时是正在执行的那一步。
const currentStep = computed(() => {
  const no = state.value.current
  if (!no) return null
  return (state.value.steps || []).find(item => item.no === no) || null
})

// 「为什么停在这」：步骤还是 pending，说明停在它执行之前（单步或断点）；
// 已经是 running，说明这一步执行到一半被手动暂停了。两种提示不能混。
const pauseTitle = computed(() => {
  const no = state.value.current || '?'
  if (state.value.inside) return `已进入 · 第 ${no} 步内部`
  const step = currentStep.value
  if (step && step.status === 'running') return `已暂停 · 第 ${no} 步执行到一半`
  return `单步模式 · 停在第 ${no} 步之前`
})

// 内部停顿时的层级路径。frame.path 已经是「顶层关键字 › ... › 当前帧」，
// 前面补上第几步，用户才知道自己从整条用例的哪个位置钻进来的。
const insideTrail = computed(() => {
  if (!state.value.inside) return ''
  const path = (frame.value?.path || []).join(' › ')
  if (!path) return `第 ${state.value.current || '?'} 步内部`
  return `第 ${state.value.current || '?'} 步 · ${path}`
})

// 「进入」为什么是灰的：说实话，别让人以为按钮坏了。
const intoHint = computed(() => {
  if (!['paused', 'breakpoint'].includes(state.value.status)) return '先停住才能进入某一步'
  if (!state.value.can_into) return '这一步没有正文（库关键字），进不去'
  if (state.value.inside) return '再进一层，停在它内部的下一个关键字前'
  return '进到这一步内部，停在它里面第一个关键字前'
})
const pauseHint = computed(() => {
  if (state.value.inside) {
    return '已经进到这一步内部：每次停在一个子关键字之前。点「跳出」回上一层，'
      + '点「继续」不再进内部、直接跑到断点或结束。'
  }
  if (currentStep.value && currentStep.value.status === 'running') {
    return '点「继续」跑完这一步再停；点「走一步」等它结束后停在下一步。'
  }
  // 启动准备（建浏览器 / 打开地址 / 登录）自动跑完，停在第一个业务步骤前；
  // 老脚本登录在 Suite Setup 里也是先跑完，表现一致。
  return '调试按单步启动，每一步执行前都会停一次。打开浏览器、打开地址、登录这类'
    + '启动准备步骤会自动跑完，再停在这里。点「继续」连续执行到下一个断点或结束。'
})

// 关键字体内部的执行位置。后端给的是「哪一行 + 这个关键字在哪个文件的第几行到第几行」。
// 人工写的用例关键字普遍定义在页面对象层的 .resource 里，所以正文不能只从
// codeLines（用例文件）里切——文件不对，行号就指到别处去了。
const frame = computed(() => state.value.frame || null)
// 下半栏在「停住」时永远留着：一块会自己消失的面板比没有面板更糟——用户正想
// 看这一步里面是什么，它却没了。没有 frame 就退化成一行说明，版面不跳。
const STOPPED_STATUS = ['paused', 'breakpoint', 'failed']
const kwOpen = computed(() => !!frame.value || STOPPED_STATUS.includes(state.value.status))
const kwEmptyText = computed(() => {
  const step = currentStep.value
  const name = step ? `「${step.name}」` : ''
  return `第 ${state.value.current || '?'} 步${name}没有可展示的正文：`
    + '它是库关键字（Sleep / Click Element 之类），实现不在项目脚本里。'
})
const framePath = computed(() => (frame.value?.path || []).join(' › '))
// 按文件缓存资源文件正文：一次调试里同一个文件会被反复进入，每次重拉纯属浪费。
const frameCode = ref({})
const frameFile = computed(() => (frame.value?.file || state.value.file || ''))
const frameFileName = computed(() => {
  if (!frame.value) return ''
  const file = frame.value.file || ''
  if (!file || file === state.value.file) return baseName(state.value.file) || '用例文件'
  return baseName(file)
})
const frameEntry = computed(() => {
  const file = frameFile.value
  // 用例文件已经在 codeLines 里，不用再拉一次。
  if (!file || file === state.value.file) return null
  return frameCode.value[file] || null
})
const frameLoading = computed(() => !!frameEntry.value?.loading)
const frameError = computed(() => frameEntry.value?.error || '')
const frameLines = computed(() => {
  const info = frame.value
  if (!info || !info.kw_start) return []
  const file = info.file || ''
  const lines = (!file || file === state.value.file)
    ? codeLines.value
    : (frameCode.value[file]?.lines || [])
  // kw_end 是闭区间的行号，slice 的结束下标正好等于它。
  return lines.slice(info.kw_start - 1, info.kw_end)
})

// 语言名后端按后缀给（robotframework / typescript / ...），读不到时按后缀兜底。
function langFromPath(path) {
  const lower = String(path || '').toLowerCase()
  if (lower.endsWith('.robot') || lower.endsWith('.resource')) return 'robotframework'
  if (lower.endsWith('.py')) return 'python'
  if (lower.endsWith('.ts')) return 'typescript'
  if (lower.endsWith('.js')) return 'javascript'
  if (lower.endsWith('.json')) return 'json'
  if (lower.endsWith('.yaml') || lower.endsWith('.yml')) return 'yaml'
  if (lower.endsWith('.md')) return 'markdown'
  return 'plaintext'
}

const codeLang = computed(() => source.value?.language || langFromPath(state.value.file))
const testName = computed(() => String(state.value.test || '').trim())

// 只读态和编辑态用同一份原文缩进：以前只读态按当前步去公共缩进、编辑态是原文，
// 一点「编辑」整块代码会横跳一截。现在两边都不做 dedent，切过去位置不动。
const codeViewLines = computed(() => {
  const name = testName.value
  return codeLines.value.map(line => ({
    ...line,
    isTitle: !!name && line.text.trim() === name,
    html: highlightLine(line.text, codeLang.value),
  }))
})

const frameLang = computed(() => {
  const file = frameFile.value
  if (!file) return 'plaintext'
  if (file === state.value.file) return codeLang.value
  return frameEntry.value?.language || langFromPath(file)
})
const frameViewLines = computed(() => frameLines.value.map(line => ({
  ...line,
  html: highlightLine(line.text, frameLang.value),
})))

function baseName(path) {
  return String(path || '').split(/[\\/]/).pop()
}

async function loadFrameCode(file) {
  if (!file || file === state.value.file) return
  const loaded = frameCode.value[file]
  // 失败过的允许重试：文件可能刚被保存过，卡在错误上就永远看不到了。
  if (loaded && !loaded.error) return
  const mark = (patch) => {
    frameCode.value = { ...frameCode.value, [file]: { ...(frameCode.value[file] || {}), ...patch } }
  }
  mark({ loading: true, error: '' })
  try {
    const { data } = await api.getTestSource(workspace.value, file)
    mark({
      loading: false,
      language: data.language || '',
      lines: toDisplayLines(data.content || ''),
      mtime: data.mtime,
      backups: data.backups || [],
    })
  } catch (error) {
    mark({ loading: false, lines: [], error: (error?.response?.data?.error) || `读不到 ${file}` })
  }
}

watch(frameFile, (file) => { loadFrameCode(file) })

// 一步一行，所以行号能直接反查步骤。源码解析失败时这个表是空的，
// 代码区退化成纯文本展示，不影响单步本身。
const stepByLine = computed(() => {
  const map = {}
  for (const item of state.value.steps || []) {
    if (item.lineno) map[item.lineno] = item
  }
  return map
})

function isCurrent(item) {
  return item.no === state.value.current
    && ['running', 'paused', 'failed', 'breakpoint'].includes(state.value.status)
}

function stepAria(item) {
  const status = item.status === 'ok' ? '已完成'
    : item.status === 'failed' ? '失败'
      : isCurrent(item) ? '当前步骤' : '待执行'
  const parts = [`第 ${item.no} 步`, status]
  if (item.lineno) parts.push(`第 ${item.lineno} 行`)
  if (item.name) parts.push(item.name)
  if (breaks.value.has(item.no)) parts.push('已设断点')
  return parts.join('，') + '；点击切换断点'
}

// 一步几毫秒时写成 88ms，超过一秒写成 1.2s。整列数字窄，不换单位会撑开。
function msText(ms) {
  if (ms == null) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}

function lineClass(line) {
  const classes = []
  if (line.isTitle) classes.push('is-title')
  const step = stepByLine.value[line.no]
  if (!step) return classes.join(' ')
  if (step.status === 'ok') classes.push('done')
  if (step.status === 'failed') classes.push('bad')
  if (breaks.value.has(step.no)) classes.push('has-break')
  if (isCurrent(step)) classes.push('current')
  return classes.join(' ')
}

// ---------- 断点 ----------

let breaksLoaded = false

async function toggleBreak(stepNo) {
  if (!stepNo) return
  // 正在改代码时行号已经不可信（改一行全体下移），这时候下断点必然下错位置。
  if (editing.value) return
  const before = new Set(breaks.value)
  const next = new Set(before)
  if (next.has(stepNo)) next.delete(stepNo)
  else next.add(stepNo)
  breaks.value = next
  try {
    await api.setDebugBreaks(runId.value, [...next])
  } catch (error) {
    // 后端没收到就回滚：界面上有个红点、实际不会停，比不加更糟。
    breaks.value = before
    ElMessage.error(errorText(error))
  }
}

// ---------- 数据 ----------

function apply(data) {
  if (!data) return
  const knownFile = state.value.file
  state.value = { ...EMPTY, ...data }
  // 跑完被注销的调试记录只能靠落盘的 state.json 重建，老版本没在里面存 file，
  // 回的是空串。代码区早就按原路径读出来了，这时把路径丢掉，界面看着一切正常，
  // 点「保存」却变成「没有指定文件」。空值不覆盖已知路径。
  if (!state.value.file && knownFile) state.value.file = knownFile
  // 断点只在首次加载时从后端同步：轮询间隔里用户刚点的那一下还没回写完成，
  // 每轮都覆盖会让红点闪一下又消失。之后前端就是唯一真相。
  if (!breaksLoaded && Array.isArray(data.breaks)) {
    breaks.value = new Set(data.breaks)
    breaksLoaded = true
  }
  // 跑完（浏览器已关、这次调试真的结束了）自动把测试报告摆出来。
  maybeAutoOpenReport()
}

// ---------- 切 run：keep-alive 缓存下不能只换 URL ----------
// 本页被 App.vue 的 <keep-alive> 缓存，从执行页点另一条用例调试时不会重新 onMounted。
// 旧实现只在 runId 变化时 loadTasks，上一轮的 state / 源码 / 轮询都留在页面上，
// 新 run 已经启动却还显示上一条用例的结束画面。这里统一负责换 run 时的清场和重拉。
let loadedRunId = ''
let loadingRunId = ''
let syncSeq = 0
let skipWatcherRunId = ''
let activatedOnce = false
let pageActive = true

function resetRunView() {
  // 让在途的旧请求失效：refresh / loadCode / loadTasks 回来后会核对 runId 或 seq。
  syncSeq += 1
  loadingRunId = ''
  loadedRunId = ''
  stopPoll()
  stopSuccessorWatch()
  stopTaskPoll()
  state.value = { ...EMPTY }
  codeLines.value = []
  codeError.value = ''
  source.value = {}
  frameSource.value = {}
  frameCode.value = {}
  editing.value = false
  draft.value = ''
  editTarget.value = ''
  editOrig.value = ''
  saveFail.value = null
  breaksLoaded = false
  breaks.value = new Set()
  analyzing.value = false
  applyingFix.value = -1
  pickBusy.value = false
  pickPicked.value = {}
  openSeqKey.value = ''
  localAnalysisStartedAt.value = 0
  analysisLiveSeenAt.value = 0
  analysisOpen.value = false
  dialogTab.value = 'report'
  sawLiveRun = false
  aiPos.value = { x: 0, y: 0 }
  aiDetailOpen.value = false
  shotViewer.value = { open: false, urls: [], index: 0 }
  bottomTab.value = 'kw'
  taskBusy.value = ''
  taskExpanded.value = {}
  fixTasks.value = []
  activeTaskId.value = ''
  taskNote.value = ''
  keptTaskIds.value = []
  tasksForRun = ''
}

async function syncRun(id = runId.value, options = {}) {
  const { reset = true, keepBreaks = null, handleDock = true } = options
  if (!id || loadingRunId === id) return
  if (reset) resetRunView()
  const seq = ++syncSeq
  loadingRunId = id
  stopPoll()
  stopTaskPoll()
  syncDockTitle()
  const data = await refresh(id)
  if (seq !== syncSeq || runId.value !== id) return
  if (data) {
    if (keepBreaks) {
      breaks.value = new Set(keepBreaks)
      breaksLoaded = true
      if (keepBreaks.size) await api.setDebugBreaks(id, [...keepBreaks]).catch(() => {})
      if (seq !== syncSeq || runId.value !== id) return
    }
    await loadCode(id)
    if (seq !== syncSeq || runId.value !== id) return
  }
  await loadTasks()
  if (seq !== syncSeq || runId.value !== id) return
  loadedRunId = id
  if (loadingRunId === id) loadingRunId = ''
  await nextTick()
  if (seq !== syncSeq || runId.value !== id) return
  // 窄屏的步骤条是横向滚动的：切到新 run 后把当前步滚进可视区。
  scrollToCurrent()
  if (!finished.value) startPoll()
  else startSuccessorWatch()
  if (handleDock && isDockWindow.value) {
    dockArmed = true
    // 刷新时如果脚本正在跑，先按运行态收起；其余状态默认展开。
    dockCollapsed.value = state.value.status === 'running'
    // 只有点「调试执行」后第一次打开调试栏才把两块窗口提到前台一次；之后刷新 /
    // 自动重载都只静默摆位（claimDockRaise 返回 false），不再抢焦点。
    pumpDock(0, claimDockRaise(id))
  }
}

let refreshSeq = 0
let refreshAppliedSeq = 0
async function refresh(targetRunId = runId.value) {
  const id = targetRunId
  if (!id) return null
  const seq = ++refreshSeq
  try {
    const { data } = await api.getDebugRun(id)
    // 旧 run 的响应晚到：页面已经切到新 run 时直接丢掉，别把旧画面盖回来。
    if (runId.value !== id) return null
    // 同一 run 的轮询 300ms 一次、请求可能重叠：先发后到的旧响应不能盖掉已经应用过的
    // 新快照，否则 status 会来回抖（调试栏收起/展开，被测窗口跟着忽宽忽窄）。
    if (seq < refreshAppliedSeq) return null
    refreshAppliedSeq = seq
    // 另一窗口（调试栏/主窗口）点了「重新开始」：旧 run 被收掉，后端记了 successor。
    // 本页不能停在旧 run 的「已停止」报告上，直接切到新一轮。
    if (data && data.successor_run_id && data.successor_run_id !== id) {
      followSuccessor(data.successor_run_id)
      return null
    }
    apply(data)
    maybeCloseFinishedDock()
    guardDock()
    syncDockTitle()
    return data
  } catch (error) {
    // 轮询期间的网络抖动不该打断调试，下一轮再试。
    return null
  }
}

let pollTimer = null
let successorTimer = null

async function followSuccessor(nextId) {
  const target = String(nextId || '')
  if (!target || target === runId.value || loadingRunId === target) return
  skipWatcherRunId = target
  try {
    await router.replace({ path: route.path, query: { ...route.query, run: target } })
  } catch (error) {
    if (skipWatcherRunId === target) skipWatcherRunId = ''
    return
  }
  await syncRun(target, { reset: true })
}

// 旧 run 已经终态时本页早停了 300ms 轮询；另一窗口重新开始不会通知到这里，
// 留一个低频哨兵检查 successor_run_id，发现后切到新一轮。
function startSuccessorWatch() {
  stopSuccessorWatch()
  if (isDockWindow.value || !runId.value) return
  successorTimer = setInterval(async () => {
    const id = runId.value
    if (!id || !pageActive || loadingRunId) return
    try {
      const { data } = await api.getDebugRun(id)
      if (runId.value !== id) return
      if (data && data.successor_run_id && data.successor_run_id !== id) {
        await followSuccessor(data.successor_run_id)
      }
    } catch {
      // 旧 run 被清理/网络抖动：下个周期再试
    }
  }, 2000)
}

function stopSuccessorWatch() {
  if (successorTimer) {
    clearInterval(successorTimer)
    successorTimer = null
  }
}

function startPoll() {
  stopPoll()
  pollTimer = setInterval(async () => {
    const data = await refresh()
    if (data && finished.value) {
      stopPoll()
      startSuccessorWatch()
    }
  }, 300)
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function loadCode(targetRunId = runId.value) {
  const id = targetRunId
  const ws = workspace.value
  const file = state.value.file
  if (!ws || !file) return
  try {
    const { data } = await api.getTestSource(ws, file)
    if ((id && runId.value !== id) || state.value.file !== file) return
    // mtime 是这一版内容的「身份证」：保存时带回去，中间被重新生成过就冲突。
    source.value = data || {}
    frameSource.value = {}
    codeLines.value = String(data.content || '').split('\n').map((text, i) => ({
      no: i + 1, text,
    }))
    codeError.value = ''
  } catch (error) {
    if ((id && runId.value !== id) || state.value.file !== file) return
    source.value = {}
    frameSource.value = {}
    codeLines.value = []
    codeError.value = (error?.response?.data?.error) || '源码读不出来，右侧只显示步骤列表'
  }
}

// ---------- 就地改代码 ----------

// 把一段文本的行号列成展示用的 { no, text }。编辑草稿和草稿比对共用一份来源。
function toDisplayLines(text) {
  return String(text || '').split('\n').map((line, i) => ({ no: i + 1, text: line }))
}

// 开始编辑：target 为空编辑用例文件；传资源文件路径则编辑关键字所在的 .resource。
async function startEdit(target = '') {
  if (!canEdit.value) {
    ElMessage.warning(editHint.value)
    return false
  }
  const file = target || state.value.file
  // 正在改一份文件时点另一个编辑入口（如「回到用例文件」）：未保存就确认放弃。
  if (editing.value && dirty.value) {
    const name = editTarget.value ? baseName(editTarget.value) : baseName(state.value.file) || '当前文件'
    if (!window.confirm(`放弃对 ${name} 的修改？`)) return false
  }
  if (!file) {
    ElMessage.error('这次调试记录里没有用例文件路径，退出后重新发起调试执行再改代码')
    return false
  }
  // 编辑资源文件：先拉完整源码 + mtime + backups（只读态进的时候没带这些）。
  // 只拉一次，之后编辑期间不再挂新内容：getTestSource 会把开头空行去掉（服务端
  // content 是 `\n`.join(lines)），拿改过的 content 当 draft 会把首行空白吞掉。
  if (target) {
    try {
      const { data } = await api.getTestSource(workspace.value, target)
      frameSource.value = data || {}
    } catch (error) {
      ElMessage.error(errorText(error))
      return false
    }
    // 正文不在这次请求里覆盖展示缓存（展示用去缩进的切片，编辑用原文）。
  }
  const keepScroll = codeEl.value ? codeEl.value.scrollTop : 0
  const original = target
    ? String(frameSource.value?.content || '')
    : codeLines.value.map(line => line.text).join('\n')
  // 编辑资源文件时，滚动位置要落到当前关键字那一行，不是文件第一行。
  const scrollTop = keepScroll
  editTarget.value = target || ''
  draft.value = original
  editOrig.value = original
  saveFail.value = null
  editing.value = true
  nextTick(() => {
    const el = editEl.value
    if (!el) return
    el.focus()
    const rows = draft.value.split('\n')
    // 行高在 CSS 里固定成 20px，和只读态逐行等距，所以这里可以直接按像素换算。
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 20
    // 光标落在：编辑资源文件时是当前关键字所在行，编辑用例文件时是视口顶上那一行。
    // 用户看到的画面和光标位置必须对得上。
    let targetLine = Math.min(rows.length,
      Math.max(1, Math.floor(scrollTop / lineHeight) + 1))
    if (target && frame.value?.lineno) targetLine = Math.min(rows.length, frame.value.lineno)
    const head = rows.slice(0, targetLine - 1)
      .reduce((sum, text) => sum + text.length + 1, 0)
    el.setSelectionRange(head, head + (rows[targetLine - 1] || '').length)
    const applyScroll = () => {
      el.scrollTop = Math.max(0, (targetLine - 4) * lineHeight)
      syncEditScroll()
    }
    applyScroll()
    // 刚挂载的那一帧内容还没排版，scrollTop 会被钳成 0；下一帧再校一次。
    requestAnimationFrame(() => {
      if (Math.abs(el.scrollTop - Math.max(0, (targetLine - 4) * lineHeight)) > 2) applyScroll()
    })
  })
  return true
}

function insertIndent() {
  const el = editEl.value
  if (!el) return
  const { selectionStart: start, selectionEnd: end } = el
  const value = draft.value
  const selected = value.slice(start, end)
  if (selected.includes('\n')) {
    // 选中多行：每行行首都补两个空格，选中范围跟着走。
    const lineStart = value.lastIndexOf('\n', start - 1) + 1
    const block = value.slice(lineStart, end)
    const shifted = block.split('\n').map(line => `  ${line}`).join('\n')
    setDraftAndSelection(value.slice(0, lineStart) + shifted + value.slice(end),
      lineStart, lineStart + shifted.length)
    return
  }
  // 单行/无选中：插入两个空格。Robot 的行内分隔符就是至少两个空格，
  // Tab 字符它根本不认，所以这里不能插真正的 \t。
  setDraftAndSelection(`${value.slice(0, start)}  ${value.slice(end)}`, start + 2, start + 2)
}

function setDraftAndSelection(text, start, end) {
  draft.value = text
  nextTick(() => {
    const el = editEl.value
    if (!el) return
    el.focus()
    el.setSelectionRange(start, end)
    syncEditScroll()
  })
}

function cancelEdit() {
  if (saving.value) return
  const current = editTarget.value
  const msg = current
    ? `放弃对 ${baseName(current)} 的修改？`
    : '放弃这次的修改？'
  if (dirty.value && !window.confirm(msg)) return
  editing.value = false
  editTarget.value = ''
  draft.value = ''
  editOrig.value = ''
  saveFail.value = null
  // 放弃资源文件的编辑：下次再进要重新拉 mtime/backups，不沿用旧快照。
  if (current) frameSource.value = {}
}

function syncEditScroll() {
  if (!editEl.value) return
  if (editLnEl.value) editLnEl.value.scrollTop = editEl.value.scrollTop
  if (editHlEl.value) {
    editHlEl.value.scrollTop = editEl.value.scrollTop
    editHlEl.value.scrollLeft = editEl.value.scrollLeft
  }
}

async function saveAndRun() {
  if (saving.value) return
  if (!dirty.value) {
    editing.value = false
    editTarget.value = ''
    return
  }
  // 没有文件路径就没有「保存」这回事，先去后端拿不到的答案也没意义。
  const file = editFile.value
  const target = editTarget.value
  if (!file) {
    ElMessage.error('这次调试记录里没有用例文件路径，退出后重新发起调试执行再改代码')
    return
  }
  saving.value = true
  let saved = false
  let ms = 0
  try {
    const { data } = await api.saveTestSource({
      workspace: workspace.value,
      path: file,
      content: draft.value,
      mtime: editSource.value?.mtime,
      runId: runId.value,
    })
    saved = true
    ms = data.checked?.ms || 0
    ElMessage.success(ms
      ? `语法校验通过（${(ms / 1000).toFixed(1)}s），已保存`
      : '已保存')
    // 保存后磁盘内容已经变了：刷新只读态缓存，免得之后「编辑」「恢复上一版」
    // 还拿着旧的 mtime 和旧正文。
    editing.value = false
    editTarget.value = ''
    if (target) {
      frameSource.value = {}
      frameCode.value = {}
      loadFrameCode(target)
    } else {
      await loadCode()
    }
  } catch (error) {
    // 校验没过时后端根本没写盘，停在编辑态，光标和内容都还在。
    const message = errorText(error)
    // robot dryrun 只给关键字名、不给行号，这里按名字反查一次：
    // 单元格之间是两个以上空格或 Tab，拆开第一格就是关键字名。
    const hit = /No keyword with name '([^']+)'/.exec(message)
    saveFail.value = { message, line: lineOfKeyword(hit && hit[1]) }
    scrollToLine(saveFail.value.line)
  } finally {
    saving.value = false
  }
  if (!saved) return
  // 内容变了，步骤号和行号的对应关系也变了，旧断点没有意义。
  // 是否立刻重新开始由用户决定；选「稍后手动开始」就停在当前界面。
  const restartNow = await askRestartAfterSave('脚本已保存并校验通过。现在重新开始调试以应用修改吗？')
  if (restartNow) await restart({ keepBreaks: false })
}

function lineOfKeyword(name) {
  if (!name) return 0
  const rows = draft.value.split('\n')
  for (let i = 0; i < rows.length; i += 1) {
    const cells = rows[i].trim().split(/\s{2,}|\t+/)
    if (cells[0] === name) return i + 1
  }
  return 0
}

function scrollToLine(line) {
  if (!line) return
  nextTick(() => {
    const box = editEl.value
    if (!box) return
    // 行高固定 20px（.rd-edit-box 的 line-height），往上留三行让上下文露出来。
    box.scrollTop = Math.max(0, (line - 4) * 20)
    syncEditScroll()
  })
}

async function restorePrev(target = '') {
  const file = target || editFile.value
  if (!file) return
  try {
    const { data } = await api.restoreTestSource({
      workspace: workspace.value, path: file, runId: runId.value,
    })
    ElMessage.success(`已恢复 ${data.restored}`)
    // 资源文件恢复后重新加载并刷新编辑缓存。
    if (target || editTarget.value) {
      frameCode.value = {}
      loadFrameCode(target || editTarget.value)
    } else {
      await loadCode()
    }
    const restartNow = await askRestartAfterSave(
      '已恢复到上一版。现在重新开始调试以应用修改吗？', '恢复成功')
    if (restartNow) await restart({ keepBreaks: false })
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// ---------- 控制 ----------

async function togglePlay() {
  if (runningStage.value) return
  if (state.value.status === 'failed' && !canContinueFailed.value) return
  const action = state.value.status === 'running' ? 'pause' : 'continue'
  try {
    const { data } = await api.controlDebugRun(runId.value, action)
    apply(data)
    if (!finished.value) startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function stepOnce() {
  try {
    const { data } = await api.controlDebugRun(runId.value, 'step')
    apply(data)
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 进入 / 跳出：焦点由 listener 按「当前帧 id」算，前端只发命令，不猜层级。
async function stepInto() {
  try {
    const { data } = await api.controlDebugRun(runId.value, 'into')
    apply(data)
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function stepOut() {
  try {
    const { data } = await api.controlDebugRun(runId.value, 'out')
    apply(data)
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function stopRun() {
  try {
    await api.controlDebugRun(runId.value, 'stop')
    await refresh()
    stopPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function restart(options = {}) {
  restarting.value = true
  // 起不来的话（比如改了用例标题、旧 id 找不到了）要把编辑态还回去：
  // 内容已经写盘了，草稿还在 draft 里，让人能接着改比退回只读更合理。
  const wasEditing = editing.value
  const oldRunId = runId.value
  editing.value = false
  let newRunId = ''
  try {
    // 断点是这次调试里的「意图」，不该因为重开一轮就丢掉——但源码改过之后
    // 步骤号整体位移了，旧断点会落到别的步骤上，那种情况必须由调用方明确传 false。
    const keep = options.keepBreaks === false ? new Set() : new Set(breaks.value)
    const { data } = await api.startDebugRun({
      workspace: workspace.value,
      cases: [route.query.case].filter(Boolean),
      mode: 'pause',
    })
    newRunId = data.run_id
    // 这次 runId 变化由下面 syncRun 统一清场和重拉，watch 不要重复触发一次。
    skipWatcherRunId = newRunId
    await router.replace({ path: '/testrun/debug', query: {
      ...route.query, run: newRunId,
    } })
    // 新一轮会把关键字索引、行号、任务书都重新算一遍；统一走 syncRun 清掉旧画面。
    await syncRun(newRunId, { reset: true, keepBreaks: keep, handleDock: false })
    // 新 run 是新的窗口标题、新的窗口登记：不重建的话调试工具栏就没了。
    await reattachDock(oldRunId, newRunId)
  } catch (error) {
    if (newRunId && skipWatcherRunId === newRunId) skipWatcherRunId = ''
    editing.value = wasEditing
    ElMessage.error(errorText(error))
  } finally {
    restarting.value = false
  }
}

function errorText(error) {
  return (error && error.response && error.response.data && error.response.data.error)
    || (error && error.message) || '操作失败'
}

function leave() {
  if (editing.value && dirty.value && !window.confirm('还有未保存的修改，退出就丢了。确定退出？')) {
    return
  }
  // 退出就是放弃这次调试：留着子进程会让下一次执行报「已经有一次在跑」。
  api.controlDebugRun(runId.value, 'stop').catch(() => {})
  if (dockArmed) {
    api.closeDockPanel(runId.value).catch(() => {})
    api.undockDebug(runId.value).catch(() => {})
  }
  if (isDockWindow.value) {
    window.close()
    return
  }
  if (dockWin.value && !dockWin.value.closed) dockWin.value.close()
  router.push('/recording/runs')
}

// ---------- 滚动跟随 ----------

// 目标行已经在容器可视区里就不动，只有真的看不见才滚。
// 否则每 300ms 轮询更新一次都会把用户手动滚到的位置强行拉回来。
function lineInView(box, line) {
  if (!box || !line) return true
  const b = box.getBoundingClientRect()
  const r = line.getBoundingClientRect()
  // 给上下各留一点余量：贴着边缘算「看不见」，好让它滚到中间。
  const pad = 4
  return r.top >= b.top + pad && r.bottom <= b.bottom - pad
}

// 用户手动滚动后短暂暂停自动跟随：自动跟随只在「当前行变化」时触发，
// 但 300ms 轮询和状态刷新也可能把当前行重新渲染，滚完立刻被拉回会让手动滚动像卡住。
// 程序自己滚产生的 scroll 事件不算用户滚动（否则每次跟随完 1.5 秒内都不会再跟）。
let lastUserScrollAt = 0
let autoScrollUntil = 0
const USER_SCROLL_PAUSE = 1500
function onUserScroll() {
  if (Date.now() < autoScrollUntil) return
  lastUserScrollAt = Date.now()
}
function userScrolling() {
  return Date.now() - lastUserScrollAt < USER_SCROLL_PAUSE
}
function smoothScroll(line, box, instant = false) {
  autoScrollUntil = Date.now() + 800
  line.scrollIntoView({ block: 'center', behavior: instant ? 'auto' : 'smooth' })
}

// `force`：失败定位、调试栏刚展开、源码刚读完这几种情况必须把目标行滚回来——
// 哪怕用户刚才手动滚过。平时跟随当前步仍遵守「刚滚过就先别抢」的规则。
function scrollToCurrent(force = false) {
  const step = currentStep.value
  if (!step || !step.lineno) return
  if (!force && userScrolling()) return
  nextTick(() => {
    const box = codeEl.value
    const line = box?.querySelector(`[data-line="${step.lineno}"]`)
    if (line && box && !lineInView(box, line) && line.scrollIntoView) {
      smoothScroll(line, box, force)
    }
    const item = listEl.value?.querySelector(`[data-no="${step.no}"]`)
    if (item && item.scrollIntoView) item.scrollIntoView({ block: 'nearest' })
  })
}

function scrollToFrame(force = false) {
  const info = frame.value
  if (!info || !info.lineno) return
  if (!force && userScrolling()) return
  nextTick(() => {
    const box = kwEl.value
    const line = box?.querySelector(`[data-kw-line="${info.lineno}"]`)
    if (line && box && !lineInView(box, line) && line.scrollIntoView) {
      smoothScroll(line, box, force)
    }
  })
}

function jumpToFailureLine() {
  const item = loc.value
  const lineNo = Number(item?.line || item?.kw_start || 0)
  if (!lineNo) return
  const useFrame = item?.in_case === false
    || !!(item?.file && state.value.file && item.file !== state.value.file)
  nextTick(() => {
    if (useFrame) {
      const box = kwEl.value
      const line = box?.querySelector(`[data-kw-line="${lineNo}"]`)
      if (line && box) {
        smoothScroll(line, box)
        return
      }
    }
    const box = codeEl.value
    const line = box?.querySelector(`[data-line="${lineNo}"]`)
    if (line && box) smoothScroll(line, box)
  })
}

// 注意要包一层：watch 回调会把 (新值, 旧值) 传进来，直接传 scrollToCurrent
// 会把新步号当成 force，每换一步都无视「刚手动滚过」。
watch(() => state.value.current, () => scrollToCurrent())
// 关键字切了要重画下半栏（内容整体换了），同一关键字内只是行号变化时滚动跟随。
// 跨文件时文件名也得算进 key：同名关键字在两个资源里各有一份，行号可能一样。
watch(() => frame.value && `${frame.value.file}:${frame.value.kw}:${frame.value.lineno}`, () => scrollToFrame())

// 失败定位的三处兜底（只盯 current 会漏）：
// 1) 失败那一刻：运行中的调试栏是收起态（只剩一条竖轨），失败后展开时 .rd-page 是
//    重新挂载的，滚动位置回到 0；而 current 在「正在跑第 4 步」和「第 4 步失败」
//    之间没有变化，watch(current) 不会触发——代码就停在文件顶部，看不到失败那一行。
watch(() => state.value.status === 'failed', (failed) => {
  if (failed) scrollToCurrent(true)
})
// 2) 调试栏从收起态展开：整页重新挂载，当前行 / 关键字行都得重新滚回来。
watch(railMode, (rail) => {
  if (rail) return
  scrollToCurrent(true)
  scrollToFrame(true)
})
// 3) 源码是异步读的：首屏 state 先到、codeLines 后到，watch(current) 早就错过了。
watch(() => codeLines.value.length, (n) => { if (n) scrollToCurrent() })
watch(() => frameViewLines.value.length, (n) => { if (n) scrollToFrame() })
// 退出编辑态 / 从「拾取定位」切回「关键字内」时代码区也是重新挂载的，同样滚回当前行。
watch(editing, (on) => { if (!on) scrollToCurrent() })
watch(bottomTab, (tab) => { if (tab === 'kw') scrollToFrame() })
watch(() => state.value.file, () => {
  frameCode.value = {}
  loadCode()
})

watch(runId, (id) => {
  // restart() 自己会 syncRun，这里不重复清场；其他情况下 runId 变了就整页切到新 run。
  if (id && id === skipWatcherRunId) {
    skipWatcherRunId = ''
    return
  }
  if (!pageActive) return
  if (!id) {
    resetRunView()
    return
  }
  if (loadedRunId === id || loadingRunId === id) return
  syncRun(id, { reset: true })
})

onMounted(async () => {
  if (!runId.value) {
    ElMessage.warning('没有调试会话，先回执行页选一条用例')
    router.replace('/recording/runs')
    return
  }
  document.addEventListener('click', onPickDocClick, true)
  window.addEventListener('storage', onDockRatioStorage)
  window.addEventListener('resize', resetAiPos)
  await syncRun(runId.value, { reset: true })
})

// keep-alive 下从执行页切回来不会重新 mount：补一次刷新，并恢复被离开时停掉的轮询。
onActivated(() => {
  pageActive = true
  // 首次激活紧跟 onMounted（那时 syncRun 已经在跑），跳过。
  if (!activatedOnce) {
    activatedOnce = true
    return
  }
  const id = runId.value
  if (!id || loadingRunId === id) return
  if (loadedRunId !== id) {
    syncRun(id, { reset: true })
    return
  }
  refresh().then(() => {
    if (runId.value !== id) return
    if (!finished.value) startPoll()
    else startSuccessorWatch()
  })
  loadTasks()
})

onDeactivated(() => {
  pageActive = false
  cancelDockCollapse()
  stopDockResize()
  stopPoll()
  stopSuccessorWatch()
  stopTaskPoll()
  leavePreview()
})

onBeforeUnmount(() => {
  pageActive = false
  syncSeq += 1
  if (document.documentElement.dataset.rdHost === 'dock') delete document.documentElement.dataset.rdHost
  cancelDockCollapse()
  leavePreview()
  document.removeEventListener('click', onPickDocClick, true)
  window.removeEventListener('storage', onDockRatioStorage)
  window.removeEventListener('resize', resetAiPos)
  endAiDrag()
  stopDockResize()
  stopPoll()
  stopSuccessorWatch()
  syncAnalysisClock(false)
  stopTaskPoll()
  // 调试栏只是一个展示窗口：关掉它不该把还在跑的调试一起掐死，主界面那边还要继续
  // 单步。真正结束调试的入口是主窗口的「退出」，或者调试栏上的「退出拼接」（它会先
  // 恢复浏览器、再关窗口）。
  if (isDockWindow.value) return
  api.controlDebugRun(runId.value, 'stop').catch(() => {})
})
</script>

<style scoped>
.rd-page {
  /* 和调试回放同一套布局约定：挂在 el-main 里，用 100vh 会多出顶栏和 padding。 */
  position: fixed;
  top: 56px;
  right: 0;
  bottom: 0;
  left: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-page);
  color: var(--ink);

  /* 调试栏代码区配色：浅色 = A（VS Code Light+），深色 = B（GitHub Dark）。
     跟随系统深浅由 useTheme 解析后写到 html[data-theme] 上，这里只认这个属性。 */
  --rd-code-bg: #ffffff;
  --rd-code-head-bg: #f7f9fc;
  --rd-code-head-fg: #5c6a82;
  --rd-code-head-line: #e3e8f0;
  --rd-code-ln-bg: #f7f9fc;
  --rd-code-ln-fg: #9aa4b2;
  --rd-code-ln-line: #e7ebf3;
  --rd-code-fg: #24292f;
  --rd-code-cur-bg: #eaf2ff;
  --rd-code-cur-bar: #2563eb;
  --rd-code-cur-ln: #1d4ed8;
  --rd-code-done-bar: #2da44e;
  --rd-code-done-ln: #1a7f37;
  --rd-code-bad-bar: #cf222e;
  --rd-code-bad-bg: #fff1f0;
  --rd-code-bad-ln: #cf222e;
  --rd-code-break-bg: rgba(207, 34, 46, .045);
  --rd-code-bp: #cf222e;
  --rd-tok-comment: #6e7781;
  --rd-tok-keyword: #0550ae;
  --rd-tok-step: #0550ae;
  --rd-tok-variable: #953800;
  --rd-tok-string: #0a3069;
  --rd-tok-number: #098658;
  --rd-tok-meta: #8250df;
  --rd-tok-title: #1f3a8a;
}
html[data-theme="dark"] .rd-page {
  --rd-code-bg: #0d1117;
  --rd-code-head-bg: #161b22;
  --rd-code-head-fg: #8b949e;
  --rd-code-head-line: #21262d;
  --rd-code-ln-bg: #0b0f14;
  --rd-code-ln-fg: #484f58;
  --rd-code-ln-line: #21262d;
  --rd-code-fg: #c9d1d9;
  --rd-code-cur-bg: rgba(56, 139, 253, .17);
  --rd-code-cur-bar: #58a6ff;
  --rd-code-cur-ln: #79c0ff;
  --rd-code-done-bar: #3fb950;
  --rd-code-done-ln: #3fb950;
  --rd-code-bad-bar: #f85149;
  --rd-code-bad-bg: rgba(248, 81, 73, .15);
  --rd-code-bad-ln: #f85149;
  --rd-code-break-bg: rgba(248, 81, 73, .08);
  --rd-code-bp: #f85149;
  --rd-tok-comment: #8b949e;
  --rd-tok-keyword: #ff7b72;
  --rd-tok-step: #79c0ff;
  --rd-tok-variable: #ffa657;
  --rd-tok-string: #a5d6ff;
  --rd-tok-number: #79c0ff;
  --rd-tok-meta: #7ee787;
  --rd-tok-title: #d2a8ff;
}

.rd-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
  height: 44px;
  padding: 0 16px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--line-soft);
}

.rd-back {
  width: 28px;
  height: 28px;
  border: 1px solid var(--line-ctl);
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}
.rd-back:hover { border-color: var(--line-ctl-hover); color: var(--accent); }

.rd-title { display: flex; align-items: baseline; gap: 9px; margin-right: 4px; min-width: 0; }
.rd-title h1 { margin: 0; font-size: 15px; font-weight: 600; color: var(--ink); white-space: nowrap; }
.rd-sub { font-size: 12px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.rd-badge { font-size: 11.5px; padding: 2px 8px; border-radius: 6px; background: var(--bg-sunken); color: var(--muted); flex: none; }
.rd-badge.running { background: var(--accent-soft); color: var(--accent-ink); }
.rd-badge.paused { background: #fdf3e3; color: #8a5a12; }
.rd-badge.failed { background: var(--danger-soft); color: var(--danger); }
.rd-badge.timeout,
.rd-badge.error { background: var(--danger-soft); color: var(--danger); }
.rd-badge.done { background: #eaf5ee; color: var(--ok); }
.rd-badge.warn { background: #fdf3e3; color: #8a5a12; }
.rd-badge.brk { background: var(--danger-soft); color: var(--danger); }
.rd-elapsed { font-size: 11.5px; color: var(--muted); white-space: nowrap; flex: none; }

.rd-actions { margin-left: auto; display: flex; align-items: center; gap: 6px; flex: none; }

/* 导入告警：整条通栏，和失败横幅同一套节奏（贴着头部，下边框收口）。
   用 warn 那支黄，不要红——它不判失败，只是「这几条关键字一跑就会报找不到」。 */
.rd-warn {
  display: flex;
  gap: 9px;
  flex: none;
  padding: 8px 16px;
  background: var(--warn-soft);
  border-bottom: 1px solid var(--warn-line);
}
.rd-warn-ico {
  width: 14px; height: 14px; margin-top: 1px; flex: none;
  border-radius: 50%;
  background: var(--warn);
  color: #fff;
  font-size: 10px; font-weight: 700; line-height: 14px; text-align: center;
}
.rd-warn-body { min-width: 0; }
.rd-warn-title { font-size: 12.5px; font-weight: 600; color: var(--warn); }
.rd-warn-list { margin: 3px 0 0; padding-left: 15px; }
.rd-warn-list li {
  font-size: 11.5px; line-height: 1.65; color: var(--ink-2);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.rd-warn-file { margin-right: 5px; color: var(--warn); font-family: var(--mono, ui-monospace, monospace); }
.rd-warn-text { font-family: var(--mono, ui-monospace, monospace); }

/* 内部层级：一行等宽小字，超长省略；悬停看完整路径，不要在这里换行把暂停条撑高。 */
.rd-pause-trail {
  margin-top: 3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.5;
  color: var(--accent-ink);
}

/* 暂停条：中性色，不能跟失败横幅抢眼——它只是「等你点一下」，不是出事了。 */
.rd-pause {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  flex: none;
  padding: 9px 16px;
  background: var(--accent-soft);
  border-bottom: 1px solid var(--line-soft);
}
.rd-pause-dot {
  width: 7px; height: 7px; margin-top: 5px; flex: none;
  border-radius: 50%; background: var(--accent);
}
.rd-pause-body { min-width: 0; }
.rd-pause-title { font-size: 13px; font-weight: 600; color: var(--accent-ink); }
.rd-pause-text { margin-top: 2px; font-size: 12px; color: var(--muted); line-height: 1.55; }
.rd-pause-acts { margin-left: auto; flex: none; display: flex; gap: 6px; }

/* 终态结果条：调试跑完（通过 / 失败 / 停止 / 超时 / 异常）都常驻这一条——结果、步骤计数
   一眼看到；「查看报告」打开结果浮窗的报告页签。失败时保留原来那排操作，报错原文完整
   换行摊开不省略：ElementClickInterceptedException 的「其他元素挡住了点击」那半句就在
   400 字之后，砍掉就只剩「点不到」，等于没说原因。 */
.rd-result {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  padding: 6px 10px 7px 12px;
  background: var(--bg-sunken);
  border-bottom: 1px solid var(--line-soft);
}
.rd-result.is-ok { background: var(--ok-soft); border-bottom-color: var(--ok-line); }
.rd-result.is-bad { background: var(--danger-soft); border-bottom-color: var(--danger-line); }
.rd-result-top { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; min-width: 0; }
.rd-result-main {
  flex: 1 1 220px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.rd-result-main:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 4px; }
.rd-result-ico {
  flex: none;
  width: 16px;
  height: 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--muted);
  color: #fff;
  font-size: 10px;
  font-weight: 700;
  line-height: 1;
}
.rd-result.is-ok .rd-result-ico { background: var(--ok); }
.rd-result.is-bad .rd-result-ico { background: var(--danger); }
.rd-result-title { flex: none; font-size: 12.5px; font-weight: 700; color: var(--ink-2); white-space: nowrap; }
.rd-result.is-ok .rd-result-title { color: var(--ok); }
.rd-result.is-bad .rd-result-title { color: var(--danger); }
.rd-result-chip {
  flex: none;
  padding: 1px 7px;
  border: 1px solid var(--line-soft);
  border-radius: 5px;
  background: var(--bg-card);
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
  white-space: nowrap;
}
.rd-result-chip.is-ok { border-color: var(--ok-line); color: var(--ok); }
.rd-result-chip.is-bad { border-color: var(--danger-line); color: var(--danger); }
.rd-result-step {
  flex: 0 1 auto;
  min-width: 0;
  font-size: 11.5px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 分析进行中：把当前进度接在标题后面，一行放不下就省略（完整进度在浮层里）。 */
.rd-result-live {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 操作区：四个按钮统一高度 / 圆角 / 字号 / 间距，只靠填充区分主次——
   继续执行脚本=淡强调底，AI 分析=实心强调，拾取 / 查看报告=中性描边；
   不再让两种蓝色描边和实心蓝混在一排里。 */
.rd-result-acts { flex: none; display: flex; align-items: center; gap: 6px; margin-left: auto; }
.rd-result-acts .rd-mini {
  height: 26px;
  min-width: 56px;
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid var(--line-ctl);
  border-radius: 7px;
  background: transparent;
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  transition: background .15s ease, border-color .15s ease, color .15s ease;
}
.rd-result-acts .rd-mini:hover:not(:disabled) {
  border-color: var(--line-ctl-hover);
  background: var(--bg-card);
  color: var(--ink);
}
.rd-result-acts .rd-mini:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rd-result-acts .rd-ai-spark { margin-right: 0; }
.rd-result-acts .rd-mini.is-continue {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent-ink);
  font-weight: 600;
}
.rd-result-acts .rd-mini.is-continue:hover:not(:disabled) {
  border-color: var(--accent-line);
  background: var(--accent-soft-hover);
  color: var(--accent-ink);
}
.rd-result-acts .rd-mini.is-warn {
  border-color: var(--warn-line);
  background: var(--warn-soft);
  color: var(--warn);
}
.rd-result-acts .rd-mini.is-warn:hover:not(:disabled) {
  border-color: var(--warn);
  background: var(--warn-soft);
  color: var(--warn);
}
.rd-result-acts .rd-mini.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
  font-weight: 600;
}
.rd-result-acts .rd-mini.primary:hover:not(:disabled) {
  border-color: var(--accent-hover);
  background: var(--accent-hover);
  color: #fff;
}
/* 报错原文：整段换行铺开、可选中复制；只有真长到离谱才在框内滚动，平时不出滚动条。 */
.rd-result-err {
  max-height: 30vh;
  overflow-y: auto;
  padding: 5px 8px;
  border: 1px solid var(--danger-line);
  border-radius: 5px;
  background: var(--bg-card);
  color: var(--ink-2);
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
  font-size: 11.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  cursor: pointer;
  user-select: text;
}
.rd-result-err:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rd-result-hint { font-size: 11.5px; color: var(--muted); line-height: 1.5; }
.rd-ai-spark { margin-right: 4px; font-size: 11px; }

/* 结果浮窗头部：中性表面 + 48px 单行——状态点、标题、分段页签、操作按钮排在同一条里。
   红色只留在状态点上，不再用整条红底 + 红标题压住内容。 */
.rd-diag-head {
  padding: 0 14px 0 16px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--line-soft);
}
.rd-ai-dialog-top { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }
.rd-diag-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--danger); flex: none; }
.rd-diag-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; font-weight: 600; color: var(--ink); }
.rd-diag-sub { font-weight: 400; color: var(--muted); }
.rd-diag-acts { margin-left: 4px; flex: none; display: flex; align-items: center; gap: 6px; }
.rd-diag-acts :deep(.el-button) { height: 26px; border-radius: 7px; font-size: 12px; }
/* 描边小按钮：底色收到全透明，描边/文字都走当前主题的强调色，不再写死蓝色。 */
.rd-diag-acts :deep(.el-button--primary.is-plain) {
  background: transparent;
  border-color: var(--accent-line);
  color: var(--accent-ink);
}
.rd-diag-acts :deep(.el-button--primary.is-plain:not(.is-disabled):hover) {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent-ink);
}
.rd-diag-hint { margin-top: 5px; padding-left: 14px; font-size: 12px; color: var(--ink-2); line-height: 1.6; }
.rd-diag-body { flex: 1; min-height: 0; overflow: auto; padding: 0; }
/* AI 页签保留原来的正文留白；报告页签各分区自己带左右 18px 内边距。 */
.rd-ai-pane { padding: 14px 18px 16px; }

/* AI 诊断浮层：非模态浮窗——整层不接收鼠标事件（不挡下面的编辑按钮和代码），
   只有浮窗本身可点；任务书弹窗 z-index 更高，图片查看器再高一层。 */
.rd-ai-layer {
  position: fixed; inset: 0; z-index: 1850;
  /* 居中但不铺满：比原来窄一半，两侧代码区和右上角的「编辑」按钮都露在外面。 */
  display: flex; align-items: center; justify-content: center;
  padding: 12px;
  pointer-events: none;
}
.rd-ai-pos { pointer-events: auto; display: flex; max-width: 100%; max-height: 100%; }
.rd-ai-dialog {
  width: min(680px, calc(100vw - 24px));
  height: min(900px, calc(100vh - 24px));
  max-height: calc(100vh - 24px);
  display: flex; flex-direction: column;
  transition: height .24s cubic-bezier(.2, .8, .2, 1);
  overflow: hidden;
  outline: none;
  border: 1px solid var(--line-soft);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: 0 20px 56px rgba(0, 0, 0, .34), 0 2px 8px rgba(0, 0, 0, .18);
}
.rd-ai-dialog.is-live { height: min(500px, calc(100vh - 24px)); }
/* 报告页签按内容自适应高度：通过的运行只有几行步骤，不该在下面留一大块白。 */
.rd-ai-dialog.is-report { height: auto; }
.rd-ai-dialog:focus-visible { outline: none; }
.rd-ai-dialog-head { flex: none; display: flex; align-items: center; height: 48px; cursor: move; user-select: none; }
.rd-ai-dialog.is-dragging { user-select: none; }
.rd-ai-dialog.is-dragging .rd-ai-dialog-head { cursor: grabbing; }
.rd-ai-dialog .rd-diag-body { flex: 1; min-height: 0; overflow: auto; }
.rd-ai-dialog-foot {
  flex: none; display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex-wrap: wrap;
  padding: 10px 18px; border-top: 1px solid var(--line-soft);
  background: var(--bg-card);
}
.rd-ai-modal-enter-active .rd-ai-dialog {
  transition: transform .22s cubic-bezier(.2, .8, .2, 1), opacity .18s ease;
  transform-origin: 50% 18%;
}
.rd-ai-modal-leave-active .rd-ai-dialog {
  transition: transform .14s ease, opacity .12s ease;
  transform-origin: 50% 18%;
}
.rd-ai-modal-enter-from .rd-ai-dialog { opacity: 0; transform: translateY(10px) scale(.965); }
.rd-ai-modal-leave-to .rd-ai-dialog { opacity: 0; transform: translateY(5px) scale(.985); }
.rd-ai-live-foot-note { margin-right: auto; font-size: 11px; color: var(--muted); }
@media (max-width: 640px) {
  .rd-diag-sub { display: none; }
  .rd-ai-tab { padding: 0 9px; }
  .rd-ai-dialog-foot { padding-left: 14px; padding-right: 14px; }
  .rd-rep-hero, .rd-rep-sec { padding-left: 14px; padding-right: 14px; }
  .rd-ai-pane { padding-left: 14px; padding-right: 14px; }
}
@media (max-width: 560px) {
  .rd-result { gap: 4px; padding-left: 8px; padding-right: 6px; }
  .rd-result-tag { display: none; }
  .rd-result-acts { gap: 4px; }
  .rd-result-acts .rd-mini { min-width: 0; padding: 0 8px; }
  .rd-ai-layer { padding: 8px; }
  .rd-ai-dialog {
    width: calc(100vw - 16px);
    height: calc(100vh - 16px);
    max-height: calc(100vh - 16px);
  }
  .rd-ai-dialog.is-live { height: min(500px, calc(100vh - 16px)); }
}

/* 结果浮窗按结局换色：失败 / 超时 / 异常=红（默认），通过=绿，手动停止=灰。
   只给状态点换色，头部保持中性表面，避免整条红/绿底把弹窗染成另一套东西。 */
.rd-ai-dialog.is-ok .rd-diag-dot { background: var(--ok); }
.rd-ai-dialog.is-muted .rd-diag-dot { background: var(--muted); }
/* 浮窗页签：测试报告 / AI 分析，分段控件样式（底槽 + 选中项浮起）。只有失败时才摆第二个。 */
.rd-ai-tabs {
  display: flex; align-items: center; gap: 2px;
  margin-left: auto;
  padding: 2px;
  height: 30px;
  border-radius: 8px;
  background: var(--bg-sunken);
}
.rd-ai-tab {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 12px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  transition: background .15s ease, color .15s ease;
}
.rd-ai-tab:hover { color: var(--ink); }
.rd-ai-tab.is-on {
  background: var(--bg-card);
  color: var(--ink);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(16, 24, 40, .16);
}
.rd-ai-tab:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rd-ai-tab .rd-ai-spark { margin-right: 0; }
.rd-ai-tab-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
  animation: rd-ai-breathe 1.4s ease-in-out infinite;
}
/* AI 页签里那句「现场还保留着」的提示：以前在浮窗头里，现在跟正文走。 */
.rd-ai-hint { margin: 0 0 6px; padding-left: 0; }

/* ---------- 调试栏窗口（dock=1）专用弹窗皮肤 ----------
   系统调试页和调试栏窗口共用 RunDebug.vue，但弹窗是两套皮肤：上面那套是系统页的
   居中浮窗（680px 卡片、可拖动）；下面这套是调试栏自己的嵌入式面板——贴满它那个
   窄窗口、无圆角无投影、顶部一条状态色细线、头部更紧凑，也不支持拖动。
   两边用 html[data-rd-host="dock"] 隔开，以后改系统页的浮窗不会再带到调试栏里。 */
html[data-rd-host="dock"] .rd-ai-layer { padding: 0; align-items: stretch; justify-content: stretch; }
html[data-rd-host="dock"] .rd-ai-pos { width: 100%; height: 100%; max-width: none; max-height: none; justify-content: center; }
html[data-rd-host="dock"] .rd-ai-dialog {
  box-sizing: border-box;
  width: min(560px, 100%);
  height: 100%;
  max-height: none;
  border: 0;
  border-top: 3px solid var(--danger);
  border-radius: 0;
  background: var(--bg-card);
  box-shadow: none;
  transition: none;
}
html[data-rd-host="dock"] .rd-ai-dialog.is-ok { border-top-color: var(--ok); }
html[data-rd-host="dock"] .rd-ai-dialog.is-muted { border-top-color: var(--muted); }
html[data-rd-host="dock"] .rd-ai-dialog.is-live,
html[data-rd-host="dock"] .rd-ai-dialog.is-report { height: 100%; }
html[data-rd-host="dock"] .rd-ai-dialog-head {
  height: 42px;
  padding: 0 10px 0 12px;
  cursor: default;
}
html[data-rd-host="dock"] .rd-ai-dialog .rd-diag-title { color: var(--danger); font-weight: 700; }
html[data-rd-host="dock"] .rd-ai-dialog.is-ok .rd-diag-title { color: var(--ok); }
html[data-rd-host="dock"] .rd-ai-dialog.is-muted .rd-diag-title { color: var(--muted); }
html[data-rd-host="dock"] .rd-ai-dialog .rd-diag-sub { color: var(--muted); font-weight: 400; }
html[data-rd-host="dock"] .rd-ai-dialog .rd-ai-pane { padding: 12px 12px 14px; }
html[data-rd-host="dock"] .rd-ai-dialog .rd-ai-dialog-foot { padding: 8px 12px; }
html[data-rd-host="dock"] .rd-ai-dialog .rd-rep-hero,
html[data-rd-host="dock"] .rd-ai-dialog .rd-rep-sec { padding-left: 12px; padding-right: 12px; }
/* 嵌入式面板不做浮窗那种缩放弹入，只淡入，避免整块界面“弹”一下。 */
html[data-rd-host="dock"] .rd-ai-modal-enter-active .rd-ai-dialog,
html[data-rd-host="dock"] .rd-ai-modal-leave-active .rd-ai-dialog { transition: opacity .14s ease; }
html[data-rd-host="dock"] .rd-ai-modal-enter-from .rd-ai-dialog,
html[data-rd-host="dock"] .rd-ai-modal-leave-to .rd-ai-dialog { opacity: 0; transform: none; }

/* ---------- 测试报告页签 ---------- */
.rd-rep { display: flex; flex-direction: column; gap: 0; }
/* 报告主体：去掉红底卡片堆叠，分区之间只用 1px 细线；状态色留给图标、徽标和左细条。 */
.rd-rep-hero {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 16px 18px 14px;
  border: 0;
  border-bottom: 1px solid var(--line-soft);
  border-radius: 0;
  background: transparent;
}
.rd-rep-hero-ico {
  flex: none;
  width: 20px;
  height: 20px;
  margin-top: 1px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--muted);
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}
.rd-rep-hero.is-ok .rd-rep-hero-ico { background: var(--ok); }
.rd-rep-hero.is-bad .rd-rep-hero-ico { background: var(--danger); }
.rd-rep-hero-main { flex: 1; min-width: 0; }
.rd-rep-hero-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.rd-rep-hero-title { font-size: 14px; font-weight: 700; line-height: 1.5; color: var(--ink); }
.rd-rep-hero.is-ok .rd-rep-hero-title { color: var(--ok); }
.rd-rep-hero.is-bad .rd-rep-hero-title { color: var(--danger); }
.rd-rep-chip {
  padding: 1px 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
  white-space: nowrap;
}
.rd-rep-chip.is-ok { color: var(--ok); }
.rd-rep-chip.is-bad { color: var(--danger); }
.rd-rep-hero-name {
  margin-top: 3px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rd-rep-hero-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 10px;
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.rd-rep-hero-file {
  flex: 1 1 100%;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  color: var(--faint);
}
.rd-rep-sec { display: flex; flex-direction: column; gap: 8px; padding: 14px 18px; border-bottom: 1px solid var(--line-faint); }
.rd-rep-sec:last-child { border-bottom: 0; }
.rd-rep-sec-head { display: flex; align-items: center; gap: 8px; }
.rd-rep-sec-title { font-size: 11.5px; font-weight: 600; color: var(--muted); letter-spacing: .03em; }
.rd-rep-sec-note { margin-left: auto; font-size: 11px; color: var(--faint); }
.rd-rep-sec-head .rd-mini { margin-left: auto; }
.rd-rep-err {
  padding: 10px 12px;
  border: 0;
  border-left: 3px solid var(--danger);
  border-radius: 0 6px 6px 0;
  background: var(--bg-code);
  color: #ffb3ad;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}
.rd-rep-shot {
  display: block;
  max-height: 210px;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  background: var(--bg-sunken);
  cursor: zoom-in;
}
.rd-rep-shot img { display: block; width: 100%; max-height: 208px; object-fit: cover; object-position: top; transition: transform .2s ease; }
.rd-rep-shot:hover img { transform: scale(1.02); }
.rd-rep-shot:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rd-rep-steps { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 0; }
.rd-rep-step {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 4px;
  border: 0;
  border-bottom: 1px solid var(--line-faint);
  border-radius: 0;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.rd-rep-step:hover { background: var(--bg-hover); }
.rd-rep-step.is-static { cursor: default; }
.rd-rep-step.is-static:hover { background: transparent; }
.rd-rep-step:focus-visible { outline: 2px solid var(--accent); outline-offset: -1px; }
.rd-rep-step-mark {
  flex: none;
  width: 16px;
  height: 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--line-soft);
  color: var(--muted);
  font-size: 9.5px;
  font-weight: 700;
  line-height: 1;
}
.rd-rep-step.is-ok .rd-rep-step-mark { background: var(--ok); color: #fff; }
.rd-rep-step.is-bad .rd-rep-step-mark { background: var(--danger); color: #fff; }
.rd-rep-step.is-run .rd-rep-step-mark { background: var(--accent); color: #fff; }
.rd-rep-step-no { flex: none; width: 16px; text-align: right; font-size: 11px; color: var(--faint); font-variant-numeric: tabular-nums; }
.rd-rep-step-name {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 12.5px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rd-rep-step.is-bad .rd-rep-step-name { color: var(--danger); font-weight: 600; }
.rd-rep-step.is-skip .rd-rep-step-name { color: var(--muted); }
.rd-rep-step-bar {
  flex: none;
  width: 56px;
  height: 4px;
  border-radius: 999px;
  overflow: hidden;
  background: var(--line-soft);
}
.rd-rep-step-bar i { display: block; height: 100%; border-radius: inherit; background: var(--ok); opacity: .55; }
.rd-rep-step.is-bad .rd-rep-step-bar i { background: var(--danger); opacity: .8; }
.rd-rep-step.is-run .rd-rep-step-bar i { background: var(--accent); opacity: .8; }
.rd-rep-step.is-skip .rd-rep-step-bar { visibility: hidden; }
.rd-rep-step-ms { flex: none; width: 46px; text-align: right; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
.rd-rep-step-err {
  margin: 0 0 8px 29px;
  padding: 0 0 0 9px;
  border-left: 2px solid var(--danger);
  color: var(--danger);
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
}
.rd-rep-stages { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 0; }
.rd-rep-stage { padding: 7px 4px; border-radius: 0; border-bottom: 1px solid var(--line-faint); background: transparent; }
.rd-rep-stage:last-child { border-bottom: 0; }
.rd-rep-stage-row { display: flex; align-items: center; gap: 6px; min-width: 0; }
.rd-rep-stage-mark {
  flex: none;
  width: 15px;
  height: 15px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--muted);
  color: #fff;
  font-size: 9px;
  font-weight: 700;
  line-height: 1;
}
.rd-rep-stage.is-ok .rd-rep-stage-mark { background: var(--ok); }
.rd-rep-stage.is-bad .rd-rep-stage-mark { background: var(--danger); }
.rd-rep-stage-label { flex: none; font-size: 12px; font-weight: 600; color: var(--ink-2); }
.rd-rep-stage-name { flex: 1; min-width: 0; font-size: 12px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rd-rep-stage-ms { flex: none; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
.rd-rep-stage-issues { margin: 5px 0 0 21px; display: flex; flex-direction: column; gap: 3px; }
.rd-rep-stage-issues-k { font-size: 11px; color: var(--warn); }
.rd-rep-stage-issue { display: flex; align-items: baseline; gap: 5px; min-width: 0; font-size: 11px; color: var(--muted); }
.rd-rep-stage-issue-name { flex: none; font-weight: 600; color: var(--ink-2); }
.rd-rep-stage-issue-n { flex: none; color: var(--warn); }
.rd-rep-stage-issue-msg { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.rd-ai-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.rd-ai-title { font-size: 12px; font-weight: 700; color: var(--accent-ink); margin-right: 2px; white-space: nowrap; }
.rd-ai-state { font-size: 12px; color: var(--muted); }
.rd-ai-state.bad { color: var(--danger); }
.rd-ai-tag {
  font-size: 11px; line-height: 1.3; padding: 2px 8px; border-radius: 5px;
  background: var(--danger-soft); color: var(--danger); white-space: nowrap;
}
.rd-ai-tag.muted { background: transparent; color: var(--muted); border: 1px solid var(--line-soft); }
/* 诊断标签按大类着色：定位/脚本用红，元素/断言/前置/数据用橙，等待/环境用蓝，其它用灰。 */
.rd-ai-tag.is-locator { background: var(--danger-soft); color: var(--danger); }
.rd-ai-tag.is-script { background: var(--danger-soft); color: var(--danger); }
.rd-ai-tag.is-element { background: var(--warn-soft); color: var(--warn); }
.rd-ai-tag.is-assert { background: var(--warn-soft); color: var(--warn); }
.rd-ai-tag.is-setup { background: var(--warn-soft); color: var(--warn); }
.rd-ai-tag.is-data { background: var(--warn-soft); color: var(--warn); }
.rd-ai-tag.is-timing { background: var(--accent-soft); color: var(--accent-ink); }
.rd-ai-tag.is-env { background: var(--accent-soft); color: var(--accent-ink); }
.rd-ai-tag.is-other { background: var(--bg-sunken); color: var(--muted); }
.rd-ai-meta {
  margin-left: auto; font-size: 11px; color: var(--muted); white-space: nowrap;
  font-family: var(--mono, ui-monospace, monospace);
}
/* 失败截图缩略图：24px 见方，只证明「分析时看的是这张」，要看细节点开原图。
   放头行是为了不把面板撑高——用户要的是结论，不是一张图占掉三行。 */
/* 截图缩略图（现在只有失败瞬间这一张，老记录可能带多张）。仍只占头行一排。 */
.rd-ai-shots { flex: none; display: flex; align-items: center; gap: 4px; }
.rd-ai-shot {
  flex: none; width: 24px; height: 24px; padding: 0; border-radius: 4px; overflow: hidden;
  border: 1px solid var(--line-soft); background: var(--bg-sunken);
  display: block; line-height: 0; cursor: zoom-in; appearance: none;
}
.rd-ai-shot img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .15s ease; }
.rd-ai-shot:hover { border-color: var(--accent-ink); }
.rd-ai-shot:hover img { transform: scale(1.06); }
.rd-ai-shot:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rd-ai-shot-note { flex: none; font-size: 11px; color: var(--muted); white-space: nowrap; }
.rd-ai-pending { margin-top: 8px; font-size: 12.5px; color: var(--muted); line-height: 1.7; }
.rd-ai-pending.bad { color: var(--danger); }
.rd-ai-body { margin-top: 8px; }
.rd-ai-live-inline {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 12px; font-weight: 600; color: var(--accent-ink); white-space: nowrap;
}
.rd-ai-live-inline i, .rd-ai-live-dot {
  display: inline-block; flex: none; width: 7px; height: 7px; border-radius: 50%;
  background: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft);
  animation: rd-ai-breathe 1.4s ease-in-out infinite;
}
.rd-ai-process {
  margin-top: 8px; padding: 12px;
  border: 1px solid var(--line-soft); border-radius: 10px;
  background: var(--bg-sunken);
}
.rd-ai-process-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.rd-ai-process-state { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 12.5px; color: var(--ink); }
.rd-ai-process-state b { font-weight: 600; }
.rd-ai-live-time {
  flex: none; margin-left: auto; color: var(--muted);
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; font-variant-numeric: tabular-nums; white-space: nowrap;
}
.rd-ai-process-track {
  position: relative; height: 3px; margin: 10px 0 12px; overflow: hidden;
  border-radius: 999px; background: var(--line-soft);
}
.rd-ai-process-track span {
  position: absolute; top: 0; bottom: 0; left: 0; width: 34%; border-radius: inherit;
  background: linear-gradient(90deg, transparent, var(--accent), transparent);
  animation: rd-ai-scan 1.8s ease-in-out infinite;
}
.rd-ai-process-steps {
  display: flex; align-items: center; flex-wrap: wrap; gap: 5px;
  margin: 0; padding: 0; list-style: none;
  font-size: 11px; color: var(--faint);
}
.rd-ai-process-steps li { display: inline-flex; align-items: center; gap: 5px; }
.rd-ai-process-steps li + li::before {
  content: ''; width: 14px; height: 1px; margin: 0 4px; background: var(--line-ctl);
}
.rd-ai-step-mark {
  display: inline-flex; align-items: center; justify-content: center; flex: none;
  width: 14px; height: 14px; border: 1px solid var(--line-ctl); border-radius: 50%;
  font-size: 9px; line-height: 1; color: transparent;
}
.rd-ai-process-steps li.is-done { color: var(--ink-2); }
.rd-ai-process-steps li.is-done .rd-ai-step-mark { border-color: var(--ok); background: var(--ok); color: #fff; }
.rd-ai-process-steps li.is-active { color: var(--accent-ink); font-weight: 600; }
.rd-ai-process-steps li.is-active .rd-ai-step-mark {
  border-color: var(--accent); background: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft);
}
.rd-ai-activity {
  display: flex; align-items: flex-start; gap: 8px; margin-top: 12px; padding: 9px 10px;
  border: 1px solid var(--line-faint); border-radius: 8px; background: var(--bg-card);
}
.rd-ai-activity-mark { flex: none; color: var(--accent); font-size: 13px; line-height: 1.55; }
.rd-ai-activity-title { margin-bottom: 2px; font-size: 10.5px; color: var(--muted); }
.rd-ai-activity-text { font-size: 12.5px; line-height: 1.55; color: var(--ink); word-break: break-word; }
.rd-ai-skeleton { display: flex; flex-direction: column; gap: 9px; margin-top: 12px; }
.rd-ai-skeleton-row { display: flex; align-items: flex-start; gap: 10px; }
.rd-ai-skeleton-k { flex: none; width: 30px; font-size: 11px; line-height: 1.6; color: var(--faint); }
.rd-ai-skeleton-lines { flex: 1; display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.rd-ai-skeleton-lines i {
  display: block; height: 9px; border-radius: 5px;
  background: linear-gradient(90deg, var(--bg-card) 25%, var(--line-soft) 50%, var(--bg-card) 75%);
  background-size: 200% 100%; animation: rd-ai-shimmer 1.7s linear infinite;
}
.rd-ai-skeleton-lines i.is-full { width: 100%; }
.rd-ai-skeleton-lines i.is-wide { width: 78%; }
.rd-ai-skeleton-lines i.is-mid { width: 56%; }
.rd-ai-result-in { animation: rd-ai-result-in .24s cubic-bezier(.2, .8, .2, 1) both; }
@keyframes rd-ai-breathe {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: .45; transform: scale(.8); }
}
@keyframes rd-ai-scan {
  0% { left: -36%; }
  100% { left: 102%; }
}
@keyframes rd-ai-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
@keyframes rd-ai-result-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}
/* 报错 / 原因 / 位置 / 改法 共用一条 30px 标签列，正文都从 38px 开始，读起来是一列。
   行与行之间用细线分隔，内容再多也是一行一件事。 */
.rd-ai-line { display: flex; gap: 8px; margin: 0; padding: 8px 0; border-top: 1px solid var(--line-faint); }
.rd-ai-body > .rd-ai-line:first-child { border-top: none; padding-top: 4px; }
.rd-ai-k { flex: none; width: 30px; font-size: 11.5px; color: var(--muted); line-height: 1.75; }
.rd-ai-mean { font-size: 12.5px; color: var(--ink-2); line-height: 1.7; }
/* 报错行：上面原始报错（等宽红调），下面 AI 的一句话翻译；两者放同一行，不再分两块重复看。 */
.rd-ai-errwrap { flex: 1; min-width: 0; }
.rd-ai-errbox { display: flex; align-items: flex-start; gap: 8px; }
.rd-ai-errtext {
  flex: 1; min-width: 0; font-family: var(--mono, ui-monospace, monospace);
  font-size: 12px; line-height: 1.65; color: var(--danger);
  background: var(--danger-soft); border-radius: 5px; padding: 3px 8px;
  white-space: pre-wrap; overflow-wrap: anywhere;
}
.rd-ai-errcopy { flex: none; }
.rd-ai-errmean { margin-top: 5px; font-size: 13px; color: var(--ink); }
/* 原因是这一段的主体：正常字重、行高放宽。一百多字加粗会压成一坨。 */
.rd-ai-reason { font-size: 13px; color: var(--ink); line-height: 1.8; }
/* AI 文本里的关键字/变量/定位/提示原文：只加粗提亮，不换颜色和底色——一段话里
   被包起来的词太多会花，3~6 个刚好看得出来。 */
.rd-ai-reason :deep(.rd-kw), .rd-ai-mean :deep(.rd-kw), .rd-ai-probe :deep(.rd-kw) {
  font-weight: 600; color: var(--ink);
}
.rd-ai-reason :deep(.rd-quote), .rd-ai-probe :deep(.rd-quote) {
  font-weight: 600; color: var(--ink);
}
.rd-ai-probe { font-size: 12.5px; color: var(--ink-2); line-height: 1.7; }
.rd-ai-loc { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.rd-ai-file { font-size: 12.5px; line-height: 1.6; color: var(--ink-2); word-break: break-all; }
.rd-ai-dir { color: var(--muted); }
.rd-ai-name { font-weight: 500; color: var(--ink); }
.rd-ai-ln {
  margin-left: 6px; font-family: ui-monospace, Consolas, monospace;
  font-size: 11.5px; color: var(--accent-ink);
}
.rd-ai-ln.is-muted { color: var(--faint); }
.rd-ai-src {
  display: inline-block; max-width: 100%;
  /* 浮窗收窄到 520 后，出错那一行要能换行看全，不再用省略号截断。 */
  white-space: pre-wrap; word-break: break-all; padding: 1px 6px; border-radius: 4px;
  background: var(--bg-sunken); border: 1px solid var(--line-faint);
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; color: var(--ink-2);
}
.rd-ai-fixes { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
/* 每条改法一个小块：编号圆点 + 标题/说明；命令和 patch 卡片收在块里，不再散在文字中间。 */
.rd-ai-fix-row {
  display: flex; gap: 8px; font-size: 12.5px; line-height: 1.7; color: var(--ink-2);
  padding: 9px 10px; border: 1px solid var(--line-soft); border-radius: 8px;
  background: var(--bg-hover);
}
.rd-ai-num {
  flex: none; width: 18px; height: 18px; margin-top: 2px; border-radius: 50%;
  background: var(--accent-soft); color: var(--accent-ink);
  font-size: 11px; font-weight: 700; line-height: 18px; text-align: center;
}
.rd-ai-fix-text { min-width: 0; flex: 1; }
.rd-ai-fix-head { line-height: 1.7; }
.rd-ai-fix-label { font-weight: 600; color: var(--ink); }
.rd-ai-sep { margin: 0 4px; color: var(--faint); }
.rd-ai-advice-only {
  margin-left: 6px; font-size: 10.5px; line-height: 1.6; padding: 0 5px;
  border-radius: 4px; vertical-align: 1px; white-space: nowrap;
  color: var(--muted); background: var(--bg-sunken); border: 1px solid var(--line-faint);
}
/* 仅建议也能带一条可直接复制的手工命令（缺库 pip install 等），避免只给包名让用户自己拼。 */
.rd-ai-command {
  margin-top: 5px; display: flex; align-items: flex-start; gap: 8px;
  padding: 6px 8px; border: 1px solid var(--line-soft); border-radius: 6px;
  background: var(--bg-sunken);
}
.rd-ai-command-k { flex: none; font-size: 11px; line-height: 1.8; color: var(--muted); }
.rd-ai-command-text {
  flex: 1; min-width: 0; font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; line-height: 1.8; color: var(--ink); white-space: pre-wrap; overflow-wrap: anywhere;
}
.rd-ai-command-copy { flex: none; }
/* 结构化改法卡片：文件/行号 + 红绿 diff + 执行按钮。纯方向建议不渲染这块。 */
.rd-ai-patch {
  margin-top: 5px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: var(--bg-card);
  overflow: hidden;
}
.rd-ai-patch-head {
  display: flex; align-items: center; gap: 6px;
  padding: 5px 8px;
  background: var(--bg-sunken);
  border-bottom: 1px solid var(--line-soft);
  flex-wrap: wrap;
}
.rd-ai-patch-file {
  min-width: 0; max-width: 100%;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; color: var(--ink);
}
.rd-ai-patch-pos {
  flex: none; font-size: 11px; color: var(--accent-ink);
  padding: 0 5px; border-radius: 4px; background: var(--accent-soft);
  line-height: 1.7;
}
.rd-ai-patch-state {
  flex: none; font-size: 10.5px; line-height: 1.6; padding: 0 5px; border-radius: 4px;
}
.rd-ai-patch-state.is-done { color: #1d9e75; background: rgba(29, 158, 117, .12); }
.rd-ai-patch-state.is-reverted { color: var(--muted); background: var(--bg-sunken); }
.rd-ai-patch-acts { margin-left: auto; flex: none; display: flex; gap: 4px; }
.rd-ai-patch-acts .rd-mini.is-primary {
  color: var(--accent-ink); border-color: rgba(10, 132, 255, .45);
  background: var(--accent-soft);
}
.rd-ai-patch-acts .rd-mini.is-primary:hover:not(:disabled) { border-color: var(--accent-ink); }
.rd-ai-action-body {
  padding: 6px 8px; font-size: 11.5px; line-height: 1.65; color: var(--ink-2);
  word-break: break-word;
}
.rd-ai-patch-edit { padding: 4px 0; }
.rd-ai-patch-edit + .rd-ai-patch-edit { border-top: 1px dashed var(--line-soft); }
.rd-ai-diff {
  display: flex; align-items: flex-start; gap: 6px;
  padding: 1px 8px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; line-height: 1.65;
}
.rd-ai-diff.is-del { background: rgba(255, 69, 58, .07); color: var(--danger); }
.rd-ai-diff.is-add { background: rgba(52, 199, 89, .08); color: var(--ok); }
.rd-ai-diff-ln {
  flex: none; width: 26px; text-align: right; color: var(--faint);
  user-select: none;
}
.rd-ai-diff-sign { flex: none; width: 10px; user-select: none; }
.rd-ai-diff-src { flex: 1; min-width: 0; white-space: pre-wrap; word-break: break-all; }
.rd-ai-more {
  margin: 8px 0 0 38px; padding: 0; border: 0; background: transparent;
  color: var(--accent-ink); font-size: 11.5px; line-height: 1.6;
  display: inline-flex; align-items: center; gap: 3px;
}
.rd-ai-more:hover { text-decoration: underline; }
.rd-ai-caret { display: inline-block; transition: transform .15s; }
.rd-ai-caret.is-open { transform: rotate(90deg); }
.rd-ai-deep { margin: 8px 0 0 38px; padding-top: 8px; border-top: 1px solid var(--line-soft); }
.rd-ai-block { margin-top: 10px; }
.rd-ai-label { font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 4px; }
.rd-ai-list { margin: 0; padding-left: 16px; }
.rd-ai-list li { font-size: 12px; color: var(--ink-2); line-height: 1.7; }
.rd-ai-fix { margin-top: 8px; }
.rd-ai-where { font-size: 11.5px; color: var(--muted); font-family: var(--mono, ui-monospace, monospace); }
.rd-ai-code {
  margin: 5px 0 0; padding: 6px 8px; font-size: 12px;
  font-family: var(--mono, ui-monospace, monospace);
  white-space: pre-wrap; word-break: break-all;
  border-radius: 4px; background: var(--bg-sunken);
}
.rd-ai-code.bad { color: var(--danger); }
.rd-ai-code.good { color: var(--ok); }

/* AI 分析页签底部：用户自己的修复需求 → AI 生成任务书（只读）。 */
.rd-ai-req {
  margin-top: 14px; padding: 10px 12px 11px;
  border: 1px solid var(--line-soft); border-radius: 8px;
  background: var(--bg-sunken);
}
.rd-ai-req-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
.rd-ai-req-title { font-size: 12px; font-weight: 600; color: var(--ink); }
.rd-ai-req-sub { font-size: 11.5px; color: var(--muted); line-height: 1.5; }
.rd-ai-req-input {
  display: block; width: 100%; box-sizing: border-box;
  min-height: 52px; max-height: 120px; resize: vertical;
  padding: 7px 9px;
  border: 1px solid var(--line-ctl); border-radius: 7px;
  background: var(--bg-card); color: var(--ink);
  font: inherit; font-size: 12.5px; line-height: 1.6;
  outline: none;
}
.rd-ai-req-input::placeholder { color: var(--faint); }
.rd-ai-req-input:focus { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.rd-ai-req-input:disabled { opacity: .6; }
.rd-ai-req-answer {
  margin-top: 7px; padding: 7px 9px;
  border: 1px solid var(--line-soft); border-radius: 7px;
  background: var(--bg-card); color: var(--ink-2);
  font-size: 12px; line-height: 1.6; white-space: pre-wrap; word-break: break-word;
}
.rd-ai-req-foot { display: flex; align-items: center; gap: 8px; margin-top: 7px; }
.rd-ai-req-tip { flex: 1; min-width: 0; font-size: 11px; color: var(--muted); line-height: 1.5; }
.rd-ai-req-err { flex: 1; min-width: 0; font-size: 11.5px; color: var(--danger); line-height: 1.5; word-break: break-word; }
.rd-ai-req-btn { flex: none; display: inline-flex; align-items: center; }

.rd-body { flex: 1; display: flex; min-height: 0; }

/* 拼接时右栏只有 556~730 宽，步骤列只留状态点 + 序号，把宽度让给代码。
   顶部的播放/单步/停止在 40px 里横排放不下，改成纵向一列；计数放按钮下面。 */
.rd-side {
  width: 40px;
  flex: none;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  border-right: 1px solid var(--line-soft);
  background: var(--bg-card);
  min-height: 0;
}

.rd-ctrl {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  flex: none;
  padding: 7px 0 6px;
  border-bottom: 1px solid var(--line-soft);
}

.rd-btn {
  width: 28px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--line-ctl);
  border-radius: 6px;
  background: var(--bg-card);
  cursor: pointer;
}
.rd-btn:hover:not(:disabled) { border-color: var(--line-ctl-hover); }
.rd-btn:disabled { opacity: .4; cursor: default; }

/* 展开/收起步骤名：收起时排在三键下面一列的最上面；展开后和按钮同一行。
   用 « / » 而不是纯图标，窄轨里一眼知道是横向撑开。 */
.rd-side-toggle {
  width: 28px;
  height: 20px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 1px solid var(--line-ctl);
  border-radius: 6px;
  background: var(--bg-card);
  color: var(--ink-2);
  font-family: var(--sans);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}
.rd-side-toggle:hover { border-color: var(--accent); color: var(--accent); }
.rd-side-caret {
  width: 6px; height: 6px; flex: none;
  border-top: 1.5px solid currentColor; border-right: 1.5px solid currentColor;
  transform: rotate(45deg); transition: transform .15s ease;
}
.rd-side-caret.is-open { transform: rotate(225deg); }

.rd-ico-play { width: 0; height: 0; border-left: 7px solid var(--ink-2); border-top: 4.5px solid transparent; border-bottom: 4.5px solid transparent; margin-left: 2px; }
.rd-ico-pause { display: flex; gap: 3px; }
.rd-ico-pause i { width: 2.5px; height: 9px; background: var(--accent); }
.rd-ico-step { display: flex; align-items: center; }
.rd-ico-step i { width: 0; height: 0; border-left: 5px solid var(--ink-2); border-top: 4.5px solid transparent; border-bottom: 4.5px solid transparent; }
.rd-ico-step b { width: 2px; height: 9px; background: var(--ink-2); margin-left: 1px; }
.rd-ico-stop { width: 7px; height: 7px; background: var(--ink-2); border-radius: 1.5px; }

.rd-count {
  font-size: 11px;
  line-height: 16px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.rd-list { flex: 1; margin: 0; padding: 4px 0 12px; list-style: none; overflow: auto; }

.rd-step {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0;
  width: 32px;
  height: 24px;
  margin: 0 auto 1px;
  padding: 0;
  font-size: 11.5px;
  color: var(--muted);
  border-left: 2px solid transparent;
  border-radius: 6px;
  cursor: pointer;
  transition: background .12s ease, color .12s ease;
}
.rd-step:hover { background: var(--bg-sunken); }
.rd-step.current { background: var(--accent-soft); border-left-color: var(--accent); color: var(--accent-ink); font-weight: 700; }
.rd-step.ok .rd-dot { color: var(--ok); }
.rd-step.failed { color: var(--danger); }
.rd-step.failed .rd-dot { color: var(--danger); }
.rd-step.is-empty { color: var(--muted); cursor: default; }
.rd-step.is-empty:hover { background: transparent; }
.rd-step.has-break::after {
  content: ""; position: absolute; top: 3px; right: 3px;
  width: 5px; height: 5px; border-radius: 50%;
  background: var(--danger); box-shadow: 0 0 0 1.5px var(--bg-card);
}
.rd-step:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

.rd-dot { width: 10px; flex: none; text-align: center; font-size: 10px; line-height: 1; }
.rd-no { flex: none; min-width: 8px; text-align: center; color: var(--muted); font-variant-numeric: tabular-nums; }
/* 收起态只留步骤数字：通过=绿数字，当前=浅蓝底，失败=浅红底，断点=右上角小红点。 */
.rd-side:not(.is-wide) .rd-no { color: inherit; }
.rd-side:not(.is-wide) .rd-step.ok { color: var(--ok); }
.rd-side:not(.is-wide) .rd-step.current {
  background: var(--accent-soft); border-left-color: var(--accent); color: var(--accent-ink);
}
.rd-side:not(.is-wide) .rd-step.failed {
  background: var(--danger-soft); border-left-color: var(--danger); color: var(--danger);
}

/* 关键字名与耗时只在展开态显示；收起态不占宽度（display:none 而不是视觉隐藏）。 */
.rd-name {
  display: none;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rd-ms {
  display: none;
  flex: none;
  font-size: 10.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

/* 展开态：把关键字名列撑开。224px 能放下常见长度（约 15 个汉字）的关键字名，
   优先保证名字看得全；耗时挪进 title，不占这一列。比老排版 300px 窄，也仍然
   明显小于「152px 名字列 + 95px 双槽」那套开销；代价是代码区让出 184px。 */
.rd-side.is-wide { width: 224px; }
.rd-side.is-wide .rd-ctrl {
  flex-direction: row;
  align-items: center;
  gap: 4px;
  padding: 7px 6px;
}
.rd-side.is-wide .rd-btn { width: 26px; height: 24px; }
.rd-side.is-wide .rd-side-toggle { width: 24px; height: 24px; font-size: 15px; }
.rd-side.is-wide .rd-count { margin-left: auto; }
.rd-side.is-wide .rd-step {
  width: auto;
  height: 22px;
  margin: 0 4px 1px;
  padding: 0 6px;
  justify-content: flex-start;
  gap: 5px;
  font-size: 12px;
}
.rd-side.is-wide .rd-dot { width: 12px; font-size: 11px; }
.rd-side.is-wide .rd-no { min-width: 16px; text-align: right; }
.rd-side.is-wide .rd-name { display: block; }
/* 耗时让位给名字：宽态下不显示，仍可通过 title 看到。 */
.rd-side.is-wide .rd-ms { display: none; }

.rd-code { flex: 1; display: flex; flex-direction: column; min-width: 0; }

.rd-code-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
  height: 32px;
  padding: 0 14px;
  border-bottom: 1px solid var(--rd-code-head-line);
  background: var(--rd-code-head-bg);
  font-size: 12px;
  color: var(--rd-code-head-fg);
}
.rd-code-file { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rd-code-meta { margin-left: auto; flex: none; display: flex; align-items: center; gap: 10px; }
.rd-code-pos { flex: none; font-variant-numeric: tabular-nums; }
.rd-code-dirty { flex: none; color: var(--warn, #b57d00); }

/* 头部的小按钮：这一行原本只有文字，加整块 el-button 会把 32px 撑高。
   做成矮一号的描边块，和左边的文件路径同一视觉重量。 */
.rd-code-acts { display: flex; align-items: center; gap: 6px; }
.rd-mini {
  height: 22px;
  padding: 0 9px;
  border: 1px solid var(--line-ctl);
  border-radius: 6px;
  background: var(--bg-card);
  color: var(--ink-2);
  font-size: 11.5px;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
}
.rd-mini:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); }
.rd-mini:disabled { opacity: .4; cursor: default; }
.rd-mini.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}
.rd-mini.primary:hover:not(:disabled) { background: var(--accent-hover, var(--accent)); color: #fff; }
.rd-btn-spin {
  display: inline-block; width: 10px; height: 10px; margin-right: 4px; vertical-align: -1px;
  border: 1.5px solid currentColor; border-right-color: transparent; border-radius: 50%;
  animation: rd-ai-spin .75s linear infinite;
}
.rd-btn .rd-btn-spin, .rd-rail-btn .rd-btn-spin { margin-right: 0; }
@keyframes rd-ai-spin { to { transform: rotate(360deg); } }

.rd-code-body { flex: 1; overflow: auto; padding: 6px 0 40px; background: var(--rd-code-bg); }

/* 编辑态：行号一列 + 文本域一列。字体和行高必须和只读态一致，
   否则「切到编辑」那一下整份代码会跳一格，看不出哪行是刚才失败的那行。 */
.rd-edit { display: flex; padding: 6px 0 0; overflow: hidden; }
/* 语法校验失败的常驻提示：顶替原来那条三秒消失的 toast。允许折行，
   robot 的原话（含「Did you mean: SeleniumLibrary.Press Key」）一个字都不裁。 */
.rd-save-fail {
  display: flex; align-items: flex-start; gap: 8px;
  margin: 8px 14px 0; padding: 6px 10px;
  border: 1px solid var(--danger); border-radius: 6px;
  background: var(--danger-soft); color: var(--danger);
  font-size: 11.5px; line-height: 1.7;
}
.rd-save-fail-txt { min-width: 0; word-break: break-word; }
.rd-save-fail-x {
  flex: none; padding: 0 2px; border: 0; background: transparent;
  color: inherit; font-size: 14px; line-height: 1; cursor: pointer;
}
.rd-edit-ln .rd-ln.done { color: var(--rd-code-done-ln); }
.rd-edit-ln .rd-ln.bad { background: var(--rd-code-bad-bg); color: var(--rd-code-bad-ln); font-weight: 700; opacity: 1; }
.rd-edit-ln .rd-ln.current { background: var(--rd-code-cur-bg); color: var(--rd-code-cur-ln); font-weight: 700; opacity: 1; }
.rd-edit-ln .rd-ln.has-break { background: var(--rd-code-break-bg); }
/* 语法校验没过的那一行优先级最高：写在 bad / current 后面。 */
.rd-edit-ln .rd-ln.is-bad {
  background: var(--danger-soft); color: var(--danger); font-weight: 700; opacity: 1;
}
/* 左边留 11px：只读态每行有 3px 左边框 + 8px 左内距，再往右就是 36px 行号列。
   不补上这 11px，切过去文字会横向挪一下。 */
.rd-edit-ln {
  flex: none;
  width: 36px;
  margin-left: 11px;
  padding-right: 7px;
  box-sizing: border-box;
  overflow: hidden;
  text-align: right;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 11.5px;
  line-height: 20px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  background: var(--bg-page);
  user-select: none;
}
.rd-edit-ln .rd-ln { display: block; width: auto; padding-right: 0; }
.rd-edit-ln-pad { display: block; height: 40px; }
.rd-edit-main { position: relative; flex: 1; min-width: 0; overflow: hidden; }
/* 语法高亮层：和 textarea 逐像素重叠（同字体 / 行高 / 内距）。文字在 textarea 里透明，
   这里的高亮才是看到的颜色；每行固定 20px 高，空行也占位，滚多少行都对得上。 */
.rd-edit-hl {
  position: absolute; inset: 0; margin: 0;
  box-sizing: border-box;
  padding: 0 14px 40px 0;
  overflow: hidden;
  pointer-events: none;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
  tab-size: 4;
  white-space: pre;
  color: var(--rd-code-fg);
  background: var(--bg-page);
}
.rd-edit-hl-line { height: 20px; white-space: pre; }
.rd-edit-hl-line.done { box-shadow: inset 3px 0 0 var(--rd-code-done-bar); }
.rd-edit-hl-line.bad { background: var(--rd-code-bad-bg); box-shadow: inset 3px 0 0 var(--rd-code-bad-bar); }
.rd-edit-hl-line.current { background: var(--rd-code-cur-bg); box-shadow: inset 3px 0 0 var(--rd-code-cur-bar); }
.rd-edit-hl-line.bad.current { box-shadow: inset 3px 0 0 var(--rd-code-bad-bar); }
.rd-edit-hl-line.has-break { background: var(--rd-code-break-bg); }
.rd-edit-box {
  position: absolute; inset: 0;
  width: 100%; height: 100%;
  box-sizing: border-box;
  /* 上内距必须是 0：只读态每行自己的 padding 已经去掉了，首行位置由容器那 6px 决定。
     左内距也去掉：行号列右边就是正文起点（只读态在 3+8+36=47px，行号列自己占了 11+36）。 */
  padding: 0 14px 40px 0;
  border: 0;
  outline: none;
  resize: none;
  background: transparent;
  /* 文字透明、光标可见：颜色由下面那层 .rd-edit-hl 出，输入/选区都还在 textarea 上。 */
  color: transparent;
  caret-color: var(--rd-code-fg);
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
  tab-size: 4;
  white-space: pre;
  overflow: auto;
}
.rd-edit-box::selection { background: rgba(88, 166, 255, .30); }

/* 下半栏：当前关键字的正文。和上面共用同一套 .rd-line 样式，
   只是因为换了容器，行号、缩进、高亮色都能直接对齐。 */
.rd-kw {
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 96px;
  height: 50%;
  border-top: 1px solid var(--line-soft);
  background: var(--bg-card);
}
.rd-kw-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
  height: 30px;
  padding: 0 14px;
  border-bottom: 1px solid var(--rd-code-head-line);
  background: var(--rd-code-head-bg);
  font-size: 12px;
  color: var(--rd-code-head-fg);
}
.rd-kw-badge {
  flex: none;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--accent);
  background: var(--accent-soft);
}
html[data-theme="dark"] .rd-kw-badge {
  background: rgba(88, 166, 255, .16);
  color: #79c0ff;
}
/* 下半栏页签：关键字内 / 拾取定位。沿用徽标的块状视觉，未选中的退成描边灰。 */
.rd-kw-tabs { flex: none; display: flex; align-items: center; gap: 4px; }
.rd-kw-tab {
  border: 1px solid transparent;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  font-family: inherit;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.rd-kw-tab:hover { color: var(--ink-2); }
.rd-kw-tab.is-on { color: var(--accent); background: var(--accent-soft); }
.rd-pick-dot {
  width: 6px; height: 6px; flex: none; border-radius: 50%;
  background: #ff9f0a; box-shadow: 0 0 0 2px rgba(255, 159, 10, .22);
}
.rd-pick { padding: 8px 12px 12px; }
.rd-pick-wait {
  padding: 12px 14px;
  border: 1px dashed var(--line-ctl);
  border-radius: 8px;
  background: var(--bg-card);
}
.rd-pick-wait-title {
  display: flex; align-items: center; gap: 6px;
  font-size: 12.5px; font-weight: 600; color: var(--ink);
}
.rd-pick-wait-text { margin-top: 4px; font-size: 12px; color: var(--muted); line-height: 1.6; }
.rd-pick-head {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  margin-bottom: 8px; font-size: 12px; color: var(--ink-2);
}
.rd-pick-el { min-width: 0; display: inline-flex; align-items: baseline; gap: 4px; }
.rd-pick-el b { font-family: var(--mono, ui-monospace, Consolas, monospace); font-weight: 600; color: var(--ink); }
.rd-pick-txt { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 240px; }
.rd-pick-tag {
  flex: none; padding: 0 5px; border-radius: 4px; font-size: 10.5px; line-height: 1.6;
}
.rd-pick-tag.ok { color: #1d9e75; background: rgba(29, 158, 117, .12); }
.rd-pick-tag.warn { color: var(--warn, #b57d00); background: rgba(181, 125, 0, .12); }
.rd-pick-state { flex: none; color: var(--muted); font-size: 11.5px; }
.rd-pick-toolbar {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  margin: 0 0 6px; padding: 5px 8px;
  border: 1px solid var(--line-soft); border-radius: 6px;
  background: var(--bg-sunken);
  font-size: 11px; color: var(--muted);
}
.rd-pick-tpl { display: inline-flex; align-items: center; gap: 5px; min-width: 0; }
.rd-pick-tpl-label { flex: none; color: var(--muted); }
.rd-pick-tpl-select {
  height: 22px; max-width: 230px; padding: 0 20px 0 6px;
  border: 1px solid var(--line-ctl); border-radius: 5px;
  background: var(--bg-card); color: var(--ink-2);
  font-family: inherit; font-size: 11px; line-height: 1;
  outline: none; cursor: pointer;
}
.rd-pick-tpl-select:focus {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
}
.rd-pick-toolbar-tip { flex: 1 1 auto; min-width: 120px; text-align: right; white-space: nowrap; }
.rd-pick-insert {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-ink, var(--accent));
  font-weight: 600;
}
.rd-pick-insert:hover:not(:disabled) {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}
.rd-pick-list { display: flex; flex-direction: column; gap: 4px; }
.rd-pick-row {
  position: relative;
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  padding: 4px 6px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: var(--bg-card);
}
.rd-pick-row.is-best { border-color: var(--accent); background: var(--accent-soft); }
.rd-pick-badge {
  flex: none; min-width: 42px; text-align: center;
  padding: 1px 5px; border-radius: 4px;
  font-size: 10.5px; line-height: 1.6;
  color: var(--muted); background: var(--bg-sunken);
}
.rd-pick-badge.best { color: var(--accent-ink); background: rgba(10, 132, 255, .18); font-weight: 600; }
.rd-pick-badge.ok { color: #1d9e75; background: rgba(29, 158, 117, .12); }
.rd-pick-badge.warn { color: var(--warn, #b57d00); background: rgba(181, 125, 0, .12); }
.rd-pick-badge.bad { color: var(--danger); background: var(--danger-soft); }
.rd-pick-badge.none { color: var(--faint); }
/* 多命中的徽标兼作下拉开关：带「第 N 个 ▾」，点开在行下面展开序号列表。 */
.rd-pick-seq-btn {
  display: inline-flex; align-items: center; gap: 3px;
  border: 1px solid transparent; cursor: pointer; font-family: inherit;
}
.rd-pick-seq-btn:hover, .rd-pick-seq-btn.is-open { border-color: currentColor; }
.rd-pick-seq-cur { font-weight: 600; }
.rd-pick-caret { font-size: 9px; line-height: 1; opacity: .75; }
.rd-pick-loc {
  flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; color: var(--ink);
}
.rd-pick-loc.is-off { color: var(--faint); }
.rd-pick-hint {
  flex-basis: 100%; margin: 1px 0 0 48px;
  font-size: 11px; color: var(--warn, #b57d00); line-height: 1.5;
}
.rd-pick-menu {
  flex-basis: 100%; margin: 2px 0 2px 48px;
  max-height: 168px; overflow: auto;
  border: 1px solid var(--line-ctl); border-radius: 6px;
  background: var(--bg-page);
  box-shadow: var(--shadow-pop, 0 4px 12px rgba(0, 0, 0, .08));
}
.rd-pick-opt { display: flex; align-items: center; gap: 4px; padding: 0 6px 0 0; }
.rd-pick-opt:hover { background: var(--bg-sunken); }
.rd-pick-opt.is-on { background: var(--accent-soft); color: var(--ink); }
.rd-pick-opt-main {
  flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px;
  padding: 4px 4px 4px 8px; border: 0; background: transparent;
  color: inherit; font-family: inherit; font-size: 11.5px;
  text-align: left; cursor: pointer;
}
.rd-pick-opt-cp { flex: none; height: 20px; padding: 0 6px; font-size: 10.5px; }
.rd-pick-opt-no {
  flex: none; min-width: 16px; text-align: center;
  padding: 0 3px; border-radius: 3px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 10.5px; color: var(--accent-ink); background: var(--accent-soft);
}
.rd-pick-opt.is-on .rd-pick-opt-no { background: var(--accent); color: #fff; }
.rd-pick-opt-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rd-pick-opt-tag { flex: none; font-size: 10px; color: var(--faint); }
.rd-pick-opt-more { padding: 4px 8px; font-size: 10.5px; color: var(--muted); border-top: 1px solid var(--line-soft); }
.rd-kw-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink-2);
}
/* 正文来自哪个文件。人工写的用例正文常年在页面对象层，不标出来会以为看的是
   当前用例——两个文件的缩进结构完全不同，认错了行号也会跟着对错。 */
.rd-kw-file {
  flex: none;
  max-width: 38%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border: 1px solid var(--line-soft);
  border-radius: 4px;
  font-size: 10.5px;
  font-family: ui-monospace, Consolas, monospace;
  color: var(--muted);
  background: var(--bg-sunken);
}
.rd-kw-tip { padding: 10px 14px; font-size: 11.5px; color: var(--faint); }
.rd-kw-tip.is-err { color: var(--warn); }
.rd-kw-pos { flex: none; font-variant-numeric: tabular-nums; }
.rd-kw-acts { margin-left: auto; flex: none; display: flex; align-items: center; gap: 6px; }
.rd-edit-target {
  max-width: 46%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border: 1px solid var(--accent);
  border-radius: 4px;
  font-size: 10.5px;
  color: var(--accent);
  background: var(--accent-soft);
}
html[data-theme="dark"] .rd-kw-badge {
  background: rgba(88, 166, 255, .16);
  color: #79c0ff;
}
.rd-kw-body { flex: 1; overflow: auto; padding: 4px 0 8px; background: var(--rd-code-bg); }
/* 关键字里的「当前行」和上面共用同一套高亮底色；左边多一条 2px 内阴影，
   和上面那行「调用了这个关键字」区分开。 */
.rd-kw-body .rd-line.current { box-shadow: inset 2px 0 0 var(--rd-code-cur-bar); }

.rd-line {
  display: flex;
  gap: 0;
  /* 行高固定成 20px、去掉上下 1px 内距：编辑态是 textarea，它只能是 line-height
     的整数倍。以前是 1.55（19.4px）+ 上下各 1px = 21.4px/行，两个状态每行差
     1.4px，滚到 200 行就错位十几行——「一进编辑就跳一下」就是这么来的。
     左内距 8px + 行号列 36px：正文从 47px 开始（原先后端在 95px，省 48px 给正文）。 */
  padding: 0 14px 0 8px;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
  border-left: 3px solid transparent;
  /* 拼接窗口下长行被右缘截断、还要横向滚；改成软换行，续行自动对齐正文起点。 */
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.rd-line.done { border-left-color: var(--rd-code-done-bar); }
.rd-line.done .rd-ln { color: var(--rd-code-done-ln); }
.rd-line.bad { border-left-color: var(--rd-code-bad-bar); background: var(--rd-code-bad-bg); }
.rd-line.bad .rd-ln { color: var(--rd-code-bad-ln); }
.rd-line.has-break { background: var(--rd-code-break-bg); }
.rd-line.current { background: var(--rd-code-cur-bg); border-left-color: var(--rd-code-cur-bar); }
.rd-line.current .rd-ln { color: var(--rd-code-cur-ln); font-weight: 700; }
/* 失败的那一步同时是当前步时，左边必须是红色：蓝色会让人以为「还没跑完」，
   而这正是唯一需要盯住的一行。 */
.rd-line.bad.current { border-left-color: var(--rd-code-bad-bar); }
.rd-line.bad.current .rd-ln { color: var(--rd-code-bad-ln); }
.rd-line.current .rd-src { color: var(--rd-code-fg); }
/* 用例名行：Robot 的用例标题不是关键字调用，单独用标题色，别和步骤混在一起。 */
.rd-line.is-title .rd-src,
.rd-line.is-title .rd-src :deep(.hljs-keyword) { color: var(--rd-tok-title); font-weight: 600; }

/* 行号列兼作断点槽：只对能执行的行可点（Settings、注释、空行不可点）。
   悬停/已断点在行号左侧显红点，不再单独占 14px 一列。 */
.rd-ln {
  width: 36px;
  flex: none;
  box-sizing: border-box;
  padding-right: 7px;
  position: relative;
  text-align: right;
  font-size: 11.5px;
  color: var(--muted);
  opacity: .65;
  font-variant-numeric: tabular-nums;
  user-select: none;
}
.rd-ln.is-bp { cursor: pointer; }
.rd-ln.is-bp::before {
  content: '';
  position: absolute;
  left: 3px;
  top: 50%;
  width: 6px;
  height: 6px;
  margin-top: -3px;
  border-radius: 50%;
  background: transparent;
}
.rd-ln.is-bp:hover::before { background: rgba(248, 81, 73, .45); }
.rd-ln.is-bp:hover { color: var(--rd-code-bp); opacity: 1; }
.rd-ln.is-bp.on::before { background: var(--rd-code-bp); }
.rd-ln.is-bp.on { color: var(--rd-code-bp); opacity: 1; }
/* 只读代码区的行号列：单独底色 + 一条极淡的分隔，和代码正文分开。
   编辑态的行号在 .rd-edit-ln 里，不吃这套配色。 */
.rd-line .rd-ln {
  color: var(--rd-code-ln-fg);
  opacity: 1;
  background: var(--rd-code-ln-bg);
  border-right: 1px solid var(--rd-code-ln-line);
}
.rd-line.current .rd-ln { background: var(--rd-code-cur-bg); }
.rd-line.bad .rd-ln { background: var(--rd-code-bad-bg); }
.rd-src {
  flex: 1;
  min-width: 0;
  color: var(--rd-code-fg);
}

/* ---------- 语法配色（接 highlight.js 的 token 类，随浅色 A / 深色 B 切换） ---------- */
.rd-syntax :deep(.hljs-comment),
.rd-syntax :deep(.hljs-quote) { color: var(--rd-tok-comment); font-style: italic; }
.rd-syntax :deep(.hljs-robot-step) { color: var(--rd-tok-step); }
.rd-syntax :deep(.hljs-keyword),
.rd-syntax :deep(.hljs-selector-tag),
.rd-syntax :deep(.hljs-literal) { color: var(--rd-tok-keyword); }
.rd-syntax :deep(.hljs-string),
.rd-syntax :deep(.hljs-regexp),
.rd-syntax :deep(.hljs-symbol) { color: var(--rd-tok-string); }
.rd-syntax :deep(.hljs-number) { color: var(--rd-tok-number); }
.rd-syntax :deep(.hljs-variable),
.rd-syntax :deep(.hljs-template-variable),
.rd-syntax :deep(.hljs-attr) { color: var(--rd-tok-variable); }
.rd-syntax :deep(.hljs-section),
.rd-syntax :deep(.hljs-title) { color: var(--rd-tok-title); font-weight: 600; }
.rd-syntax :deep(.hljs-meta) { color: var(--rd-tok-meta); }
.rd-syntax :deep(.hljs-built_in),
.rd-syntax :deep(.hljs-type) { color: var(--rd-tok-number); }

.rd-code-error { padding: 16px; font-size: 12.5px; color: var(--muted); }

/* 不生成盒子：路由进场动画作用在这个外壳上，有了盒子就会把 opacity:0 连带压给
   两个 fixed 子元素；display:contents 让动画落空，页面直接可见。 */
.rd-shell { display: contents; }

.rd-page.is-tool { top: 0; }
.rd-page.is-resizing-dock { user-select: none; }

/* 拼接缝拖动热区：两个窗口之间没有原生分割条，把右栏最左侧 9px 做成可拖区域。
   平时只画一条细线，悬停 / 拖动时亮成主题色；百分比气泡只在拖动时出现。 */
.rd-dock-resize {
  position: fixed;
  z-index: 80;
  top: 0;
  bottom: 0;
  left: 0;
  width: 9px;
  cursor: col-resize;
  touch-action: none;
  outline: none;
}
.rd-dock-resize::before {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 1px;
  background: var(--line-soft);
  transition: width .12s ease, background .12s ease, box-shadow .12s ease;
}
.rd-dock-resize-grip {
  position: absolute;
  top: 50%;
  left: 2px;
  width: 4px;
  height: 36px;
  border-radius: 999px;
  background: var(--line-ctl);
  opacity: .78;
  transform: translateY(-50%);
  transition: background .12s ease, opacity .12s ease, transform .12s ease;
}
.rd-dock-resize:hover::before,
.rd-dock-resize:focus-visible::before,
.rd-dock-resize.is-dragging::before {
  width: 2px;
  background: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.rd-dock-resize:hover .rd-dock-resize-grip,
.rd-dock-resize:focus-visible .rd-dock-resize-grip,
.rd-dock-resize.is-dragging .rd-dock-resize-grip {
  background: var(--accent);
  opacity: 1;
  transform: translateY(-50%) scaleY(1.12);
}
.rd-dock-resize-tip {
  position: absolute;
  top: 52px;
  left: 12px;
  padding: 2px 6px;
  border-radius: 5px;
  background: var(--accent);
  color: #fff;
  box-shadow: 0 4px 12px rgba(16, 24, 40, .18);
  font-family: var(--mono);
  font-size: 10.5px;
  line-height: 1.4;
  white-space: nowrap;
  pointer-events: none;
}

/* 拼接时右栏只有 556~730 宽（屏宽的 38%）。左侧步骤列固定 40px 序号轨（见上），
   这里只收顶部标题栏；步骤列/行号槽不再随断点变宽，避免媒体查询把窄轨又撑开。 */
@media (max-width: 980px) {
  .rd-head { gap: 8px; padding: 0 10px; }
  .rd-sub { display: none; }
}

@media (max-width: 760px) {
  .rd-side.is-wide { width: 152px; }
  .rd-head { height: 44px; gap: 6px; padding: 0 8px; }
  .rd-title h1 { font-size: 13.5px; }
  .rd-actions { gap: 4px; }
}

@media (max-width: 420px) {
  .rd-code-body { padding-bottom: 24px; }
}

/* ---------- 收起态：右缘一条 44px 竖轨 ----------
   窗口本身仍是完整宽度，只是左边界被推到屏幕外，屏上留下的是窗口最左边这一条。
   所以这里 width 必须和 debug_dock.HANDLE 一致，否则会露出半个按钮或者一条空白。 */
.rd-rail {
  position: fixed;
  top: 0; left: 0; bottom: 0;
  width: 44px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  padding: 8px 0;
  background: var(--bg-card);
  border-right: 1px solid var(--line-soft);
  color: var(--ink);
  font-family: var(--sans);
}

.rd-rail-dot {
  width: 6px; height: 6px; flex: none;
  border-radius: 50%;
  background: var(--faint);
}
.rd-rail-dot.running { background: var(--accent); }
.rd-rail-dot.paused,
.rd-rail-dot.breakpoint { background: var(--warn); }
.rd-rail-dot.failed { background: var(--danger); }
.rd-rail-dot.timeout,
.rd-rail-dot.error { background: var(--danger); }
.rd-rail-dot.done { background: var(--ok); }
.rd-rail-dot.stopped { background: var(--muted); }

.rd-rail-count {
  flex: none;
  display: flex; align-items: baseline; gap: 1px;
  font-family: var(--mono); font-size: 10.5px; line-height: 1;
  font-variant-numeric: tabular-nums; color: var(--ink-2);
}
.rd-rail-count b { font-weight: 600; }
.rd-rail-count i { font-style: normal; font-size: 9px; color: var(--faint); }

.rd-rail-btn {
  width: 30px; height: 28px; flex: none;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid var(--line-ctl);
  border-radius: 8px;
  background: var(--bg-card);
  cursor: pointer;
}
.rd-rail-btn:hover:not(:disabled) { border-color: var(--accent); }
.rd-rail-btn:disabled { opacity: .38; cursor: default; }

.rd-rail-flag {
  width: 15px; height: 15px; flex: none;
  border-radius: 50%;
  background: var(--danger); color: #fff;
  font-size: 10.5px; font-weight: 700; line-height: 15px; text-align: center;
}

/* 展开把手钉在底部：竖轨很窄，它得是「往上翻回一整页」的意思，不能和上面三个按钮抢眼。 */
.rd-rail-open {
  margin-top: auto;
  width: 30px; height: 24px;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid var(--line-soft);
  border-radius: 7px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 14px; line-height: 1;
  cursor: pointer;
}
.rd-rail-open:hover { border-color: var(--accent); color: var(--accent); }
/* ---------- 自愈 Agent：任务书 / 进度 / 结果弹窗 ---------- */
/* 居中弹窗，不再挤在纵向页面底部：正文独立滚动，底部操作固定可见。
   不依赖 state.status === 'failed'：验证重跑会把旧调试现场收掉，任务书要一直在。 */
.rd-sh-mask {
  position: fixed; inset: 0; z-index: 1900;
  display: flex; align-items: center; justify-content: center;
  padding: 12px; background: rgba(16, 24, 40, .46);
}
.rd-sh-dialog {
  display: flex; flex-direction: column;
  width: min(880px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow: hidden;
  border: 1px solid var(--line-soft);
  border-top: 3px solid var(--accent);
  border-radius: 14px;
  background: var(--bg-card);
  box-shadow: 0 24px 64px rgba(16, 24, 40, .28);
}
.rd-sh-dialog.is-passed, .rd-sh-dialog.is-fixed_with_followup { border-top-color: var(--ok); }
.rd-sh-dialog.is-rolled_back, .rd-sh-dialog.is-cancelled { border-top-color: var(--muted); }
.rd-sh-dialog.is-applied_unverified { border-top-color: var(--warn); }
.rd-sh-dialog.is-failed { border-top-color: var(--danger); }
.rd-sh-modal-enter-active, .rd-sh-modal-leave-active { transition: background-color .18s ease; }
.rd-sh-modal-leave-active { transition-duration: .14s; }
.rd-sh-modal-enter-from, .rd-sh-modal-leave-to { background-color: rgba(16, 24, 40, 0); }
.rd-sh-modal-enter-active .rd-sh-dialog {
  transition: transform .24s cubic-bezier(.2, .8, .2, 1), opacity .2s ease;
  transform-origin: 50% 68%;
}
.rd-sh-modal-leave-active .rd-sh-dialog {
  transition: transform .14s ease, opacity .12s ease;
  transform-origin: 50% 68%;
}
.rd-sh-modal-enter-from .rd-sh-dialog { opacity: 0; transform: translateY(18px) scale(.97); }
.rd-sh-modal-leave-to .rd-sh-dialog { opacity: 0; transform: translateY(8px) scale(.985); }
.rd-sh-modal-enter-active .rd-sh-body { animation: rd-sh-content-in .2s .05s ease both; }
@keyframes rd-sh-content-in {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: none; }
}

.rd-sh-head {
  flex: none; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 11px 16px; border-bottom: 1px solid var(--line-soft);
  background: var(--bg-card);
}
.rd-sh-title { font-size: 14px; font-weight: 600; color: var(--ink); }
.rd-sh-scroll {
  flex: 1; min-height: 0; overflow-y: auto;
  padding: 12px 16px 14px;
  display: flex; flex-direction: column; gap: 8px;
}
.rd-sh-scroll > .rd-sh-body { margin-top: 0; }
.rd-sh-foot {
  flex: none; display: flex; flex-direction: column; gap: 8px;
  padding: 10px 16px 12px; border-top: 1px solid var(--line-soft);
  background: var(--bg-card);
}
.rd-sh-name {
  min-width: 0; max-width: 46%;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: 12.5px; color: var(--ink-2);
}
.rd-sh-meta {
  margin-left: auto; font-size: 11.5px; color: var(--muted);
  font-family: var(--mono, ui-monospace, monospace); white-space: nowrap;
}
.rd-sh-x {
  flex: none; width: 22px; height: 22px; line-height: 1;
  border: 0; border-radius: 6px; background: transparent;
  color: var(--muted); font-size: 15px; cursor: pointer;
}
.rd-sh-x:hover { background: var(--bg-sunken); color: var(--ink); }

/* 状态徽标：任务书头部与 AI 改法行里共用（后者可点，重新打开任务卡片）。 */
.rd-sh-chip {
  flex: none;
  display: inline-block;
  padding: 0 6px; border: 0; border-radius: 4px;
  font-family: inherit; font-size: 10.5px; line-height: 1.7;
  background: var(--bg-sunken); color: var(--muted);
  white-space: nowrap;
}
button.rd-sh-chip { cursor: pointer; }
button.rd-sh-chip:hover { filter: brightness(.96); text-decoration: underline; }
.rd-sh-chip.is-draft, .rd-sh-chip.is-running { background: var(--accent-soft); color: var(--accent-ink); }
.rd-sh-chip.is-passed, .rd-sh-chip.is-fixed_with_followup { background: var(--ok-soft); color: var(--ok); }
.rd-sh-chip.is-rolled_back, .rd-sh-chip.is-cancelled { background: var(--bg-sunken); color: var(--muted); }
.rd-sh-chip.is-applied_unverified { background: var(--warn-soft); color: var(--warn); }
.rd-sh-chip.is-failed { background: var(--danger-soft); color: var(--danger); }

.rd-sh-body { margin-top: 8px; display: flex; flex-direction: column; gap: 8px; }
.rd-sh-block { min-width: 0; }
.rd-sh-label { font-size: 11.5px; font-weight: 600; color: var(--muted); margin-bottom: 3px; }
.rd-sh-text { margin: 0; font-size: 12.5px; line-height: 1.7; color: var(--ink); white-space: pre-wrap; word-break: break-word; }
.rd-sh-req {
  margin: 0; padding: 6px 10px; border-left: 3px solid var(--accent); border-radius: 0 6px 6px 0;
  background: var(--accent-soft); color: var(--ink);
  font-size: 12.5px; line-height: 1.7; white-space: pre-wrap; word-break: break-word;
}
.rd-sh-list { margin: 0; padding-left: 16px; }
.rd-sh-list li { font-size: 12px; line-height: 1.7; color: var(--ink-2); word-break: break-word; }

.rd-sh-change { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; font-size: 12px; line-height: 1.8; }
.rd-sh-kind {
  flex: none; padding: 0 5px; border-radius: 4px;
  font-size: 10.5px; background: var(--accent-soft); color: var(--accent-ink);
}
.rd-sh-file { font-family: var(--mono, ui-monospace, Consolas, monospace); font-size: 11.5px; color: var(--ink); word-break: break-all; }
.rd-sh-change-sum { color: var(--muted); }

.rd-sh-diffbox {
  margin-top: 6px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  overflow: hidden;
  background: var(--bg-sunken);
}
.rd-sh-diff-head {
  display: flex; align-items: center; gap: 6px;
  padding: 3px 8px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 11px; color: var(--muted);
}
.rd-sh-diff-head code {
  min-width: 0; flex: 1;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11px; color: var(--ink-2);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.rd-sh-plus { flex: none; color: var(--ok); font-family: var(--mono, ui-monospace, monospace); }
.rd-sh-minus { flex: none; color: var(--danger); font-family: var(--mono, ui-monospace, monospace); }
.rd-sh-diff { padding: 4px 0; overflow-x: auto; background: var(--bg-card); }
.rd-sh-diff-line {
  padding: 0 8px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; line-height: 1.65;
  white-space: pre;
  color: var(--ink-2);
}
.rd-sh-diff-line.is-file { color: var(--muted); }
.rd-sh-diff-line.is-hunk { color: var(--accent-ink); background: var(--accent-soft); }
.rd-sh-diff-line.is-add { background: rgba(52, 199, 89, .10); color: var(--ok); }
.rd-sh-diff-line.is-del { background: rgba(255, 69, 58, .08); color: var(--danger); }

.rd-sh-risks { display: flex; flex-direction: column; gap: 4px; }
.rd-sh-risk {
  font-size: 11.5px; line-height: 1.6;
  padding: 4px 8px; border-radius: 6px;
  border: 1px solid transparent;
  word-break: break-word;
}
.rd-sh-risk b { margin-right: 6px; font-weight: 600; }
.rd-sh-risk.is-warn { background: var(--warn-soft); color: var(--warn); border-color: var(--warn-line); }
.rd-sh-risk.is-danger { background: var(--danger-soft); color: var(--danger); border-color: var(--danger-line); }

.rd-sh-verify { display: flex; flex-direction: column; gap: 2px; }
.rd-sh-vrow { display: flex; gap: 8px; font-size: 12px; line-height: 1.7; color: var(--ink-2); }
.rd-sh-vk { flex: none; width: 52px; color: var(--muted); }
.rd-sh-vrow code { font-family: var(--mono, ui-monospace, Consolas, monospace); font-size: 11.5px; color: var(--ink); word-break: break-all; }

.rd-sh-rollback-note { margin: 0; font-size: 11.5px; color: var(--muted); line-height: 1.6; }
.rd-sh-note { display: flex; }
.rd-sh-note-input {
  flex: 1; min-width: 0;
  height: 30px; padding: 0 9px;
  border: 1px solid var(--line-ctl); border-radius: 7px;
  background: var(--bg-card); color: var(--ink);
  font-size: 12px; outline: none;
}
.rd-sh-note-input::placeholder { color: var(--faint); }
.rd-sh-note-input:focus { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }

.rd-sh-acts { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.rd-sh-acts .rd-mini.is-primary { border-color: var(--accent); background: var(--accent); color: #fff; }
.rd-sh-acts .rd-mini.is-primary:hover:not(:disabled) { background: var(--accent-hover, var(--accent)); color: #fff; }
.rd-sh-acts .rd-mini.is-danger { border-color: var(--danger-line); color: var(--danger); }
.rd-sh-acts .rd-mini.is-danger:hover:not(:disabled) { border-color: var(--danger); background: var(--danger-soft); color: var(--danger); }
.rd-sh-hint { font-size: 11.5px; color: var(--muted); line-height: 1.5; }

/* 收起后的右下角任务入口。 */
.rd-sh-dock {
  position: fixed; right: 16px; bottom: 16px; z-index: 1800;
  display: flex; align-items: center; gap: 8px;
  max-width: min(460px, calc(100vw - 32px));
  padding: 8px 12px; border: 1px solid var(--line-ctl); border-radius: 10px;
  background: var(--bg-card); color: var(--ink);
  box-shadow: 0 10px 30px rgba(16, 24, 40, .18);
  font-family: inherit; font-size: 12px; text-align: left; cursor: pointer;
}
.rd-sh-dock:hover { border-color: var(--accent); box-shadow: 0 12px 34px rgba(16, 24, 40, .22); }
.rd-sh-dock.is-running, .rd-sh-dock.is-draft { border-color: var(--accent); }
.rd-sh-dock.is-passed, .rd-sh-dock.is-fixed_with_followup { border-color: var(--ok); }
.rd-sh-dock.is-applied_unverified { border-color: var(--warn); }
.rd-sh-dock.is-failed { border-color: var(--danger); }
.rd-sh-dock-dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
.rd-sh-dock.is-running .rd-sh-dock-dot { background: var(--accent); animation: rd-sh-pulse 1.2s ease-in-out infinite; }
.rd-sh-dock.is-draft .rd-sh-dock-dot { background: var(--accent); }
.rd-sh-dock.is-passed .rd-sh-dock-dot, .rd-sh-dock.is-fixed_with_followup .rd-sh-dock-dot { background: var(--ok); }
.rd-sh-dock.is-applied_unverified .rd-sh-dock-dot { background: var(--warn); }
.rd-sh-dock.is-failed .rd-sh-dock-dot { background: var(--danger); }
.rd-sh-dock-title { flex: none; font-weight: 600; color: var(--ink); white-space: nowrap; }
.rd-sh-dock-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); }
@keyframes rd-sh-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: .45; transform: scale(.8); } }
@media (max-width: 720px) {
  .rd-sh-conclusion { grid-template-columns: 1fr; }
  .rd-sh-followup { margin-left: 0; }
}
@media (max-width: 560px) {
  .rd-sh-mask { padding: 8px; }
  .rd-sh-dialog { width: calc(100vw - 16px); max-height: calc(100vh - 16px); }
  .rd-sh-head { padding: 10px 12px; }
  .rd-sh-scroll { padding: 10px 12px 12px; }
  .rd-sh-foot { padding: 9px 12px 11px; }
}

.rd-sh-steps { display: flex; align-items: center; margin: 0; padding: 0; list-style: none; flex-wrap: wrap; row-gap: 4px; }
.rd-sh-step { display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--faint); }
.rd-sh-step + .rd-sh-step::before {
  content: ''; width: 14px; height: 1px; margin: 0 5px; background: var(--line-ctl);
}
.rd-sh-step-dot { width: 8px; height: 8px; border-radius: 50%; border: 1.5px solid var(--faint); background: transparent; flex: none; }
.rd-sh-step.is-done { color: var(--ink-2); }
.rd-sh-step.is-done .rd-sh-step-dot { border-color: var(--ok); background: var(--ok); }
.rd-sh-step.is-done + .rd-sh-step::before { background: var(--ok); }
.rd-sh-step.is-active { color: var(--accent-ink); font-weight: 600; }
.rd-sh-step.is-active .rd-sh-step-dot { border-color: var(--accent); background: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }

.rd-sh-progress {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 7px 10px; border-radius: 7px;
  background: var(--accent-soft);
  font-size: 12px; color: var(--accent-ink);
}
.rd-sh-progress.is-rollback { background: var(--warn-soft); color: var(--warn); }
.rd-sh-spin {
  flex: none; width: 12px; height: 12px; border-radius: 50%;
  border: 2px solid currentColor; border-right-color: transparent;
  animation: rd-sh-rot .8s linear infinite;
}
@keyframes rd-sh-rot { to { transform: rotate(360deg); } }
.rd-sh-progress-text { flex: 1; min-width: 0; line-height: 1.55; word-break: break-word; }
.rd-sh-attempt-no { flex: none; font-size: 11px; padding: 0 6px; border-radius: 4px; background: var(--bg-card); color: var(--accent-ink); }
.rd-sh-progress.is-rollback .rd-sh-attempt-no { color: var(--warn); }
.rd-sh-elapsed { flex: none; font-family: var(--mono, ui-monospace, monospace); font-size: 11.5px; opacity: .85; }

.rd-sh-result {
  display: flex; flex-direction: column; gap: 10px;
  padding: 12px 14px; border-radius: 10px;
  border: 1px solid var(--line-soft); border-left: 3px solid var(--muted);
  background: var(--bg-sunken);
}
.rd-sh-result-main { display: flex; align-items: flex-start; gap: 10px; }
.rd-sh-result-ico {
  flex: none; width: 22px; height: 22px; margin-top: 1px; border-radius: 50%;
  font-size: 12px; font-weight: 700; line-height: 22px; text-align: center;
  background: var(--muted); color: var(--bg-card);
}
.rd-sh-result-body { flex: 1; min-width: 0; }
.rd-sh-result.is-passed, .rd-sh-result.is-fixed_with_followup {
  background: var(--ok-soft); border-color: var(--ok-line); border-left-color: var(--ok);
}
.rd-sh-result.is-passed .rd-sh-result-ico, .rd-sh-result.is-fixed_with_followup .rd-sh-result-ico { background: var(--ok); }
.rd-sh-result.is-applied_unverified { background: var(--warn-soft); border-color: var(--warn-line); border-left-color: var(--warn); }
.rd-sh-result.is-applied_unverified .rd-sh-result-ico { background: var(--warn); }
.rd-sh-result.is-failed { background: var(--danger-soft); border-color: var(--danger-line); border-left-color: var(--danger); }
.rd-sh-result.is-failed .rd-sh-result-ico { background: var(--danger); }
.rd-sh-result.is-rolled_back, .rd-sh-result.is-cancelled {
  background: var(--bg-sunken); border-color: var(--line-soft); border-left-color: var(--muted);
}
.rd-sh-result-title { font-size: 14px; line-height: 1.5; font-weight: 700; color: var(--ink); }
.rd-sh-result.is-passed .rd-sh-result-title, .rd-sh-result.is-fixed_with_followup .rd-sh-result-title { color: var(--ok); }
.rd-sh-result.is-applied_unverified .rd-sh-result-title { color: var(--warn); }
.rd-sh-result.is-failed .rd-sh-result-title { color: var(--danger); }
.rd-sh-result-text { margin-top: 4px; font-size: 12.5px; line-height: 1.7; color: var(--ink-2); word-break: break-word; }

.rd-sh-followup {
  display: flex; align-items: flex-start; gap: 8px;
  margin-left: 32px; padding: 8px 10px; border-radius: 7px;
  border: 1px solid var(--warn-line); background: var(--warn-soft);
}
.rd-sh-followup-tag {
  flex: none; padding: 0 6px; border-radius: 4px;
  background: var(--warn); color: var(--bg-card);
  font-size: 10.5px; font-weight: 700; line-height: 1.7;
}
.rd-sh-followup-text { flex: 1; min-width: 0; font-size: 12px; line-height: 1.65; color: var(--ink-2); word-break: break-word; }
.rd-sh-followup-text b { color: var(--ink); font-weight: 600; }
.rd-sh-followup-note { display: block; margin-top: 2px; font-size: 11.5px; color: var(--warn); }

.rd-sh-conclusion { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; }
.rd-sh-col { min-width: 0; padding: 9px 11px; border: 1px solid var(--line-soft); border-radius: 8px; background: var(--bg-sunken); }
.rd-sh-col-label { margin-bottom: 4px; font-size: 11px; font-weight: 600; color: var(--muted); }
.rd-sh-col-row { display: flex; align-items: baseline; gap: 6px; font-size: 12px; line-height: 1.75; color: var(--ink-2); word-break: break-word; }
.rd-sh-col-tag { flex: none; font-size: 11px; font-weight: 600; }
.rd-sh-col-tag.is-good { color: var(--ok); }
.rd-sh-col-tag.is-warn { color: var(--warn); }
.rd-sh-col-tag.is-bad { color: var(--danger); }
.rd-sh-col-tag.is-muted { color: var(--muted); }
.rd-sh-col-issues { margin: 0 0 2px; padding-left: 16px; }
.rd-sh-col-issues li { font-size: 11.5px; line-height: 1.65; color: var(--warn); word-break: break-word; }

.rd-sh-riskbox {
  display: flex; flex-direction: column; gap: 8px;
  padding: 10px 12px; border: 1px solid var(--danger-line); border-left: 3px solid var(--danger);
  border-radius: 8px; background: var(--bg-card);
}
.rd-sh-riskbox-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rd-sh-riskbox-badge {
  flex: none; padding: 0 6px; border-radius: 4px;
  background: var(--danger-soft); color: var(--danger);
  font-size: 10.5px; font-weight: 700; line-height: 1.7;
}
.rd-sh-riskbox-title { font-size: 11.5px; font-weight: 600; color: var(--danger); }
.rd-sh-risk-item { min-width: 0; }
.rd-sh-risk-item + .rd-sh-risk-item { padding-top: 8px; border-top: 1px solid var(--line-soft); }
.rd-sh-risk-top { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; margin-bottom: 3px; }
.rd-sh-risk-code {
  min-width: 0; max-width: 100%; padding: 1px 6px; border-radius: 4px;
  background: var(--danger-soft); color: var(--danger);
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; font-weight: 600; white-space: pre-wrap; word-break: break-all;
}
.rd-sh-risk-text { font-size: 11.5px; font-weight: 600; color: var(--ink); word-break: break-word; }
.rd-sh-risk-explain, .rd-sh-risk-safer { font-size: 12px; line-height: 1.7; color: var(--ink-2); word-break: break-word; }
.rd-sh-risk-explain b, .rd-sh-risk-safer b { font-weight: 600; }
.rd-sh-risk-explain b { color: var(--danger); }
.rd-sh-risk-safer { margin-top: 3px; }
.rd-sh-risk-safer b { color: var(--warn); }

.rd-sh-conflicts { padding: 6px 8px; border-radius: 6px; background: var(--danger-soft); }
.rd-sh-conflicts .rd-sh-label { color: var(--danger); }
.rd-sh-conflicts code { font-family: var(--mono, ui-monospace, monospace); font-size: 11.5px; color: var(--danger); }

.rd-sh-attempts { display: flex; flex-direction: column; gap: 5px; }
.rd-sh-attempt { border: 1px solid var(--line-soft); border-radius: 7px; background: var(--bg-card); overflow: hidden; }
.rd-sh-attempt-head {
  width: 100%; display: flex; align-items: center; gap: 8px;
  padding: 5px 8px; border: 0; background: var(--bg-sunken);
  font-family: inherit; font-size: 11.5px; color: var(--ink-2); text-align: left; cursor: pointer;
}
.rd-sh-attempt-head:hover { color: var(--ink); }
.rd-sh-attempt-no { flex: none; font-family: var(--mono, ui-monospace, monospace); font-weight: 600; color: var(--ink); }
.rd-sh-attempt-src { flex: none; color: var(--muted); }
.rd-sh-attempt-out { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ink-2); }
.rd-sh-attempt.is-passed .rd-sh-attempt-out { color: var(--ok); }
.rd-sh-attempt.is-fixed_with_followup .rd-sh-attempt-out,
.rd-sh-attempt.is-unverified .rd-sh-attempt-out { color: var(--warn); }
.rd-sh-attempt.is-failed .rd-sh-attempt-out,
.rd-sh-attempt.is-rejected .rd-sh-attempt-out,
.rd-sh-attempt.is-apply_failed .rd-sh-attempt-out,
.rd-sh-attempt.is-error .rd-sh-attempt-out { color: var(--danger); }
.rd-sh-caret { flex: none; color: var(--muted); transition: transform .15s; }
.rd-sh-caret.is-open { transform: rotate(90deg); }
.rd-sh-attempt-body { padding: 7px 8px 8px; display: flex; flex-direction: column; gap: 4px; border-top: 1px solid var(--line-soft); }
.rd-sh-att-line { display: flex; gap: 8px; font-size: 12px; line-height: 1.65; color: var(--ink-2); word-break: break-word; }
.rd-sh-att-k { flex: none; width: 36px; color: var(--muted); font-size: 11.5px; }
.rd-sh-att-line .is-good { color: var(--ok); }
.rd-sh-att-line .is-bad { color: var(--danger); }
.rd-sh-att-line .is-warn { color: var(--warn); }
.rd-sh-att-line .is-muted { color: var(--muted); }
.rd-sh-issues { margin: 0; padding-left: 44px; }
.rd-sh-issues li { font-size: 11.5px; line-height: 1.65; color: var(--warn); word-break: break-word; }
.rd-sh-att-err {
  margin: 0 0 0 44px; padding: 5px 8px; border-radius: 5px;
  background: var(--bg-sunken); color: var(--danger);
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11.5px; line-height: 1.6; white-space: pre-wrap; word-break: break-word;
  max-height: 120px; overflow: auto;
}
@media (prefers-reduced-motion: reduce) {
  .rd-ai-modal-enter-active, .rd-ai-modal-leave-active,
  .rd-sh-modal-enter-active, .rd-sh-modal-leave-active { transition-duration: .01ms !important; }
  .rd-ai-dialog,
  .rd-ai-modal-enter-active .rd-ai-dialog, .rd-ai-modal-leave-active .rd-ai-dialog,
  .rd-sh-modal-enter-active .rd-sh-dialog, .rd-sh-modal-leave-active .rd-sh-dialog { transition-duration: .01ms !important; }
  .rd-ai-live-inline i, .rd-ai-live-dot, .rd-ai-process-track span,
  .rd-ai-skeleton-lines i, .rd-ai-result-in, .rd-btn-spin,
  .rd-sh-modal-enter-active .rd-sh-body { animation-duration: .01ms !important; animation-iteration-count: 1 !important; }
}
</style>