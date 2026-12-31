<template>
  <div :class="['recording-page', 'ui-buttons', { 'is-panel': panelMode, 'is-embed': embedMode, 'is-collapsed': panelCollapsed, 'is-lean': stepsCollapsed, 'is-resizing': resizing, 'is-handle': panelHandle }]">
    <!-- 收起态：整扇窗口被挪到屏幕右缘外，只剩最左边 36 CSS 露在屏幕上，就是这块把手。
         窗口本身缩不到这么窄（Chromium 最小 514 CSS 宽），所以把手是「窗口被裁剩的那条」，
         宽度必须和屏幕露出的部分对上，否则会露出半截正常界面。 -->
    <button v-if="panelHandle" type="button" class="panel-handle embed-rail" title="展开编排面板" @click="expandPanel">
      <span class="rail-caret">‹</span>
      <span class="rail-count">{{ steps.length }}</span>
      <span :class="['rail-dot', { live: isRecording }]"></span>
    </button>

    <!-- 嵌入模式：左 iframe 是被测系统（占用剩余全部宽度），右侧是可收起的编排面板 -->
    <iframe v-if="embedMode" class="embed-frame" :src="targetUrl" title="被测系统"></iframe>

    <button
      v-if="embedMode && panelCollapsed"
      type="button"
      class="embed-rail"
      title="展开编排面板"
      @click="panelCollapsed = false"
    >
      <span class="rail-caret">‹</span>
      <span class="rail-count">{{ steps.length }}</span>
      <span :class="['rail-dot', { live: isRecording }]"></span>
    </button>

    <div v-if="embedMode && !panelCollapsed && !stepsCollapsed" class="embed-resizer" title="拖动调整面板宽度" @pointerdown="startResize"></div>

    <!-- 定位待确认（录制当场弹）：这是**必选**的，不是提醒。
         图不是现场截的，而是录屏环形缓冲里「时间戳 ≤ 按下时刻」的最后一帧：
         点击跳走、同 URL 删行都已经验过，图里永远是按下之前那一页。
         左边看图确认位置，右边按行文本选——长行文本按原字号显示，不靠缩放后的图认字。 -->
    <el-dialog
      :model-value="!!locConfirm && locOwner"
      class="dlg loc-dialog"
      width="min(1180px, calc(100vw - 32px))"
      modal-class="loc-overlay"
      align-center
      append-to-body
      :show-close="false"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
    >
      <template #header>
        <div>确认这一步点的是哪一个</div>
        <div v-if="locConfirm" class="dlg-sub" :title="locConfirm.label">
          第 <b>{{ locConfirm.no }}</b> 步 · {{ locConfirm.label }}
          <span v-if="locConfirm.count" class="loc-head-count">· 匹配 {{ locConfirm.count }} 个</span>
        </div>
      </template>

      <div v-if="locConfirm" :class="['dlg-split', { 'no-shot': !hasShot }]">
        <div v-if="hasShot" class="dlg-viewer">
          <div class="dlg-stage">
            <div
              v-if="locConfirm.shotUrl && !locConfirm.shotMissing"
              class="shot-stage"
              :class="{ 'is-hovering': hoverLoc != null }"
              :style="shotStageStyle"
            >
              <div class="shot-inner" :style="shotInnerStyle">
                <img
                  :src="locConfirm.shotUrl"
                  alt="按下鼠标那一刻的页面"
                  @error="locConfirm.shotMissing = true"
                />
                <button
                  v-for="item in locConfirm.items"
                  :key="item.index"
                  type="button"
                  :class="['shot-box', {
                    'is-picked': locConfirm.picked === item.index,
                    'is-origin': locConfirm.active === item.index,
                    'is-hover': hoverLoc === item.index,
                    'is-dim': hoverLoc != null && hoverLoc !== item.index,
                    'is-tag-out': shotTagOutside(item)
                  }]"
                  :style="shotBoxStyle(item)"
                  :title="item.row || item.text || item.tag"
                  @mouseenter="hoverLoc = item.index"
                  @mouseleave="hoverLoc = null"
                  @focus="hoverLoc = item.index"
                  @blur="hoverLoc = null"
                  @click="pickLocConfirm(item.index)"
                ><span class="shot-no">{{ locTag(item.index) }}</span></button>
              </div>
            </div>
            <span v-else-if="locConfirm.loading" class="dlg-stage-empty">正在取按下那一刻的页面…</span>
            <span v-else class="dlg-stage-empty">{{ locConfirm.shotError || '这一页没留下可靠的图' }}</span>
          </div>
          <div class="shot-bar">
            <p class="shot-tip">图为<b>按下鼠标那一刻</b>的页面，框和右侧候选一一对应。</p>
            <button type="button" class="shot-toggle" @click="locFull = !locFull">
              {{ locFull ? '聚焦候选' : '看整页' }}
            </button>
          </div>
        </div>

        <div class="dlg-panel">
          <div class="dlg-bar">
            <span class="dlg-bar-text">匹配到 <b>{{ locConfirm.count }}</b> 个</span>
            <span v-if="locConfirm.pageGone" class="loc-gone">页面已翻走 · 图为按下那一刻</span>
            <span v-else-if="hasShot" class="dlg-bar-note">点一行，图上会框出它</span>
            <span v-if="locConfirm.count > locConfirm.items.length" class="dlg-bar-note">
              只列前 {{ locConfirm.items.length }} 个
            </span>
          </div>
          <p v-if="locConfirm.loading" class="loc-noshot">正在向浏览器确认这几个候选…</p>
          <p v-else-if="!hasShot" class="loc-noshot">
            {{ locConfirm.shotError || '这一下没留下可靠的图' }}；下面是按下那一刻读到的候选，判断不受影响。
          </p>
          <div class="dlg-scroll">
            <div v-if="locConfirm.items.length" class="loc-list">
              <button
                v-for="item in locConfirm.items"
                :key="item.index"
                type="button"
                :class="['loc-item', {
                  'is-picked': locConfirm.picked === item.index,
                  'is-hover': hoverLoc === item.index
                }]"
                @click="pickLocConfirm(item.index)"
                @mouseenter="hoverLoc = item.index"
                @mouseleave="hoverLoc = null"
                @focus="hoverLoc = item.index"
                @blur="hoverLoc = null"
              >
                <span class="loc-no">{{ locTag(item.index) }}</span>
                <span
                  v-if="hasShot"
                  :class="['loc-thumb', { 'is-off': !thumbable(item), 'is-origin': locConfirm.active === item.index }]"
                >
                  <template v-if="thumbable(item)">
                    <img :src="locConfirm.shotUrl" :style="thumbImgStyle(item)" alt="" />
                  </template>
                  <span v-else class="loc-thumb-off">屏外</span>
                </span>
                <span class="loc-main">
                  <span class="loc-text">{{ rowLabel(item) }}</span>
                  <span class="loc-meta">
                    <span v-if="item.tag">&lt;{{ item.tag }}&gt;</span>
                    <span v-if="locConfirm.active === item.index" class="loc-origin">录制时点的</span>
                    <span v-if="item.visible === false" class="loc-hidden">不在视口里</span>
                  </span>
                </span>
                <span :class="['loc-check', { 'is-on': locConfirm.picked === item.index }]"></span>
              </button>
            </div>
            <p v-else class="dlg-empty">没有可选的候选了</p>
            <p v-if="locConfirm.note" class="loc-note">{{ locConfirm.note }}</p>
          </div>
        </div>
      </div>

      <template #footer>
        <div class="dlg-foot">
          <span class="dlg-foot-note">
            {{ locQueue.length ? `还有 ${locQueue.length} 步待确认` : '选一行才能继续' }}
          </span>
          <div class="dlg-foot-actions">
            <el-button size="small" :loading="locDegrading" @click="degradeLocConfirm">先按录制时定位</el-button>
            <el-button
              type="primary"
              size="small"
              :disabled="!locConfirm || locConfirm.picked == null"
              :loading="locPicking"
              @click="acceptLocConfirm"
            >就这个，继续</el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 点「开始」时已经有步骤：先问保留还是覆盖。合并成一个弹窗而不是两个系统确认框，
         因为两个选项的分量不一样——「覆盖」会丢东西，得让它看起来就有代价。 -->
    <el-dialog
      v-model="startChoice.visible"
      width="min(460px, calc(100vw - 32px))"
      align-center
      append-to-body
      class="dlg start-choice-dialog"
      :close-on-click-modal="false"
    >
      <template #header>
        <div class="sc-head">
          <span class="sc-title">已经有 {{ steps.length }} 步了</span>
          <span class="sc-sub">重新开始会清空它们</span>
        </div>
      </template>
      <div class="sc-body">
        <div class="sc-opt">
          <span class="sc-dot is-keep"></span>
          <div>
            <div class="sc-name">继续录制</div>
            <div class="sc-desc">保留这 {{ steps.length }} 步，重新打开浏览器接着录。新窗口是全新的浏览器环境，上次的登录态不会带过来。</div>
          </div>
        </div>
        <div class="sc-opt">
          <span class="sc-dot is-fresh"></span>
          <div>
            <div class="sc-name">覆盖重来</div>
            <div class="sc-desc">清空这 {{ steps.length }} 步，从起始地址重新开始录。</div>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="sc-foot">
          <el-button text @click="startChoice.visible = false">取消</el-button>
          <div class="sc-actions">
            <el-button :loading="starting" @click="startFresh">覆盖重来</el-button>
            <el-button type="primary" :loading="starting" @click="startContinue">继续录制</el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 保存这次录制：先起名，再落库。
         名字是「录制记录」列表里唯一的辨认依据，也是生成时的用例名称，所以默认带出
         当前用例名，让人只改需要改的部分。 -->
    <el-dialog
      v-model="saveDialog.open"
      width="min(420px, calc(100vw - 32px))"
      align-center
      append-to-body
      class="dlg save-draft-dialog"
      :close-on-click-modal="false"
      @closed="onSaveDialogClosed"
    >
      <template #header>
        <div class="sd-head">
          <span class="sd-title">{{ saveDialog.updating ? '更新这条录制' : '保存这次录制' }}</span>
          <span class="sd-sub">{{ saveDialog.steps }} 个步骤<template v-if="saveDialog.host"> · {{ saveDialog.host }}</template></span>
        </div>
      </template>
      <div class="sd-body">
        <div class="sd-label">录制名称</div>
        <el-input
          ref="saveNameInput"
          v-model="saveDialog.name"
          maxlength="200"
          show-word-limit
          placeholder="例如：终端资产导入导出"
          @keyup.enter="commitSaveDraft"
        />
        <div class="sd-hint">下次在「录制记录」里按这个名字找；生成脚本时也用它作用例名称。</div>
      </div>
      <template #footer>
        <el-button @click="saveDialog.open = false">取消</el-button>
        <el-button type="primary" :loading="savingDraft" @click="commitSaveDraft">
          {{ saveDialog.updating ? '更新存档' : '保存存档' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 拖动落点：挂到 body 上、用视口坐标，才能压在 Sortable 的跟手克隆（body 子节点，
         z-index 100000）上面。留在列表里会被克隆盖住，落点就看不见了。 -->
    <Teleport to="body">
      <div
        v-show="dropLine.show"
        class="drop-line"
        :style="{ top: dropLine.top + 'px', left: dropLine.left + 'px', width: dropLine.width + 'px' }"
        aria-hidden="true"
      ></div>
    </Teleport>

    <div
      v-show="!embedMode || !panelCollapsed"
      class="page-col"
      :class="{ 'is-panel': embedMode }"
      :style="embedMode ? { width: panelWidth + 'px' } : null"
    >
      <!-- 面板窗口（录制时自动弹出的右侧编排栏）：紧凑标题条，把空间都留给步骤 -->
      <div v-if="compactMode" class="panel-head">
        <span :class="['panel-dot', session && session.status === 'recording' ? (paused ? 'is-paused' : 'is-live') : '']"></span>
        <span class="panel-title" :title="panelTitle">{{ panelState }}</span>
        <span v-if="steps.length" class="panel-count">{{ steps.length }} 步</span>
        <!-- 待确认数量放标题条：它决定「现在能不能生成」，比步数更该先看到 -->
        <span v-if="reviewCount" class="panel-pending" :title="`${reviewCount} 步定位未确认（不唯一或仅结构定位），生成前需逐条确认`">{{ reviewCount }} 待确认</span>
        <div class="panel-actions">
          <!-- 头部只放「现在对浏览器做什么」，且一律图标 + tooltip。420px 以下文字按钮会被压成竖排
               （实测 320px 时「录制中」只剩 20px 宽、一个字一行）。拾取 / 配置 / 关浏览器频率低，
               收进「更多」；「收起面板」在关掉页内浮层后没有恢复入口，所以不再提供。 -->
          <template v-if="panelFloat">
            <button v-if="isRecording" type="button" class="panel-icon" :class="{ 'is-on': paused }"
                    :title="paused ? '继续记录步骤（Ctrl+`）' : '浏览器可用，不记录步骤（Ctrl+`）'"
                    @click="togglePause">
              <el-icon><VideoPlay v-if="paused" /><VideoPause v-else /></el-icon>
            </button>
            <button v-if="isRecording" type="button" class="panel-icon is-stop" :disabled="stopping"
                    title="停止录制并关闭录制窗口（步骤保留）" @click="stopRecording">
              <span class="rec-stop" aria-hidden="true"></span>
            </button>
            <el-dropdown trigger="click" placement="bottom-end" @command="onPanelMenu">
              <button type="button" class="panel-icon" title="更多：拾取元素 / 配置 / 关闭浏览器">
                <span class="panel-more" aria-hidden="true"><i></i><i></i><i></i></span>
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="pick" :disabled="!canInspect">{{ picking ? '退出拾取' : '拾取元素' }}</el-dropdown-item>
                  <el-dropdown-item command="config">{{ configExpanded ? '收起配置' : '配置' }}</el-dropdown-item>
                  <el-dropdown-item v-if="canCloseBrowser" command="close" :disabled="closingBrowser" divided>关闭浏览器</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
          <template v-else>
            <el-button text size="small" @click="configExpanded = !configExpanded">{{ configExpanded ? '收起配置' : '配置' }}</el-button>
            <!-- 两种布局都能收起：嵌入模式收的是自己那一栏（宽度还给 iframe，同窗可见）；
                 独立面板窗口收的是整扇窗口，只留屏幕右缘一条 36 CSS 的把手，点它再叫回来。
                 注意这跟步骤区那颗「展开 / 收起」不是一回事——那颗已按用户要求删掉。
                 -->
            <button v-if="embedMode" type="button" class="panel-collapse" title="收起面板，把宽度还给页面" @click="panelCollapsed = true">
              <span class="collapse-arrow">›</span>
            </button>
            <button v-else type="button" class="panel-collapse" title="收起面板：整扇窗口挪到屏幕右缘外，只留一条把手" @click="collapsePanel">
              <span class="collapse-arrow">›</span>
            </button>
          </template>
        </div>
      </div>

      <div v-if="!compactMode" class="page-header">
      <div class="page-intro">
        <div class="eyebrow">录制 · 代码生成</div>
        <h1>自动化工具</h1>
        <p>
          在真实浏览器里操作，记录步骤与唯一定位；录制时会自动打开编排面板，插入断言后按工作区框架生成脚本。
          <span class="hint-dot" title="写入后可预览、提交或撤销；校验失败自动还原">?</span>
        </p>
      </div>
      <div class="page-actions">
        <el-button :icon="Setting" :type="configReady ? 'default' : 'primary'" @click="configOpen = true">
          配置
        </el-button>
        <el-button :icon="MagicStick" @click="openAiOperator">AI 执行用例</el-button>
        <el-button :icon="VideoPlay" :disabled="!config.workspace.trim()" @click="goTestRuns">执行测试</el-button>
        <el-button :icon="Tickets" @click="$router.push('/recording/records')">生成记录</el-button>
        <el-button @click="$router.push('/')">返回首页</el-button>
      </div>
    </div>

    <!-- 主区（步骤）+ 右侧收尾栏；配置收进页头抽屉，生成记录单独成页 -->
    <div class="recording-body">
    <!-- 目标与配置：默认是一张「规格摘要」，点某一行才就地展开编辑。
         六个常驻输入框会把 400px 的侧栏塞成注册表单，读不出轻重。 -->
      <!-- 配置收进右侧抽屉：字段一个没少，只是不再常驻占掉三分之一宽度。
           面板 / 嵌入模式下抽屉退化成内联块（is-inline），还是原来那张卡。 -->
      <div :class="['cfg-shell', compactMode ? 'is-inline' : { 'is-open': configOpen }]">
        <div v-if="!compactMode" class="cfg-backdrop" @click="configOpen = false"></div>
        <div class="cfg-drawer">
          <div v-if="!compactMode" class="cfg-drawer-head">
            <span class="cfg-drawer-title">录制配置</span>
            <span class="cfg-drawer-note">开始录制前确认</span>
            <button type="button" class="cfg-drawer-close" title="关闭（Esc）" @click="configOpen = false">✕</button>
          </div>
        <el-card v-show="!compactMode || configExpanded" class="panel-card config-card">
          <template #header>
            <div class="section-header">
              <span class="card-title">{{ compactMode ? '本次录制的配置' : '录制配置' }}</span>
              <!-- 面板是另一个浏览器实例、临时 profile，关窗即删，说「已记住上次设置」是假的 -->
              <span v-if="compactMode" class="cfg-saved">不会保存</span>
              <span v-else class="cfg-saved">已记住上次设置</span>
            </div>
          </template>

          <!-- 面板里的配置和主窗口不是同一份：开始录制那一刻快照过来的，之后各改各的。
               不说清楚，用户在面板里改完回到主窗口看不到，会以为没生效。 -->
          <div v-if="compactMode" class="cfg-note">
            这里的改动只对本次生成生效，下次录制沿用主窗口的设置。
          </div>

          <div class="cfg-form">
            <!-- 唯一必填项：字号比其余值大一档，视线先落在这里 -->
            <div :class="['cfg-field', 'cfg-field--hero', { 'is-editing': cfgEditing === 'baseUrl' }]">
              <div class="cfg-label">录制起始地址</div>
              <!-- 面板里只读：地址在开始录制那一刻就已经打开了，改它不会让浏览器跳转，
                   只会让下一次录制莫名其妙换地址。 -->
              <div v-if="compactMode" class="cfg-view is-static">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.baseUrl }]">{{ config.baseUrl || '—' }}</span>
                <span class="cfg-ro">只读</span>
              </div>
              <div v-else-if="cfgEditing !== 'baseUrl'" class="cfg-view" @click="beginEdit('baseUrl')">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.baseUrl }]">{{ config.baseUrl || '填写被测系统地址' }}</span>
                <span class="cfg-hint">编辑</span>
              </div>
              <div v-else class="cfg-url-edit">
                <!-- 协议固定成 https / http 两选一，地址里只填域名和路径；粘贴完整 URL 时会自动拆出协议。
                     用 mousedown.prevent 保住输入框焦点，切协议时不会触发 blur 把整行编辑态收掉。 -->
                <div class="cfg-scheme-seg" role="group" aria-label="地址协议">
                  <button
                    type="button"
                    :class="['cfg-scheme-btn', { 'is-on': baseUrlScheme === 'https' }]"
                    @mousedown.prevent
                    @click="baseUrlScheme = 'https'"
                  >https://</button>
                  <button
                    type="button"
                    :class="['cfg-scheme-btn', { 'is-on': baseUrlScheme === 'http' }]"
                    @mousedown.prevent
                    @click="baseUrlScheme = 'http'"
                  >http://</button>
                </div>
                <el-autocomplete
                  :ref="el => setEditRef('baseUrl', el)"
                  v-model="baseUrlRest"
                  class="cfg-input cfg-url-input"
                  :fetch-suggestions="fetchBaseUrlSuggestions"
                  :trigger-on-focus="recentUrls.length > 0"
                  :suffix-icon="ArrowDown"
                  :debounce="0"
                  placeholder="192.168.123.135/login"
                  clearable
                  popper-class="cfg-url-popper"
                  @focus="onBaseUrlFocus"
                  @select="onPickRecentUrl"
                  @blur="endEdit"
                  @keyup.enter="endEdit"
                  @keyup.esc="endEdit"
                />
              </div>
            </div>

            <!-- 工作区只能从根目录里挑：手填的路径写错，要到生成时才炸 -->
            <div class="cfg-field">
              <div class="cfg-label" :title="'必须是 ' + (workspaceRoot || 'AUTOMATION_WORKSPACE_ROOT') + ' 内的目录'">工作区</div>
              <div class="cfg-view is-static">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.workspace }]">{{ config.workspace || '还没有选择工作区' }}</span>
                <span class="cfg-acts">
                  <!-- 面板里不给「更换」：录制已经开始了，中途换工作区不会重新读项目，
                       改了只会在下一次录制里生效，等于给用户埋一个看不见的坑。-->
                  <button v-if="!compactMode" type="button" class="cfg-act" @click="openWorkspacePicker">更换</button>
                  <button type="button" class="cfg-act" :disabled="!config.workspace || detecting" @click="detectWorkspace">
                    {{ detecting ? '检测中' : '检测' }}
                  </button>
                </span>
              </div>
              <div v-if="detect" class="cfg-detect">
                <span :class="['cfg-chip', detect.framework ? 'is-ok' : '']">{{ frameworkName(detect.framework) }}</span>
                <span :class="['cfg-chip', detect.python ? 'is-ok' : 'is-warn']" :title="detect.python || ''">
                  Python {{ detect.python ? tailPath(detect.python) : '未找到' }}
                </span>
                <span :class="['cfg-chip', detect.seleniumlibrary_version ? 'is-ok' : 'is-warn']">
                  SeleniumLibrary {{ detect.seleniumlibrary_version || '未检测到' }}
                </span>
                <template v-if="detect.chrome && (detect.chrome.chrome_version || detect.chrome.driver_version)">
                  <span :class="['cfg-chip', detect.chrome.chrome_version ? 'is-ok' : 'is-warn']"
                        :title="detect.chrome.chrome_version || '未检测到本机 Chrome'">
                    Chrome {{ detect.chrome.chrome_version || '未检测到' }}
                  </span>
                  <span :class="['cfg-chip', detect.chrome.match ? 'is-ok' : 'is-warn']"
                        :title="detect.chrome.reason || (detect.chrome.driver_path || '')">
                    chromedriver {{ detect.chrome.driver_version || '未找到' }}
                    <template v-if="detect.chrome.match"> · 已匹配</template>
                    <template v-else-if="detect.chrome.source === 'cache'">
                      · 将用缓存 {{ detect.chrome.cached_version }}
                    </template>
                    <template v-else-if="detect.chrome.chrome_version"> · 不匹配</template>
                  </span>
                  <button v-if="detect.chrome.chrome_version && !detect.chrome.match && detect.chrome.source !== 'cache'"
                          type="button" class="cfg-act" :disabled="driverDownloading"
                          :title="'下载与本机 Chrome 同版本的 chromedriver 到共享缓存（不改项目 tools/）'"
                          @click="downloadDriver">
                    {{ driverDownloading ? '下载中' : '下载匹配驱动' }}
                  </button>
                </template>
                <!-- 检测结果和用户选的框架不一致：只提示，不擅自改。点不点由用户决定。 -->
                <div v-if="detect.framework && detect.framework !== config.framework" class="cfg-detect-note">
                  <span>项目里检测到 {{ frameworkShort(detect.framework) }}，当前按 {{ frameworkShort(config.framework) }} 生成</span>
                  <button type="button" class="cfg-act" @click="adoptDetectedFramework">改为 {{ frameworkShort(detect.framework) }}</button>
                </div>
                <details v-if="(detect.samples && detect.samples.length) || (detect.evidence && detect.evidence.length)" class="cfg-details">
                  <summary>依据与参考文件</summary>
                  <div v-for="sample in detect.samples || []" :key="sample.path" class="detect-sample">{{ sample.path }}</div>
                  <div v-for="(item, idx) in detect.evidence || []" :key="idx" class="evidence-line">
                    <span class="evidence-kind">{{ item.kind }}</span>
                    <span>{{ item.value === null ? '—' : item.value }}</span>
                    <span class="evidence-source">{{ item.source }}</span>
                  </div>
                </details>
              </div>
            </div>

            <!-- 项目记忆：录制一开始后台读的那份「这个项目怎么写测试」。
                 放在工作区下面是因为它跟着工作区走；默认只露一行状态，
                 展开才看细节——用户要的是「凭什么这么写」，不是一个新的配置项。 -->
            <div v-if="config.workspace" :class="['cfg-field', 'cfg-memory', { 'is-busy': memoryPolling }]">
              <div class="cfg-label">
                项目记忆
                <span class="cfg-acts">
                  <button type="button" class="cfg-act" :disabled="memoryPolling || !config.model" @click="refreshMemory">
                    {{ memoryBusy ? '学习中' : '重学' }}
                  </button>
                </span>
              </div>
              <div class="cfg-view is-static">
                <span :class="['cfg-chip', memoryChip.tone]">{{ memoryChip.text }}</span>
                <span class="cfg-mem-hint" :title="memoryChip.hint">{{ memoryChip.hint }}</span>
              </div>
              <details v-if="memoryMap || memoryFacts.length" class="cfg-details">
                <summary>{{ memoryMap ? '项目地图' : '已经学到什么' }}</summary>
                <pre v-if="memoryMap" class="cfg-map">{{ memoryMap }}</pre>
                <template v-else>
                  <div v-for="item in memoryFacts" :key="item.key" class="cfg-mem-line" :class="{ 'is-warn': item.warn }">
                    <span class="cfg-mem-key">{{ item.label }}</span>
                    <span class="cfg-mem-text">{{ item.text }}</span>
                  </div>
                </template>
                <button type="button" class="cfg-act cfg-mem-forget" @click="forgetMemory">删掉这份记忆</button>
              </details>
            </div>

            <!-- 只有两个取值，分段比下拉少一次点击，也让「当前用哪套」永远可见 -->
            <div class="cfg-field">
              <div class="cfg-label">
                生成框架
                <span v-if="config.frameworkSource === 'auto'" class="cfg-src">自动识别，可手动改</span>
              </div>
              <div class="cfg-seg" role="radiogroup" aria-label="生成框架">
                <button
                  v-for="item in FRAMEWORKS"
                  :key="item.value"
                  type="button"
                  role="radio"
                  :aria-checked="config.framework === item.value"
                  :class="['cfg-seg-item', { 'is-on': config.framework === item.value }]"
                  @click="pickFramework(item.value)"
                >{{ item.short }}</button>
              </div>
            </div>

            <div :class="['cfg-field', { 'is-editing': cfgEditing === 'model' }]">
              <div class="cfg-label">模型</div>
              <div v-if="cfgEditing !== 'model'" class="cfg-view" @click="beginEdit('model')">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.model }]">{{ config.model || '还没选择模型' }}</span>
                <!-- 选完就地调参数：思考强度 / 深度思考 / 最大输出都在弹窗里，
                     顺带能测一次连通。这些只作用于生成与分组，滑块不走这里。 -->
                <button
                  type="button"
                  class="cfg-test"
                  :disabled="!config.model"
                  :title="config.model ? '调整这个模型的生成参数' : '请先选择模型'"
                  @click.stop="openModelParams"
                >
                  <el-icon :size="11"><EditPen /></el-icon>
                  编辑
                </button>
                <span class="cfg-hint">{{ config.model ? '更换' : '选择' }}</span>
              </div>
              <el-select
                v-else
                :ref="el => setEditRef('model', el)"
                v-model="config.model"
                class="cfg-select"
                filterable
                allow-create
                default-first-option
                placeholder="选择模型"
                @change="onModelChange"
                @visible-change="open => { if (!open) endEdit() }"
              >
                <el-option v-for="m in modelOptions" :key="m.value" :label="m.value" :value="m.value" />
              </el-select>
            </div>

            <!-- 目标文件是「产物落点」，不是普通设置项：它决定这次生成写到哪个文件、
                 会不会盖掉已有的。所以这一行比其余字段多一层信息（文件名 / 目录），
                 标签右侧还挂一个状态标——留空是「自动」，填了是「新建」或「已存在」。 -->
            <div :class="['cfg-field', { 'is-editing': cfgEditing === 'targetPath' }]">
              <div class="cfg-label cfg-label--split" title="留空则由任务书按项目约定决定位置">
                目标文件
                <span :class="['tgt-chip', targetState.tone]">{{ targetState.text }}</span>
              </div>
              <div v-if="cfgEditing !== 'targetPath'" class="tgt-row" @click="beginEdit('targetPath')">
                <el-icon class="tgt-ic" :size="15"><Document /></el-icon>
                <span class="tgt-main">
                  <span :class="['tgt-name', { 'is-auto': !targetPathNormalized }]">{{ targetName }}</span>
                  <span class="tgt-sub">{{ targetSub }}</span>
                </span>
                <button
                  type="button"
                  class="tgt-btn"
                  :disabled="!config.workspace.trim()"
                  :title="config.workspace.trim() ? '在工作区里选一个已有文件' : '先选择工作区'"
                  @click.stop="openTargetPicker"
                >
                  <el-icon :size="12"><FolderOpened /></el-icon>
                  选择
                </button>
              </div>
              <el-input
                v-else
                :ref="el => setEditRef('targetPath', el)"
                v-model="config.targetPath"
                class="cfg-input"
                :placeholder="targetPlaceholder"
                clearable
                @blur="endEdit"
                @keyup.enter="endEdit"
                @keyup.esc="endEdit"
              />
              <!-- 留空时「不填会发生什么」由副标题承担，这里不再叠第三行说明。 -->
            </div>

            <div :class="['cfg-field', { 'is-editing': cfgEditing === 'title' }]">
              <div class="cfg-label">用例名称</div>
              <div v-if="cfgEditing !== 'title'" class="cfg-view" @click="beginEdit('title')">
                <span :class="['cfg-text', { 'is-empty': !config.title }]">{{ config.title || '例如：登录成功' }}</span>
                <span class="cfg-hint">编辑</span>
              </div>
              <el-input
                v-else
                :ref="el => setEditRef('title', el)"
                v-model="config.title"
                class="cfg-input"
                placeholder="例如：登录成功"
                maxlength="200"
                clearable
                @blur="endEdit"
                @keyup.enter="endEdit"
                @keyup.esc="endEdit"
              />
            </div>

            <!-- 高级项折成一行：值直接写在右侧，不用展开也知道当前用的是哪个解释器 -->
            <button type="button" class="cfg-adv" @click="showAdvanced = !showAdvanced">
              <span :class="['cfg-caret', { 'is-open': showAdvanced }]">
                <el-icon :size="10"><ArrowDown /></el-icon>
              </span>
              <span>Python 解释器</span>
              <span class="cfg-adv-value">{{ config.python ? tailPath(config.python) : '自动查找 .venv' }}</span>
            </button>
            <div v-if="showAdvanced" :class="['cfg-field', 'cfg-field--sub', { 'is-editing': cfgEditing === 'python' }]">
              <div class="cfg-label">解释器路径（留空则自动查找项目里的 .venv）</div>
              <!-- 面板里只读：解释器在录制开始时已经用来起过检测了，临时换一个不会重新检测 -->
              <div v-if="compactMode" class="cfg-view is-static">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.python }]">{{ config.python || '自动' }}</span>
                <span class="cfg-ro">只读</span>
              </div>
              <div v-else-if="cfgEditing !== 'python'" class="cfg-view" @click="beginEdit('python')">
                <span :class="['cfg-text', 'cfg-mono', { 'is-empty': !config.python }]">{{ config.python || '自动' }}</span>
                <span class="cfg-hint">编辑</span>
              </div>
              <el-input
                v-else
                :ref="el => setEditRef('python', el)"
                v-model="config.python"
                class="cfg-input"
                placeholder="例如 D:/proj/.venv/Scripts/python.exe"
                clearable
                @blur="endEdit"
                @keyup.enter="endEdit"
                @keyup.esc="endEdit"
              />
            </div>
          </div>

          <!-- 首屏的主行动放在配置末尾：它用的是上面这些设置，不该长在另一张卡里。
               存档入口不在这里：配置抽屉要滚到底才看得见，等于没有（用户实测找不到），
               已经挪到「录制步骤」标题行右侧。 -->
          <div v-if="!isRecording && !steps.length && !compactMode" class="cfg-foot">
            <el-button type="primary" class="cfg-start" :loading="starting" @click="startFromConfig">开始录制</el-button>
          </div>
        </el-card>
        </div>
      </div>

    <div class="main-layout">
      <!-- 录制步骤 -->
      <el-card class="panel-card steps-card">
        <template #header>
          <div class="section-header">
            <span class="card-title">录制步骤</span>
            <div class="steps-head-right">
              <!-- AI 分组从工具栏第 4 行挪上来：一次录制基本只用一次，占一格网格太贵，
                   那一格让给「接口请求」。放在标题行右侧、"保存" 左边——它俩都是
                   「对整条流程做一次」的动作，和工具栏里「往步骤里插东西」不是一类。 -->
              <button
                v-if="steps.length >= 2"
                type="button"
                class="steps-ai"
                :disabled="!canEdit || aiGroup.loading"
                :title="aiGroupScopeHint"
                @click="startAiGroup"
              >
                <span v-if="aiGroup.loading" class="steps-ai-spin" aria-hidden="true"></span>
                <!-- 和软盘一样手写图形：图标库里没有「一粒光」这种语义，Loading 是转圈，
                     放着不动时看着像一直在加载。 -->
                <svg v-else class="steps-ai-glyph" viewBox="0 0 24 24" width="12" height="12"
                     fill="none" stroke="currentColor" stroke-width="1.6"
                     stroke-linejoin="round" aria-hidden="true">
                  <path d="M12 3.4l1.9 5.7 5.7 1.9-5.7 1.9L12 18.6l-1.9-5.7L4.4 11l5.7-1.9z" />
                </svg>
                <span>AI 分组</span>
              </button>
              <!-- 存档入口放标题行：录不完的脚本先存一份，下次从「录制记录」里续录。
                   图标按钮不占高度，但入口必须一直在视线里——放进配置抽屉底部时没人找得到。 -->
              <button
                v-if="steps.length"
                type="button"
                :class="['steps-save', { 'is-saved': session && session.draft_id }]"
                :disabled="savingDraft"
                :title="draftTip"
                @click="openSaveDraft"
              >
                <span v-if="savingDraft" class="steps-save-spin" aria-hidden="true"></span>
                <!-- Element Plus 图标库里没有软盘，这里手写一个 24 栅格的 save 图形：
                     外框 + 顶部标签口 + 底部磁盘面，14px 下仍然认得出是「保存」。 -->
                <svg v-else class="steps-save-glyph" viewBox="0 0 24 24" width="14" height="14"
                     fill="none" stroke="currentColor" stroke-width="1.7"
                     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z" />
                  <path d="M17 21v-8H7v8" />
                  <path d="M7 3v5h8" />
                </svg>
              </button>
              <span :class="['state-pill', 'state-' + (session ? session.status : 'idle')]">{{ stateLabel }}</span>
            </div>
          </div>
          <!-- 回放结论：跑没跑通、断在第几步、要不要重跑，全在这一条上。
               放在卡片头而不是步骤列表里——列表是滚动区，这一条是 flex 子项、
               z-index 高于吸顶的工具栏，跟着滚上去就盖在按钮上（「悬浮」就是这么来的）。
               放进头里恒在视线内，也不吃步骤区的高度。 -->
          <div v-if="replayVisible" :class="['replay-scope', 'is-' + (replay.status || 'running')]">
            <span class="replay-scope-dot"></span>
            <template v-if="replayRunning">
              <span class="replay-scope-text">
                回放中 · 第 {{ replay.current || 0 }} 步，共 {{ steps.length }} 步
              </span>
              <el-button text size="small" :disabled="replayStopping" @click="stopReplay">
                {{ replayStopping ? '正在停止…' : '停止' }}
              </el-button>
            </template>
            <template v-else-if="replayFailed">
              <span class="replay-scope-text" :title="replay.error">
                第 {{ replayFailedNo }} 步失败：{{ shortError(replay.error) }}
              </span>
              <span class="replay-scope-actions">
                <el-button text size="small" @click="focusStep(replayFailedNo)">定位</el-button>
                <el-button text size="small" @click="replayFrom(replayFailedNo)">从这步再跑</el-button>
                <el-button text size="small" title="清掉登录态后从第 1 步重跑" @click="replayFresh">从头再跑</el-button>
              </span>
            </template>
            <template v-else-if="replayDone">
              <!-- 通过这一句要说清「几步」：只说「回放通过」等于没说——41 步的录制跑完，
                   和只跑了第 12–41 步，结论的分量完全不同。 -->
              <span class="replay-scope-text" :title="replayDoneText">{{ replayDoneText }}</span>
              <span class="replay-scope-actions">
                <el-button v-if="replayAllPassed && canPlan" text size="small"
                           title="停止录制并回到主窗口生成任务书"
                           @click="goGenerateInConfig">去生成任务书</el-button>
                <el-button text size="small" title="清掉登录态后从第 1 步重跑" @click="replayFresh">从头再跑</el-button>
                <el-button text size="small" @click="replayDismissed = true">收起</el-button>
              </span>
            </template>
            <template v-else>
              <span class="replay-scope-text">回放已停止（没跑完，结论只到停下的那一步）</span>
              <el-button text size="small" title="清掉登录态后从第 1 步重跑" @click="replayFresh">从头再跑</el-button>
              <el-button text size="small" @click="replayDismissed = true">收起</el-button>
            </template>
          </div>
        </template>

        <!-- 工具栏分两组：左边「现在对浏览器做什么」，右边「往步骤里插什么」。
             组本身是一块浅色底，按钮常态无边框，悬停才浮起——少一档样式，视觉就不会碎。 -->
        <!-- 首屏还没有会话时，这一排全是禁用按钮：不显示，注意力留给页头的「配置」。
             面板/嵌入模式靠工具栏开始，所以那里始终保留。 -->
        <!-- 工具栏在面板 / 嵌入模式下一律用紧凑形态（is-lean）：三列网格、按钮小一号。
             以前它跟着「展开 / 收起」走，那颗按钮删掉后工具栏会变回松散的展开形态，
             同一块面板凭空胖一圈（用户实测「不行」）。现在工具栏和步骤行彻底解耦：
             工具栏恒紧凑，步骤行恒完整。 -->
        <div v-if="compactMode || session || steps.length" :class="['toolbar', { 'is-lean': compactMode }]">

          <!-- 面板模式：工具栏只占一行 4 格。六个功能里「等待加载 / 固定等待」合成一个「等待」，
               封装与动作库收进「更多」——420px 下六个文字按钮排两行会白吃掉步骤区 30px，
               而它们在录制过程中都不是高频操作。 -->
          <template v-if="panelFloat">
            <el-button v-if="!isRecording && !steps.length" class="lean-wide" type="primary"
                       :icon="VideoCamera" :loading="booting" @click="onStartClick">开始录制</el-button>
            <div v-else class="panel-tools">
              <button type="button" class="panel-tool" :disabled="!canEdit" @click="insertReload()"
                      title="插入刷新步骤，并实际刷新浏览器">刷新</button>
              <button type="button" class="panel-tool" :disabled="!canEdit" @click="openDraft('assert')"
                      title="判断页面状态是否成立">断言</button>
              <button type="button" class="panel-tool" :disabled="!canEdit"
                      title="插入固定等待：无条件等指定秒数" @click="openDraft('sleep')">等待</button>
              <el-dropdown trigger="click" placement="bottom-end" @command="onPanelTool">
                <button type="button" class="panel-tool" title="封装 / 动作库 / 关闭浏览器">更多</button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="pack" :disabled="!canEdit || !steps.length">{{ selectMode ? '取消封装' : '封装选中的步骤' }}</el-dropdown-item>
                    <el-dropdown-item command="ai-group" :disabled="!canEdit || steps.length < 2"
                                      title="让 AI 按业务逻辑把步骤切成几段并命名；先出方案，确认后才改流程">AI 自动分组</el-dropdown-item>
                    <el-dropdown-item command="library" :disabled="!steps.length">动作库</el-dropdown-item>
                    <el-dropdown-item command="close-step" :disabled="!canEdit" divided
                                      title="往流程里加一步「关闭浏览器」；不会关掉当前录制的浏览器">插入关闭浏览器步骤</el-dropdown-item>
                    <el-dropdown-item v-if="canCloseBrowser" command="close" :disabled="closingBrowser">关闭浏览器</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
          <template v-else>
          <div class="toolbar-group">
            <!-- 录制 / 拾取 / 关闭浏览器：这一组都不改步骤，改的是浏览器状态 -->
            <!-- 首屏（还没有步骤）把主行动放在配置抽屉末尾，这里就不再重复一个「开始」；
                 面板/嵌入模式没有完整配置卡，仍由工具栏承担。 -->
            <el-button v-if="!isRecording && (steps.length || compactMode)" class="lean-wide" type="primary" :icon="VideoCamera" :loading="booting" @click="onStartClick">开始</el-button>
            <!-- 停止用实心红 + 白色方块，这是录制的通用记号；暂停/继续用浅色描边，避免两个重色按钮打架。
                 条件必须写全：上面那个「开始」在首屏是隐藏的，用 v-else 会让「停止」接在隐藏分支上。 -->
            <el-button v-else-if="isRecording && !panelFloat" type="danger" :loading="stopping" title="停止录制并关闭录制窗口（步骤保留）" @click="stopRecording">
              <span class="rec-stop" aria-hidden="true"></span>停止
            </el-button>
            <el-button
              v-if="isRecording && !panelFloat"
              :type="paused ? 'success' : 'default'"
              :plain="paused"
              :icon="paused ? VideoPlay : VideoPause"
              :loading="pausing"
              :title="paused ? '继续记录步骤（Ctrl+`）' : '浏览器可用，不记录步骤（Ctrl+`）'"
              @click="togglePause"
            >
              {{ paused ? '继续' : '暂停' }}
            </el-button>
            <!-- 即时回放：在同一个录制窗口里跑，失败停在那一步、不关浏览器。
                 这是和「调试回放」页的根本区别——那边另起浏览器出报告，这边留着现场改。
                 右侧小箭头选回放速度：只控制步骤之间停多久，方便人眼看清楚，不改断言超时。 -->
            <span v-if="isRecording && !panelFloat" class="replay-control">
              <el-button
                :type="replayRunning || replayStopping ? 'warning' : 'default'"
                :plain="replayRunning || replayStopping"
                :icon="replayRunning || replayStopping ? VideoPause : CaretRight"
                :disabled="replayStopping || (!replayRunning && !canReplayHere)"
                :loading="replayStarting || replayStopping"
                :title="replayStopping
                  ? '正在等当前这一步结束（最长 10 秒）'
                  : (replayRunning
                      ? '停下这次回放，浏览器停在当前页面'
                      : `清掉被测站点的登录态，在当前录制窗口里从第 1 步跑一遍；失败停在原地，可以直接改定位或补一步（当前速度：${replaySpeedLabel}）`)"
                @click="replayRunning ? stopReplay() : replayFresh()"
              >
                {{ replayStopping ? '正在停止…' : (replayRunning ? '停止回放' : '即时回放') }}
              </el-button>
              <el-dropdown
                trigger="click"
                placement="bottom-end"
                :disabled="replayRunning || replayStarting || replayStopping"
                @command="setReplaySpeed"
              >
                <button
                  type="button"
                  class="replay-speed-btn"
                  :title="`回放速度：${replaySpeedLabel}（点箭头切换）`"
                  :disabled="replayRunning || replayStarting || replayStopping"
                  aria-label="选择回放速度"
                >▾</button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item
                      v-for="item in REPLAY_SPEEDS"
                      :key="item.value"
                      :command="item.value"
                    >{{ replaySpeed === item.value ? '✓ ' : '　' }}{{ item.label }}</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </span>
            <!-- 拾取元素从这一排拿掉了：换元素走步骤行里的「编辑」，顶部「更多」菜单里
                 也还留着一个入口。工具栏少一格，按钮正好排成三列。 -->
            <el-button v-if="canCloseBrowser" :icon="Close" :loading="closingBrowser" title="关闭被测浏览器，结束这次录制" @click="closeBrowser">关闭浏览器</el-button>
          </div>

          <span class="toolbar-sep"></span>

          <!-- 主窗口把这一排收进两个下拉：原本 8 个按钮平铺，和「开始」一样重，主次分不出来。
               面板 / 嵌入模式不走这套：窗口只有 600 宽、操作又都在这一步里发生，
               多一层下拉就是每次多一次点击，所以那边保持原来那排平铺按钮。 -->
          <div class="toolbar-group">
            <template v-if="compactMode">
              <el-button
                :icon="Refresh"
                :disabled="!canEdit"
                :loading="addingReload"
                :title="isRecording ? '插入刷新步骤，并实际刷新浏览器' : '插入刷新步骤（已停止录制，不会真刷新）'"
                @click="insertReload()"
              >
                刷新页面
              </el-button>
              <el-button :icon="CircleCheck" :disabled="!canEdit" title="判断页面状态是否成立；可设「等到成立」" @click="openDraft('assert')">添加断言</el-button>
              <el-button :icon="Tickets" :disabled="!canEdit" title="把页面上的一处文字读进变量，后面的断言可以引用它" @click="openDraft('capture')">提取变量</el-button>
              <el-button :icon="Clock" :disabled="!canEdit" title="无条件等待指定秒数" @click="openDraft('sleep')">固定等待</el-button>
              <!-- 滑块和验证码是同一件事的两种形态：都靠视觉模型看页面，只是产出不同。
                   合成一个入口，表单里切 tab——工具栏省一格，用户也不用先判断自己遇到的是哪类。 -->
              <el-button :icon="Pointer" :disabled="!canEdit" title="滑块缺口或验证码：一个入口，表单里切" @click="openDraft('slider')">AI 验证</el-button>
              <!-- 导入和下载合成一个「文件操作」：两者共用「拾取一个按钮 + 配一份文件相关的期望」，
                   分成两个按钮只是把同一件事拆开摆，工具栏还多占一格（12 格正好四行三列）。
                   方向在表单里切，默认落在导入。 -->
              <el-button :icon="FolderOpened" :disabled="!canEdit" title="导入本地文件到上传控件，或校验点击后落下来的文件；方向在表单里切" @click="openFileDraft(null)">文件操作</el-button>
            </template>
            <template v-else>
            <!-- 和行内「+」共用同一份菜单：两处的项、顺序、禁用条件完全一致，
                 否则就会出现「工具栏里有、行内找不到」。 -->
            <el-popover
              :visible="toolbarInsert"
              trigger="manual"
              placement="bottom-start"
              :width="188"
              :show-arrow="false"
              :offset="6"
              :persistent="false"
              popper-class="step-insert-popper ui-buttons"
            >
              <template #reference>
                <el-button
                  :icon="Plus"
                  class="toolbar-insert-trigger"
                  :disabled="!canEdit"
                  title="往流程末尾插入：步骤 / 重定向 / 刷新 / 等待 / 关闭浏览器"
                  @click="toolbarInsert = !toolbarInsert"
                >
                  插入<span class="toolbar-caret">▾</span>
                </el-button>
              </template>
              <StepInsertMenu
                scope="toolbar"
                :active="toolbarInsert"
                :can-edit="canEdit"
                :is-recording="isRecording"
                @command="onInsertTool"
                @close="toolbarInsert = false"
              />
            </el-popover>
            <el-dropdown trigger="click" placement="bottom-start" @command="onMoreTool">
              <el-button :icon="MoreFilled" :disabled="!canEdit" title="滑块验证 / 验证码 / 文件操作">
                更多<span class="toolbar-caret">▾</span>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <!-- 这两类都不自动识别：拖动在 DOM 里和滚动条一样，验证码图与普通缩略图没有可靠区别，
                       点「选择文件」弹的是系统对话框。让用户显式加一步最稳。 -->
                  <el-dropdown-item command="verify" title="滑块缺口或验证码：同一个入口，表单里切 tab">AI 验证</el-dropdown-item>
                  <el-dropdown-item command="file" divided title="导入本地文件到上传控件，或校验点击后落下来的文件">文件操作</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            </template>
          </div>

          <span class="toolbar-sep"></span>

          <!-- 封装：录到「一连串重复动作」时把它们合成一个有名字的动作。
               动作是项目级的（写进 .autocase/actions.json），下次录制还能直接插入。 -->
          <div class="toolbar-group">
            <el-button
              :type="selectMode ? 'warning' : 'default'"
              :plain="selectMode"
              :icon="selectMode ? Close : Files"
              :disabled="!canEdit || !steps.length"
              :title="selectMode ? '退出封装选择（Esc）' : '多选连续步骤，封装为可复用动作'"
              @click="toggleSelectMode"
            >
              {{ selectMode ? '取消封装' : '封装' }}
            </el-button>
            <!-- 接口请求：面板模式没有「插入」下拉，所以它必须在这里有独立入口。
                 这一格原本是「AI 分组」——一次录制只用一次，占一格网格太贵，
                 已经挪到卡片标题行（见 .steps-ai）。宽屏走「插入 ▾」里的那一项。 -->
            <el-button
              v-if="compactMode"
              :icon="Connection"
              :disabled="!canEdit"
              title="插入一步接口请求：可校验状态码 / JSON 字段 / 响应文本，把返回值存成变量"
              @click="openApiStep(null, null)"
            >接口请求</el-button>
            <el-popover
              v-model:visible="actionLib.open"
              placement="bottom-end"
              :width="340"
              trigger="click"
              popper-class="action-lib-popper ui-buttons"
            >
              <template #reference>
                <el-button :icon="Box" :disabled="!steps.length" title="动作库：把已封装的动作插入到流程末尾">
                  动作库<span v-if="actions.length" class="lib-count">{{ actions.length }}</span>
                </el-button>
              </template>
              <div class="lib-head">
                <span class="lib-title">已封装的动作</span>
                <span v-if="!session || !session.actions_saved" class="lib-warn" title="没有选择工作区，动作只在本次录制有效">仅本次</span>
              </div>
              <div v-if="!actions.length" class="lib-empty">
                还没有动作。选中连续的几步，点「封装」把它们合成一个。
              </div>
              <div v-else class="lib-list">
                <div v-for="action in actions" :key="action.id" class="lib-item">
                  <div class="lib-item-main">
                    <div class="lib-name">
                      <span class="lib-name-btn" title="点击重命名" @click="renameAction(action)">{{ action.name }}</span>
                      <!-- 只收拢步骤、没进动作库的那批：换个录制就看不到它们了 -->
                      <span v-if="action.local" class="lib-tag-local" title="只收拢步骤，没进动作库；别的录制看不到它">局部</span>
                    </div>
                    <div class="lib-meta">
                      {{ action.steps }} 步 · 已调用 {{ action.calls }} 次
                      <template v-if="action.params.length"> · {{ action.params.map(p => p.key).join(' / ') }}</template>
                      <el-button v-if="action.local" size="small" text class="lib-promote"
                                 :disabled="!canEdit" title="写进项目动作库，之后的录制也能用"
                                 @click="promoteAction(action)">存入动作库</el-button>
                    </div>
                  </div>
                  <el-button size="small" type="primary" plain :disabled="!canEdit"
                             style="flex:none;white-space:nowrap" @click="insertAction(action)">插入</el-button>
                  <el-button size="small" text :icon="Delete" :disabled="!canEdit || action.calls > 0"
                             :title="action.calls > 0 ? '有调用点，需先解封' : '从动作库删除'" @click="removeAction(action)" />
                </div>
              </div>
            </el-popover>
          </div>
          </template>
        </div>

        <!-- 断言解析器：录制一开始就在后台起进程并预热。状态放这一行，
             不抢工具栏的宽度（那里一行刚好排满），只有异常时才需要用户注意。 -->
        <div v-if="askState" class="ask-hint" :class="askState.status" :title="askState.detail || ''">
          <span class="ask-dot" aria-hidden="true"></span>{{ askHint }}
        </div>

        <div v-if="locPendingOnPanel" class="loc-owner-hint">
          有 <b>{{ locPendingOnPanel }}</b> 步的定位待确认，确认框在录制面板窗口里
        </div>

        <!-- 回放期间也是 paused（不然系统自己的点击会被录成步骤），但这时不该让人去操作浏览器：
             上面那条「可以自由操作」会正好把人劝反。回放的状态由下面那条单独的条说明。 -->
        <div v-if="paused && !replayRunning" class="pause-hint">
          已暂停：可以在浏览器里自由操作（关闭弹层、滚动、试填一遍都不算），这些动作不会被记录。
          按 <b>Ctrl+`</b> 或点「继续」接着录。
        </div>

        <div v-if="isStopped && browserOpen" class="keep-open-hint">
          录制已停止，浏览器仍然开着：可以继续拾取元素、验证断言；确认完成后点「关闭浏览器」。
        </div>

        <div v-if="picking" class="pick-hint">
          拾取模式已开启：在浏览器里点击元素，它会被记为可引用的元素，不会记为操作步骤。
          鼠标划过时页面会框出「这一下会拾到谁」。
          要拾取菜单、下拉、折叠面板里的元素，<b>按住 Alt 再点</b>——这一下会真的展开，不会被拦掉。
          按 <b>Esc</b> 或点上面的「退出拾取」结束。
        </div>
        <el-alert v-if="session && session.error" :title="session.error" type="error" :closable="false" class="session-error" />

        <div v-if="!steps.length && !draft" :class="['steps-empty', { 'is-roomy': !compactMode }]">
          <span class="steps-empty-dot"></span>
          <!-- 启动那两三秒：轮询已经能拿到新会话（status=starting），但步骤还没落地。
               以前这里照旧渲染「还没有步骤 → 配置并开始录制」，看着像没反应、甚至像没配置，
               用户会再点一次（第二次撞 409）。启动期换成一句明确的话。 -->
          <span v-if="compactMode">{{ booting ? '正在打开浏览器…' : '还没有步骤 · 点「开始」后，在弹出的浏览器里操作' }}</span>
          <template v-else-if="booting">
            <div class="steps-empty-title">正在打开浏览器…</div>
            <div class="steps-empty-sub">录制窗口正在启动，几秒后就能在页面上操作。如果桌面上没看到它，多半是被别的窗口挡住了 —— 点一下任务栏上的浏览器图标就会到前面来。</div>
          </template>
          <template v-else>
            <div class="steps-empty-title">还没有步骤</div>
            <div class="steps-empty-sub">先在右上角「配置」里填好起始地址和工作区。点「开始录制」会在独立窗口打开被测页面，你在页面上点过、输入过的内容会一条条出现在这里。</div>
            <el-button class="steps-empty-cta" type="primary" :icon="Setting" @click="configOpen = true">配置并开始录制</el-button>
          </template>
        </div>

        <!-- 就地续录的全局提示：锚点步骤可能被滚出视野，退出入口不能只挂在那一行上。 -->
        <div v-if="insertAfterNo !== null" class="insert-scope">
          <span class="insert-scope-dot"></span>
          <span class="insert-scope-text">就地续录中：接下来录到 / 插入的步骤都在第 {{ insertAfterNo }} 步之后</span>
          <el-button text size="small" class="insert-scope-off" @click="setInsertAnchor(null)">回到末尾</el-button>
        </div>

        <ol v-if="steps.length || draft" ref="timelineEl" :class="['timeline', { 'is-action-editing': actionEdit.open }]">
          <!-- 落点是「第 1 步之前」时，卡片得长在整个列表上方，不能挂在末尾 -->
          <li v-if="draft && draft.afterNo === 0" id="draft-slot" class="draft-slot"></li>
          <template v-for="(step, index) in shownFlowSteps" :key="step.no">
          <!-- 段头：这一段的名字就是生成脚本时的函数名，所以改名入口就放在名字上。
               折叠只影响显示，段里的步骤还是原来的步骤，展开后照常改值。 -->
          <li
            v-if="isGroupStart(step)"
            :data-group="step.group"
            :class="['group-head', { 'is-collapsed': isGroupCollapsed(step) }]"
            @click.stop="toggleGroup(step.group)"
          >
            <el-button
              class="group-caret"
              text
              :icon="isGroupCollapsed(step) ? ArrowRight : ArrowDown"
            />
            <span class="group-name" :title="groupOf(step)?.name || ''">{{ groupOf(step)?.name || '分组' }}</span>
            <span class="group-count">{{ groupOf(step)?.count }} 步</span>
            <span class="group-actions" @click.stop>
              <el-button text size="small" :disabled="!canEdit" @click="renameGroup(groupOf(step))">改名</el-button>
              <el-button text size="small" :disabled="!canEdit" @click="dissolveGroup(groupOf(step))">拆开</el-button>
            </span>
          </li>
          <li
            v-show="!isGroupCollapsed(step)"
            :data-step-no="step.no"
            :class="['step', 'type-' + step.type, {
              'is-blocked': ['ambiguous', 'suspect'].includes(effectiveStatus(step)),
              'is-flash': flashingNo === step.no,
              'is-selecting': selectMode,
              'is-picked': isPicked(step.no),
              'is-call': step.type === 'call',
              'is-draft-out': step.no < 0,
              'is-tied-step': tiedFlowNos.has(step.no),
              'is-action-editing': actionEdit.open,
              'is-anchor': insertAfterNo === step.no,
              'is-replay-current': replayRunning && replay.current === step.no,
              'is-in-group': !!step.group,
              'is-group-end': !!step.group && shownFlowSteps[index + 1]?.group !== step.group
            }]"
            @click="onRowClick(step)"
            @mouseenter="warmStepMenu(step.no)"
          >
            <!-- 多选态下编号位置换成勾选圈：拖拽排序这时候关着，编号没有用 -->
            <div v-if="selectMode" class="step-check" :class="{ 'is-on': isPicked(step.no) }">
              <span v-if="isPicked(step.no)" class="step-check-mark"></span>
            </div>
            <div
              v-else
              class="step-no"
              :title="canEdit
                ? (actionEdit.open
                    ? (tiedFlowNos.has(step.no) ? '和标签页切换绑定，不能单独拖进动作' : '按住可拖进展开的动作；编辑动作时不能单独调整流程顺序')
                    : '按住拖动可排序')
                : ''"
            >{{ actionEdit.open ? index + 1 : step.no }}</div>
            <div class="step-body">
              <!-- 就地编辑：只改值，不动定位（输入步骤走完整表单，见 FORM_EDIT_TYPES） -->
              <div v-if="editing && editing.no === step.no" class="step-editor">
                <template v-if="step.type === 'select'">
                  <el-input v-model="editing.value" size="small" placeholder="选项值（value）" @keyup.enter="saveEdit" />
                  <el-input v-model="editing.label" size="small" placeholder="选项文本（可选）" @keyup.enter="saveEdit" />
                </template>
                <el-input
                  v-else-if="step.type === 'goto'"
                  v-model="editing.url"
                  size="small"
                  placeholder="http(s)://..."
                  @keyup.enter="saveEdit"
                  @keyup.esc="cancelEdit"
                />
                <el-input
                  v-else-if="step.type === 'press'"
                  v-model="editing.value"
                  size="small"
                  placeholder="键名，如 Enter / Control+Enter / ArrowDown"
                  @keyup.enter="saveEdit"
                  @keyup.esc="cancelEdit"
                />
                <el-select
                  v-else-if="step.type === 'dialog'"
                  v-model="editing.value"
                  size="small"
                  placeholder="弹窗怎么处理"
                >
                  <el-option label="点「确定」(accept)" value="accept" />
                  <el-option label="点「取消」(dismiss)" value="dismiss" />
                </el-select>
                <el-input-number
                  v-else-if="step.type === 'sleep'"
                  v-model="editing.seconds"
                  :min="0.1"
                  :max="600"
                  :step="0.5"
                  :precision="1"
                  size="small"
                  controls-position="right"
                />
                <div v-else-if="step.type === 'click'" class="step-edit-click">
                  <div class="step-edit-head">编辑这一步 · 点击</div>
                  <div class="step-edit-line">
                    <span class="step-edit-k">目标元素</span>
                    <span class="step-edit-v" :title="editing.targetLabel">{{ editing.targetLabel }}</span>
                    <span v-if="editing.picking" class="step-edit-live">请在浏览器里点新元素</span>
                    <el-button
                      size="small"
                      :type="editing.picking ? 'warning' : 'default'"
                      :loading="editing.repickBusy"
                      :disabled="!editing.picking && !canInspect"
                      :title="canInspect
                        ? '在浏览器里重新点选这一步的目标元素'
                        : '浏览器已关闭，无法拾取'"
                      @click="editing.picking ? stopRepick() : startRepick()"
                    >{{ editing.picking ? '取消拾取' : '重新拾取定位' }}</el-button>
                  </div>
                  <div class="step-edit-line">
                    <span class="step-edit-k">执行前等待</span>
                    <el-input-number
                      v-model="editing.settle"
                      :min="0"
                      :max="360"
                      :step="0.5"
                      :precision="1"
                      :controls="false"
                      size="small"
                      class="step-edit-settle"
                    />
                    <span class="step-edit-unit">秒</span>
                    <span class="step-edit-hint">0 表示不等，先等元素出现再点</span>
                  </div>
                  <div v-if="editing.picking" class="step-edit-hint">
                    按住 Alt 再点可以展开菜单 / 下拉里的元素；按 Esc 或点「取消拾取」结束。
                  </div>
                </div>
                <div class="step-editor-actions">
                  <el-button size="small" type="primary" :loading="editing.saving" :disabled="editing.picking" @click="saveEdit">保存</el-button>
                  <el-button size="small" @click="cancelEdit">取消</el-button>
                </div>
              </div>
              <template v-else>
                <div class="step-main" @click="onStepMainClick(step)">
                  <!-- 调用卡左侧的展开箭头：动作内容要铺开读、要拖步骤，收起时只留这一行。
                       放在 step-main 里而不是右侧操作区：编辑态会收掉右侧按钮，但收起的入口不能消失。 -->
                  <el-button
                    v-if="step.type === 'call' && callAction(step)"
                    class="call-expand"
                    text
                    :icon="actionEdit.open && actionEdit.callNo === step.no ? ArrowUp : ArrowDown"
                    :disabled="!canEditAction"
                    :title="canEditAction
                      ? (actionEdit.open && actionEdit.callNo === step.no
                          ? '收起动作内容（未保存的改动会问一句）'
                          : `展开动作内容（${callAction(step).steps} 步）`)
                      : (actionEditBlockReason || '当前不能编辑动作')"
                    @click.stop="toggleActionEditor(step)"
                  />
                  <span :class="kindTagClass(step)">
                    <!-- 带等待的断言和立即断言在列表里必须一眼分得开，加个小钟做标识 -->
                    <el-icon v-if="step.type === 'wait'" class="kind-icon"><Timer /></el-icon>{{ kindTagText(step) }}
                  </span>
                  <span class="step-text" :title="stepDescription(step)">{{ compactMode ? panelStepText(step) : stepDescription(step) }}</span>
                  <span v-if="step.no < 0" class="draft-out-tag" title="从动作里拖出来，保存后正式成为流程步骤">从动作移出</span>
                  <span v-if="step.ui_context && step.ui_context.in_dialog" class="ui-ctx-tag" title="这一步是在弹窗/浮层内操作的">弹窗内</span>
                </div>
                <!-- 面板窄：goto 的地址单独一行等宽小字。挤在同一行时它会被省略成「打开 https:」，
                     而地址恰恰是这一步最该看清的东西。 -->
                <div v-if="compactMode && step.type === 'goto' && step.url" class="step-url" :title="step.url">{{ step.url }}</div>
                <!-- 接口步骤的副行：几条校验、取了哪些变量。
                     以前直接借了 goto 的 .step-url（等宽 URL 小字），结果只有面板模式有样式，
                     宽屏下这是一段没样式的正文——14px、贴到序号列、比自己标题还重。
                     这里给它自己的排版：一行 11.5px 的弱化说明 + 变量做成小标签。 -->
                <div v-if="step.type === 'request'" class="step-req" :title="apiStepDetail(step)">
                  <el-icon class="step-req-icon"><CircleCheck /></el-icon>
                  <span :class="['step-req-text', { 'is-none': !(step.checks || []).length }]">
                    {{ requestCheckText(step) }}
                  </span>
                  <template v-if="requestVars(step).length">
                    <span class="step-req-sep">·</span>
                    <span class="step-req-text">变量</span>
                    <code v-for="name in requestVars(step)" :key="name" class="step-req-var">{{ name }}</code>
                  </template>
                </div>
                <!-- 调用卡：把这次调用的实参摊开。不同调用点通常只差这一两个值，
                     不显示的话用户得逐个点开才发现「这里传的还是 admin」。 -->
                <div v-if="step.type === 'call'" class="call-args">
                  <template v-for="arg in callArgs(step)" :key="arg.key">
                    <!-- 编辑态：就地变成输一件小事。改一个「（空）」不该占一整个弹窗。 -->
                    <span v-if="isArgEditing(step, arg)" class="call-arg is-editing" @click.stop>
                      <span class="call-arg-key">{{ arg.key }}</span>
                      <el-input
                        :ref="setArgInput"
                        v-model="argEdit.value"
                        size="small"
                        class="call-arg-input"
                        :maxlength="500"
                        :placeholder="`${arg.key} 的值`"
                        @keyup.enter="commitArgEdit"
                        @keyup.esc="cancelArgEdit"
                        @blur="commitArgEdit"
                      />
                    </span>
                    <!-- 非编辑态：点一下就地改。悬停才给可点反馈，平时还是安静的标签。 -->
                    <button
                      v-else
                      type="button"
                      :class="['call-arg', {
                        'is-editable': canEdit,
                        'is-missing': !arg.value
                      }]"
                      :title="canEdit
                        ? (arg.value ? `改「${arg.key}」这一次传的值` : `「${arg.key}」还没填，点一下填写`)
                        : '当前不能编辑参数'"
                      @click.stop="startArgEdit(step, arg)"
                    >
                      <span class="call-arg-key">{{ arg.key }}</span>
                      <span class="call-arg-value">{{ arg.value || '未填' }}</span>
                    </button>
                  </template>
                  <span v-if="!callArgs(step).length" class="call-noarg">无参数</span>
                  <span v-if="callMissing(step)" class="call-missing" title="动作库里找不到这个动作，解封或删除它">动作已删除</span>
                </div>
                <!-- 回放失败留在这一步上：系统抓到的原因 + 就地重跑的入口。
                     和「调试回放」页不同，这里浏览器就停在这一步的页面上，
                     改完定位点一下就能接着验，不用重新开录制恢复现场。 -->
                <div v-if="step.replay_error" class="step-replay-error" @click.stop>
                  <div class="sre-head">
                    <span class="sre-badge">回放失败</span>
                    <span class="sre-msg" :title="step.replay_error.message">{{ shortError(step.replay_error.message) }}</span>
                    <span v-if="step.replay_error.at" class="sre-at">{{ step.replay_error.at }}</span>
                  </div>
                  <div class="sre-foot">
                    <el-button text size="small" @click="replayFrom(step.no)">从这步再跑</el-button>
                    <!-- 失败不自动改锚点：要接着录就显式点这里，锚点只由用户决定。 -->
                    <el-button
                      text
                      size="small"
                      :disabled="!isRecording"
                      title="把接下来录到的步骤插到这一步后面"
                      @click="setInsertAnchor(step.no)"
                    >{{ insertAfterNo === step.no ? '已从这里继续' : '从这里继续录制' }}</el-button>
                  </div>
                </div>
                <div v-if="stepWaitHint(step)" class="step-replay-hint" @click.stop>
                  <div class="srh-head">
                    <span class="srh-badge">可能需要等待</span>
                    <span class="srh-msg" :title="stepWaitHint(step).message + (stepWaitHint(step).at ? ' · ' + stepWaitHint(step).at : '')">{{ shortError(stepWaitHint(step).message) }}</span>
                  </div>
                  <div class="srh-foot">
                    <el-button
                      v-if="step.replay_hint"
                      text
                      size="small"
                      :disabled="replayRunning"
                      @click="replayFrom(step.no)"
                    >从这步再跑</el-button>
                    <el-button
                      class="srh-insert"
                      size="small"
                      :icon="Plus"
                      :loading="insertingWaitNo === step.no"
                      :disabled="replayRunning || insertingWaitNo > 0"
                      :title="`在这步${hintPlacement(step) === 'after' ? '之后' : '之前'}插入固定等待 ${hintSeconds(step)} 秒`"
                      @click="insertWaitAround(step)"
                    >{{ hintButtonText(step) }}</el-button>
                  </div>
                </div>
                <div v-if="step.text" class="step-note">{{ step.text }}</div>
                <!-- 动作编辑：展开后是一份草稿，保存才落到动作和流程上；取消/收起直接丢草稿。 -->
                <div
                  v-if="step.type === 'call' && actionEdit.open && actionEdit.callNo === step.no"
                  class="action-editor"
                  @click.stop
                >
                  <div class="ae-head">
                    <span class="ae-title">动作内容</span>
                    <span class="ae-count">{{ actionEdit.items.length }} 步</span>
                    <span v-if="actionEdit.calls > 1" class="ae-warn"
                          :title="`这个动作在流程里被调用了 ${actionEdit.calls} 次，保存后所有调用点一起变`">
                      被调用 {{ actionEdit.calls }} 次 · 改动会影响所有调用点
                    </span>
                    <span v-if="isRecording" class="ae-warn"
                          title="录制还在继续：编辑期间新录到的步骤不会显示在列表里，保存后按录制顺序接在流程末尾">录制中 · 新步骤保存后接在末尾</span>
                    <span v-if="session && !session.actions_saved" class="ae-warn"
                          title="没有选择工作区，动作库不落盘，改动只在本次录制有效">仅本次会话</span>
                    <span v-if="callAction(step) && callAction(step).used_as === 'teardown'"
                          class="ae-warn" title="这个动作同时被当成后置处理，保存后收尾也会一起变">同时是后置处理</span>
                    <span v-if="actionEdit.dirty" class="ae-dirty">未保存</span>
                  </div>
                  <div v-if="actionEdit.busy" class="ae-empty">正在读取动作内容…</div>
                  <template v-else>
                    <ol :ref="setActionListEl" :class="['action-steps', { 'is-empty': !actionEdit.items.length }]">
                      <li
                        v-for="(item, idx) in actionEdit.items"
                        :key="item.sid"
                        :class="['action-step', { 'is-tied': tiedActionSids.has(item.sid) }]"
                      >
                        <span
                          class="action-step-no"
                          :title="tiedActionSids.has(item.sid)
                            ? '标签页切换和它的前一步绑定，不能单独拖动'
                            : '按住拖动排序；拖到上面的流程里可移出动作'"
                        >{{ idx + 1 }}</span>
                        <span :class="kindTagClass(item.step)">{{ kindTagText(item.step) }}</span>
                        <span class="action-step-text" :title="stepDescription(item.step)">{{ stepDescription(item.step) }}</span>
                        <span class="action-step-tail">
                          <span v-if="item.src === 'flow'" class="ae-from" title="从流程拖进来；保存后会从流程移走">来自流程</span>
                          <span v-for="key in item.paramKeys" :key="key" class="ae-param"
                                :title="`参数 {{${key}}}：调用时按各调用点的实参填充`">{{ key }}</span>
                          <span v-if="item.changes && Object.keys(item.changes).length"
                                class="ae-param" title="这一步改过参数，点「保存」才对所有调用点生效">已改</span>
                          <el-button
                            v-if="actionStepFields(item.step).length"
                            class="action-step-edit"
                            text
                            :icon="EditPen"
                            title="改这一步的参数（改的是动作定义，所有调用点一起变）"
                            @click.stop="openActionStepEdit(idx)"
                          />
                          <el-button
                            class="action-step-del"
                            text
                            :icon="Delete"
                            :disabled="tiedActionSids.has(item.sid)"
                            :title="tiedActionSids.has(item.sid)
                              ? '标签页切换和它的前一步绑定，不能单独删除'
                              : '从动作里删除这一步（保存后生效）'"
                            @click.stop="removeActionItem(idx)"
                          />
                        </span>
                      </li>
                      <li v-if="!actionEdit.items.length" class="action-empty-drop">
                        动作里没有步骤了；把流程里的步骤拖到这里，至少保留一步才能保存。
                      </li>
                    </ol>
                    <div class="ae-foot">
                      <span class="ae-hint">
                        保存直接更新这个动作{{ actionEdit.calls > 1 ? '，所有调用点一起生效' : '' }}；
                        拖进/拖出会同时调整流程，保存后重新编号。
                      </span>
                      <el-button size="small" :disabled="actionEdit.saving" @click="cancelActionEdit">取消</el-button>
                      <el-button
                        size="small"
                        type="primary"
                        :loading="actionEdit.saving"
                        :disabled="!actionEdit.dirty || !actionEdit.items.length"
                        @click="saveActionEdit"
                      >保存</el-button>
                    </div>
                  </template>
                </div>
                <!-- 点击引起的跳转：脚本里会在这一步后补一句「等跳转落地」，
                     这里把落点标出来，否则生成的那行 waitForURL 看起来像凭空多出来的 -->
                <div v-if="step.nav_to" class="step-nav" :title="step.nav_to">
                  <span class="step-nav-arrow">→</span>
                  <span class="step-nav-url">{{ navPath(step.nav_to) }}</span>
                </div>
                <div v-if="step.target" class="step-locator">
                  <!-- 页面归属：两个页面都有「确定」时，只看元素名分不出是哪个。 -->
                  <span v-if="pageLabel(step)" class="step-page" :title="pageTitleAttr(step)">{{ pageLabel(step) }}</span>
                  <span class="step-alias">{{ step.target.alias || '未命名元素' }}</span>
                  <code v-if="!panelMode" class="locator-code">{{ locatorText(step.target) }}</code>
                  <el-tag size="small" :type="statusTone(effectiveStatus(step))" effect="light" :title="statusHint(step)">
                    {{ statusLabel(effectiveStatus(step)) }}
                  </el-tag>
                  <span v-if="chosenOf(step.target)?.index_invalid" class="chosen-warn"
                        title="序号已失效，生成后点不到；请重新选择">序号已失效</span>
                  <!-- 图标按钮这类控件：你点的是里层的图形，但脚本点的是元素的中心，
                       中心被挡住时 Playwright 会拒绝点击。录制时已自动改用能点到的父容器。 -->
                  <span v-if="step.target.snap && step.target.snap.lifted" class="lifted-hint"
                        :title="`中心点被遮挡（Playwright 会报 intercepts pointer events），定位已上提至可点击父容器；原为 <${step.target.snap.lifted}>`"
                  >已上提</span>
                  <!-- 人眼确认：把这条定位匹配到的元素全部框出来。比任何文字都可靠，
                       尤其是「两个都叫确定」这种文本和行文本都一样的场景。 -->
                  <el-button
                    v-if="step.no > 0"
                    class="peek-btn"
                    text
                    :icon="Aim"
                    :loading="peek.no === step.no && !!peek.loading"
                    :disabled="!canInspect"
                    :title="canInspect ? '在当前页面框出该定位匹配的元素' : '浏览器已关闭，无法框出元素'"
                    @click.stop="peekTarget(step)"
                  />
                  <!-- 定位详情：采用的到底是哪一条、此刻页面上还在不在、唯不唯一。
                       和准星分工：准星是「圈出来我自己看」，这里是「给我一个结论 + 逐条候选」。 -->
                  <el-button
                    v-if="step.no > 0"
                    class="loc-detail-btn"
                    text
                    :icon="Search"
                    :disabled="!canInspect"
                    :title="canInspect ? '查看定位并在当前页面校验唯一性' : '浏览器已关闭，无法校验当前页面'"
                    @click.stop="openLocDetail(step)"
                  />
                </div>
                <!-- 面板里定位默认收起，hover / 聚焦时展开。
                     不放在上面那行里：它是 flex-wrap 的子项，收起时也会占掉一整行和
                     行间距，卡片会白高 8px。也不用 display:none↔block —— 不可过渡，
                     卡片会在一帧内跳高，下面的行全被顶一下。 -->
                <div v-if="panelMode && step.target" class="locator-reveal">
                  <div class="locator-reveal-inner">
                    <code class="locator-code">{{ locatorText(step.target) }}</code>
                  </div>
                </div>
                <div v-if="peek.no === step.no" class="peek-panel">
                  <div class="peek-head">
                    <template v-if="peek.count">
                      <span class="peek-title">匹配到 {{ peek.count }} 个，当前用的是第 {{ peek.active + 1 }} 个</span>
                      <code class="peek-desc">{{ peek.desc }}</code>
                    </template>
                    <span v-else class="peek-title">{{ peek.note }}</span>
                    <el-button class="peek-close" text :icon="Close" title="关闭" @click.stop="closePeek" />
                  </div>
                  <div v-if="peek.items.length" class="peek-items">
                    <button
                      v-for="item in peek.items"
                      :key="item.index"
                      type="button"
                      :class="['peek-item', { 'is-active': item.index === peek.active }]"
                      @click.stop="choosePeek(item.index)"
                    >
                      <span class="peek-no">{{ item.index + 1 }}</span>
                      <span class="peek-text">{{ item.row || item.text || ('<' + item.tag + '>') }}</span>
                      <span v-if="!item.visible" class="peek-hidden">不可见</span>
                    </button>
                  </div>
                  <div v-if="peek.count > peek.items.length" class="peek-more">
                    共 {{ peek.count }} 个，这里只列出前 {{ peek.items.length }} 个
                  </div>
                  <div v-if="peek.note && peek.count" class="peek-more">{{ peek.note }}</div>
                </div>
              </template>
            </div>
            <div v-if="!selectMode && !actionEdit.open" class="step-actions">
              <!-- 上移/下移已删掉：排序拖编号就行，省下的宽度留给标题。
                   执行前等待平时只显示「⏱ 5s」；点时钟才展开秒数输入，再点一次收回。 -->
              <!-- 并入相邻段：只有当这一步在段外、且上下紧挨着某个段时才出现 -->
              <template v-if="neighborsOf(step).length === 1">
                <el-button
                  text
                  :icon="Connection"
                  :disabled="!canEdit"
                  :title="`把第 ${step.no} 步并入「${neighborsOf(step)[0].name}」`"
                  @click.stop="absorbIntoGroup(step, neighborsOf(step)[0])"
                />
              </template>
              <el-dropdown
                v-else-if="neighborsOf(step).length > 1"
                trigger="click"
                placement="bottom-end"
                popper-class="ui-buttons"
                @command="gid => absorbIntoGroup(step, groupById[gid])"
              >
                <el-button text :icon="Connection" :disabled="!canEdit" title="把这一步并入相邻的分组" />
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-for="g in neighborsOf(step)" :key="g.id" :command="g.id">
                      并入「{{ g.name }}」
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
              <span v-if="step.type === 'click'" class="settle-ctrl">
                <el-button
                  text
                  :icon="Timer"
                  :class="['settle-toggle', { 'is-on': step.settle }]"
                  :disabled="!canEdit"
                  :title="step.settle ? `执行前最多等 ${step.settle.timeout} 秒，点一下修改` : '加执行前等待：先等这个元素出现再点'"
                  @click.stop="toggleSettle(step)"
                />
                <button
                  v-if="step.settle && settleEditNo !== step.no"
                  type="button"
                  class="settle-value"
                  :disabled="!canEdit"
                  title="点击修改等待秒数"
                  @click.stop="settleEditNo = step.no"
                >{{ step.settle.timeout }}s</button>
                <template v-if="step.settle && settleEditNo === step.no">
                  <el-input-number
                    :model-value="step.settle.timeout"
                    :min="0.5"
                    :max="360"
                    :step="0.5"
                    :controls="false"
                    size="small"
                    class="settle-input"
                    @click.stop
                    @change="value => setStepSettle(step, value)"
                  />
                  <el-button
                    text
                    :icon="Close"
                    :disabled="!canEdit"
                    title="取消执行前等待"
                    @click.stop="clearSettle(step)"
                  />
                </template>
              </span>
              <!-- 允许重试：只对点击开放。勾上之后生成的是
                   Wait Until Keyword Succeeds 2x 500ms Click Element ${...}，
                   治的是「元素在、但点下去那一刻被换掉 / 被挡住」——这类失败会抛异常，
                   重试会重新定位、重新取坐标。 -->
              <span v-if="step.type === 'click'" class="retry-ctrl">
                <el-button
                  text
                  :icon="Refresh"
                  :class="['retry-toggle', { 'is-on': step.retry }]"
                  :disabled="!canEdit"
                  :title="step.retry
                    ? `点击会重试：最多 ${step.retry.times} 次，间隔 ${step.retry.gap_ms}ms，点一下修改`
                    : '允许重试：点的时候元素被换掉 / 被挡住，就重新定位再点一次'"
                  @click.stop="toggleRetry(step)"
                />
                <button
                  v-if="step.retry && retryEditNo !== step.no"
                  type="button"
                  class="retry-value"
                  :disabled="!canEdit"
                  title="点击修改重试次数与间隔"
                  @click.stop="retryEditNo = step.no"
                >{{ step.retry.times }}×{{ step.retry.gap_ms }}ms</button>
                <template v-if="step.retry && retryEditNo === step.no">
                  <el-input-number
                    :model-value="step.retry.times"
                    :min="2"
                    :max="5"
                    :step="1"
                    :controls="false"
                    size="small"
                    class="retry-input"
                    title="最多尝试几次（含第一次点击）"
                    @click.stop
                    @change="value => setStepRetry(step, { times: value })"
                  />
                  <span class="retry-times">次</span>
                  <el-input-number
                    :model-value="step.retry.gap_ms"
                    :min="50"
                    :max="5000"
                    :step="50"
                    :controls="false"
                    size="small"
                    class="retry-input"
                    title="两次尝试之间等多久（毫秒）"
                    @click.stop
                    @change="value => setStepRetry(step, { gap_ms: value })"
                  />
                  <span class="retry-times">ms</span>
                  <el-button
                    text
                    :icon="Close"
                    :disabled="!canEdit"
                    title="取消重试"
                    @click.stop="clearRetry(step)"
                  />
                </template>
              </span>
              <el-popover
                v-if="canEdit && stepMenuReady(step.no)"
                :visible="plusStep === step.no"
                trigger="manual"
                placement="bottom-end"
                :width="188"
                :show-arrow="false"
                :offset="6"
                :persistent="false"
                popper-class="step-insert-popper ui-buttons"
              >
                <template #reference>
                  <el-button
                    text
                    class="step-plus-trigger"
                    :icon="Plus"
                    title="在这一步之后插入 / 复制 / 就地续录 / 从这里回放"
                    @click.stop="togglePlus(step.no)"
                  />
                </template>
                <!-- 一级 7 项 + 一个悬浮二级。9 项平铺时卡片高约 370px，一点就盖住半屏步骤；
                     分组之后约 210px，且「插入什么」这一层只在悬停时才展开。 -->
                <StepInsertMenu
                  scope="row"
                  :active="plusStep === step.no"
                  :can-edit="canEdit"
                  :is-recording="isRecording"
                  :anchored="insertAfterNo === step.no"
                  :can-duplicate="canDuplicate(step)"
                  :can-replay-here="canReplayHere"
                  :replay-running="replayRunning"
                  :replay-stopping="replayStopping"
                  @command="kind => onInsertCommand(kind, step.no)"
                  @close="closePlus(step.no)"
                />
              </el-popover>
              <!-- 还没悬停过：先占个位。83 行各挂一个下拉，首屏实测 690ms，
                   其中约 640ms 都花在这些下拉上（对照：不挂 48ms）。鼠标要移到这一行
                   才点得到「+」，所以真去点的时候早就是真下拉了。 -->
              <el-button
                v-else-if="canEdit"
                text
                class="step-plus-trigger"
                :icon="Plus"
                title="在这一步之后插入 / 复制 / 就地续录 / 从这里回放"
                @mouseenter="warmStepMenu(step.no)"
                @focus="warmStepMenu(step.no)"
                @click.stop="warmStepMenu(step.no)"
              />
              <el-button
                v-if="step.type === 'call' && callAction(step) && callAction(step).params.length"
                text
                :icon="EditPen"
                :disabled="!canEdit"
                title="改这一次调用的参数值"
                @click.stop="openArgsDialog(step)"
              />
              <el-button
                v-else-if="editableFields(step).length"
                text
                :icon="EditPen"
                :disabled="!canEdit"
                :title="FORM_EDIT_TYPES.has(step.type)
                  ? (step.type === 'fill' ? '改目标和输入内容（换输入框就重新拾取）'
                    : '编辑这一步的配置（参数 / 元素 / 文件）')
                  : (step.type === 'click' ? '改定位 / 执行前等待' : '编辑这一步的值')"
                @click="startEdit(step)"
              />
              <el-button
                v-if="step.type === 'call'"
                text
                :icon="Unlock"
                :disabled="!canEdit"
                title="解封：把这一步还原成封装前的几步（动作定义保留）"
                @click.stop="ungroupStep(step)"
              />
              <el-button
                text
                class="step-delete-btn"
                :icon="Delete"
                :disabled="!canEdit"
                title="删除这一步"
                @click="removeStep(step.no)"
              />
            </div>
            <!-- 就地续录锚点：插在这一行下面，让人一眼看出「接下来录的东西会长在这里」。
                 用一条完整横幅而不是只给这一行上色：上色看不出「新步骤从哪开始往下长」。 -->
            <div v-if="insertAfterNo === step.no" class="insert-anchor">
              <span class="insert-anchor-dot"></span>
              <span class="insert-anchor-tip">后续录制会插入到这里</span>
              <el-button text size="small" class="insert-anchor-off" @click.stop="setInsertAnchor(null)">
                回到末尾
              </el-button>
            </div>
          </li>
          <!-- 表单卡片的落点：编辑贴在这一步下面，插入贴在锚点那一步下面。
               卡片本身只有一份（下面那个 Teleport），靠这个空 li 决定它长在哪。 -->
          <li v-if="draftSlotNo === step.no" id="draft-slot" class="draft-slot"></li>
          </template>
          <!-- 工具栏「插入」也没有落点时才落到末尾：有锚点时 openDraft 已经把它带上了。 -->
          <li v-if="draft && !draftSlotNo && draft.afterNo !== 0" id="draft-slot" class="draft-slot"></li>
        </ol>


        <!-- 本次录制落到过哪些页面。页面标签只标在「页面内操作」上，导航步骤一律不标
             （它属于全局菜单，标哪个页面都是错的），所以光看标签会以为没录到页面信息。
             这一行既是确认，也是资源文件按页面划分的依据。 -->
        <div v-if="recordedPages.length > 1" class="steps-pages">
          <span class="steps-pages-key">{{ recordedPages.length }} 个页面</span>
          <span class="steps-pages-list">{{ recordedPages.map(p => p.name).join(' · ') }}</span>
        </div>

        <!-- 后置处理：收尾动作（Test Teardown / afterEach），不在步骤列表里按顺序执行。
             放在列表末尾是因为它跑在整个流程之后；用例失败也会执行，这正是要它的原因。 -->
        <div v-if="teardown" class="teardown-card">
          <div class="td-head">
            <span class="td-tag">后置</span>
            <span class="td-name">{{ teardown.name }}</span>
            <span class="td-count">{{ teardown.steps }} 步</span>
            <span v-if="teardown.missing" class="td-warn">动作已删除</span>
            <div class="td-actions">
              <el-button v-if="teardown.params.length" text :icon="EditPen" :disabled="!canEdit"
                         title="改后置处理的参数值" @click="openTeardownArgs" />
              <el-button text :icon="Unlock" :disabled="!canEdit"
                         title="解除后置：把这几步还原到流程末尾（动作定义保留）" @click="clearTeardown" />
            </div>
          </div>
          <div v-if="teardown.params.length" class="td-args">
            <span v-for="param in teardown.params" :key="param.key" class="td-arg">
              {{ param.label || param.key }}：{{ (teardown.args || {})[param.key] || '—' }}
            </span>
          </div>
          <ol class="td-steps">
            <li v-for="(item, index) in teardown.items" :key="index">
              <span class="td-no">{{ index + 1 }}</span>
              <span class="td-text">{{ stepDescription(item) }}</span>
            </li>
          </ol>
          <p class="td-hint">用例失败也会执行；生成时写进 Test Teardown / afterEach，浏览器收尾由平台保证。</p>
        </div>

        <!-- 多选操作条：只认连续区间。中间跳过一步再合体，展开后的顺序就不是用户看到的顺序了。 -->
        <div v-if="selectMode" :class="['select-bar', { 'is-compact': compactMode }]">
          <div class="select-info">
            <span class="select-count">
              已选 {{ pickedNos.length }} 步
              <!-- 全选放在计数旁边而不是做成按钮：多选条本身已经很挤，
                   这里只是省掉「一步一步点」的力气。 -->
              <button type="button" class="select-all" @click="pickAllSteps">
                {{ allPicked ? '清空' : '全选' }}
              </button>
            </span>
            <span :class="['select-hint', { 'is-bad': pickHintBad }]">{{ pickHint }}</span>
          </div>
          <div class="select-actions">
            <el-button size="small" title="退出多选" @click="toggleSelectMode">取消</el-button>
            <el-button size="small" :disabled="!canTeardown"
                       :title="teardown ? '已经设过后置，点开改参数' : '把这几步搬去当收尾（Test Teardown）'"
                       @click="openGroupDialog('teardown')">
              {{ selectLabels.teardown }}
            </el-button>
            <!-- 手动成组：AI 分不准、或者只想把中间三行折起来时用，不依赖模型。
                 和「封装为动作」是两件事：段只折叠，不进动作库。 -->
            <el-button size="small" :disabled="!canGroup" title="把选中的连续步骤包成一段（只折叠，不封装）"
                       @click="markGroupFromPicked">{{ selectLabels.mark }}</el-button>
            <el-button size="small" type="primary" :disabled="!canGroup"
                       :title="compactMode ? '封装成可复用的动作（进动作库）' : ''"
                       @click="openGroupDialog('action')">{{ selectLabels.pack }}</el-button>
          </div>
        </div>

        <!-- 断言 / 等待 / 固定等待 模板。
             卡片只有这一份 DOM，用 Teleport 搬进列表里对应的空 li（#draft-slot）：
             编辑贴在这一步下面、插入贴在锚点下面，长列表里改哪一步就在哪一步旁边改。
             没有锚点（工具栏那三个按钮）时 #draft-slot 在列表末尾。

             key 必须是「当前落点是哪一步」：不关表单直接改另一行时，旧 li 会被删掉、
             新 li 插在别处，而 Teleport 的 to 字符串没变、Vue 不会重新解析目标——
             内容会留在已被移除的旧节点里，看起来就是「卡片凭空消失」。 -->
        <Teleport v-if="draft" :key="draftSlotNo" to="#draft-slot">
        <div :class="['draft-card', { 'is-edit': !!draft.editNo }]">
          <div class="draft-head">
            <span class="draft-accent" aria-hidden="true"></span>
            <span class="draft-title">{{ draftTitle }}</span>
            <span v-if="draft.afterNo" class="draft-anchor">插在第 {{ draft.afterNo }} 步之后</span>
            <span v-else-if="draft.afterNo === 0" class="draft-anchor">插在最前面（第 1 步之前）</span>
            <el-button text :icon="Close" @click="requestCloseDraft" />
          </div>

          <!-- 滑块 / 验证码共用这一张草稿（字段本来就都在），切 tab 只换 kind 和 intentType，
               已经拾取的位置不丢：滑块拖不动时可以当场切成验证码，不用关掉重开。
               编辑已有步骤时不显示 tab——那一步的类型是定的，改类型等于换一步。 -->
          <div
            v-if="(draft.kind === 'slider' || draft.kind === 'captcha') && !draft.editNo"
            class="cfg-seg verify-seg"
            role="tablist"
            aria-label="验证方式"
          >
            <button
              type="button"
              role="tab"
              :aria-selected="draft.kind === 'slider'"
              :class="['cfg-seg-item', { 'is-on': draft.kind === 'slider' }]"
              title="拼图缺口：视觉模型找缺口并拖动"
              @click="switchVerifyKind('slider')"
            >滑块验证</button>
            <button
              type="button"
              role="tab"
              :aria-selected="draft.kind === 'captcha'"
              :class="['cfg-seg-item', { 'is-on': draft.kind === 'captcha' }]"
              title="字符验证码：视觉模型识别后填入"
              @click="switchVerifyKind('captcha')"
            >验证码</button>
          </div>

          <!-- 固定等待没有「内容」可解析：不摆文本框和「解析」按钮，
               也去掉只有一个选项的类型下拉，一行秒数就够。 -->
          <div v-if="draft.kind === 'sleep'" class="sleep-row">
            <span class="sleep-label">等待</span>
            <el-input-number
              v-model="draft.seconds"
              :min="0.1"
              :max="MAX_SLEEP_SECONDS"
              :step="0.5"
              controls-position="right"
            />
            <span class="sleep-unit">秒</span>
            <span class="sleep-hint">不看页面状态，直接等这么久</span>
          </div>

          <!-- 等待加载：只有两个控件（等哪一档 + 最多等多久），没有自然语言可解析。
               默认 load —— 用户说的「页面加载完」就是它。 -->
          <div v-if="draft.kind === 'ready'" class="ready-body">
            <div class="cfg-seg ready-seg" role="radiogroup" aria-label="等待加载的状态">
              <button
                v-for="item in READY_STATES"
                :key="item.value"
                type="button"
                role="radio"
                :aria-checked="draft.state === item.value"
                :class="['cfg-seg-item', { 'is-on': draft.state === item.value }]"
                :title="item.note"
                @click="draft.state = item.value"
              >{{ item.label }}</button>
            </div>
            <div class="sleep-row">
              <span class="sleep-label">最多等</span>
              <el-input-number
                v-model="draft.readyTimeout"
                :min="1"
                :max="MAX_WAIT_SECONDS"
                :step="5"
                controls-position="right"
              />
              <span class="sleep-unit">秒</span>
            </div>
            <div class="ready-note">{{ readyNote }}</div>
          </div>

          <!-- 编辑态不提供「自然语言解析」：它是用来从零生成一条断言的，
               而手里这条已经有确定的类型和值，解析反而会把用户改了一半的表单再覆盖掉。 -->
          <div v-if="draft.kind === 'assert' && !draft.editNo" class="draft-nl">
            <el-input
              v-model="draft.text"
              type="textarea"
              :rows="2"
              maxlength="300"
              placeholder="描述期望结果，如：出现「登录成功」提示"
            />
            <el-button :loading="draft.parsing" :disabled="!config.model || !draft.text.trim()" @click="parseDraft">
              解析
            </el-button>
          </div>
          <div v-if="draft.kind === 'assert' && !draft.editNo" class="field-hint">
            {{ config.model ? '解析结果填入表单；插入以表单为准' : '未选模型：直接填写表单' }}
          </div>

          <div v-if="draft.parsed" class="parsed-preview">
            <div class="parsed-line">
              <span class="parsed-label">解析为</span>
              <span class="parsed-text">{{ intentDescription(draft.parsed) }}</span>
              <span :class="['parsed-tag', { dirty: formDirty }]">{{ formDirty ? '表单已修改，以表单为准' : '已填入表单' }}</span>
            </div>
          </div>

          <!-- 滑块验证：没有目标元素，只有三个参数。
               容器留空就按 canvas 尺寸自动识别，换站点也能用。 -->
          <div v-if="draft.kind === 'slider'" class="slider-body">
            <div class="slider-field">
              <span class="poll-label">验证码位置</span>
              <el-input
                v-model="draft.sliderSelector"
                placeholder="留空自动识别，或右侧拾取"
                maxlength="500"
                clearable
              />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :plain="draft.picking"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器中点选验证码图片区域' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('slider')"
              >
                {{ draft.picking ? '请在页面点击…' : '拾取' }}
              </el-button>
            </div>
            <div class="field-hint">
              拾取时点<b>图片区域</b>，无需点拖动手柄；仅一个验证码可留空。
              <template v-if="draft.picking">Esc 退出拾取</template>
            </div>
            <div v-if="draft.sliderPicked" class="field-hint">
              已拾取 · {{ draft.sliderPicked }}
            </div>
            <div class="poll-row">
              <span class="poll-label">失败重试</span>
              <el-input-number
                v-model="draft.sliderAttempts"
                :min="0"
                :max="5"
                controls-position="right"
                size="small"
              />
              <span class="poll-unit">次</span>
              <span class="poll-label" style="margin-left: 14px">超时</span>
              <el-input-number
                v-model="draft.sliderTimeout"
                :min="5"
                :max="90"
                :step="5"
                controls-position="right"
                size="small"
              />
              <span class="poll-unit">秒</span>
            </div>
            <div class="field-hint">
              整步上限：问模型、拖动、等判定、重试都算在这一个时间里，超了就停。
            </div>
            <!-- 模型单独放在这一步上：有的模型偶尔不响应，等 20 秒超时才报错，
                 为了换一次模型去改全局设置太绕。空 = 跟设置里的滑块模型。 -->
            <div class="slider-field">
              <span class="poll-label">识别模型</span>
              <el-select
                v-model="draft.sliderModel"
                size="small"
                clearable
                filterable
                placeholder="跟设置里的那个"
                style="flex:1;min-width:0"
              >
                <el-option v-for="m in visionModels" :key="m.id" :label="m.label" :value="m.id" />
              </el-select>
            </div>
            <div class="field-hint">
              只列能看图的模型。留空就用在「设置」里配的那个；换一个重跑不影响全局。
            </div>
          </div>

          <div v-if="draft.kind === 'captcha'" class="slider-body">
            <div class="slider-field">
              <span class="poll-label">验证码</span>
              <el-input
                v-model="draft.captchaSelector"
                placeholder="点右侧拾取验证码图片"
                maxlength="500"
                clearable
              />
              <el-button
                size="small"
                :type="draft.picking && draft.pickField === 'captcha' ? 'warning' : 'default'"
                :plain="draft.picking && draft.pickField === 'captcha'"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器中点选验证码图片' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('captcha')"
              >
                {{ draft.picking && draft.pickField === 'captcha' ? '请点击…' : '拾取' }}
              </el-button>
            </div>
            <div class="slider-field">
              <span class="poll-label">输入框</span>
              <el-input
                v-model="draft.captchaInputSelector"
                placeholder="留空自动查找输入框"
                maxlength="500"
                clearable
              />
              <el-button
                size="small"
                :type="draft.picking && draft.pickField === 'input' ? 'warning' : 'default'"
                :plain="draft.picking && draft.pickField === 'input'"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器中点选验证码输入框' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('input')"
              >
                {{ draft.picking && draft.pickField === 'input' ? '请点击…' : '拾取' }}
              </el-button>
            </div>
            <div class="field-hint">
              拾取时点<b>图片区域</b>，勿点整个登录框。
              <template v-if="draft.picking">Esc 退出拾取</template>
            </div>
            <div v-if="draft.captchaPicked" class="field-hint">
              已拾取 · {{ draft.captchaPicked }}
            </div>
            <div class="poll-row">
              <span class="poll-label">字符类型</span>
              <el-select v-model="draft.captchaCharset" size="small" style="width: 110px">
                <el-option label="纯数字" value="digits" />
                <el-option label="字母数字" value="alnum" />
                <el-option label="任意字符" value="any" />
              </el-select>
              <span class="poll-label" style="margin-left: 14px">位数</span>
              <el-input-number
                v-model="draft.captchaLength"
                :min="0"
                :max="12"
                controls-position="right"
                size="small"
                style="width: 92px"
              />
              <span class="poll-unit">位</span>
            </div>
            <div class="poll-row">
              <span class="poll-label">失败重试</span>
              <el-input-number
                v-model="draft.captchaAttempts"
                :min="0"
                :max="5"
                controls-position="right"
                size="small"
                style="width: 92px"
              />
              <span class="poll-unit">次</span>
              <span class="poll-label" style="margin-left: 14px">超时</span>
              <el-input-number
                v-model="draft.captchaTimeout"
                :min="5"
                :max="90"
                :step="5"
                controls-position="right"
                size="small"
                style="width: 92px"
              />
              <span class="poll-unit">秒</span>
            </div>
            <div class="field-hint">
              位数 0 为不校验；不符则刷新重试 · 识别和重试共用这一个时长 · <b>仅填码，不提交</b>
            </div>
            <div class="slider-field">
              <span class="poll-label">识别模型</span>
              <el-select
                v-model="draft.captchaModel"
                size="small"
                clearable
                filterable
                placeholder="跟设置里的那个"
                style="flex:1;min-width:0"
              >
                <el-option v-for="m in visionModels" :key="m.id" :label="m.label" :value="m.id" />
              </el-select>
            </div>
            <div class="field-hint">
              只列能看图的模型。留空就用在「设置」里配的那个。
            </div>
          </div>

          <!-- 文件操作：一个入口、两个方向。导入和下载都从「拾取一个按钮」开始，
               差别只在后面配什么期望，所以做成同一张卡里的开关，而不是两套表单。 -->
          <div v-if="draft.kind === 'upload' || draft.kind === 'download'" class="file-seg-row">
            <div class="file-seg" role="radiogroup" aria-label="文件操作方向">
              <button
                type="button"
                role="radio"
                :aria-checked="draft.kind === 'upload'"
                :class="['file-seg-item', { 'is-on': draft.kind === 'upload' }]"
                :disabled="!!draft.editNo"
                :title="draft.editNo ? '已插入的步骤不能换方向；要换请删了重加' : '把工作区里的文件塞进上传控件'"
                @click="switchFileDraft('upload')"
              >导入</button>
              <button
                type="button"
                role="radio"
                :aria-checked="draft.kind === 'download'"
                :class="['file-seg-item', { 'is-on': draft.kind === 'download' }]"
                :disabled="!!draft.editNo"
                :title="draft.editNo ? '已插入的步骤不能换方向；要换请删了重加' : '等点击后文件真正落地，再校验文件名、体积和行数'"
                @click="switchFileDraft('download')"
              >校验下载</button>
            </div>
          </div>

          <!-- 导入文件：拾取按钮 → 选本机文件（立刻传进工作区）→ 插入。
               文件不能记录本机绝对路径：换机器、进 CI 都会断，所以复制进 .assets/。 -->
          <div v-if="draft.kind === 'upload'" class="slider-body">
            <div class="slider-field">
              <span class="poll-label">目标控件</span>
              <el-input v-model="draft.target" placeholder="点右侧拾取「选择文件」按钮" readonly />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :plain="draft.picking"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器中点选上传按钮所在的区域' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('')"
              >
                {{ draft.picking ? '请在页面点击…' : '拾取' }}
              </el-button>
            </div>
            <div class="field-hint">
              拾取<b>按钮所在的区域</b>即可，不用非得点到隐藏的 input；回放会自动往里找。
              <template v-if="draft.picking">Esc 退出拾取</template>
            </div>

            <div class="slider-field">
              <span class="poll-label">导入的文件</span>
              <el-input v-model="draft.uploadName" placeholder="点右侧选择本机文件" :title="draft.uploadName" readonly />
              <el-button size="small" :loading="draft.uploading" @click="pickUploadFile()">
                {{ draft.uploading ? '上传中…' : '选择文件' }}
              </el-button>
            </div>
            <input ref="uploadInput" type="file" class="file-hidden" @change="onUploadPicked" />
            <div class="field-hint">
              <template v-if="draft.uploadAsset">已存入工作区 · {{ draft.uploadAsset.path }}</template>
              <template v-else>文件会复制进工作区 .assets/，跟用例一起提交，换机器也能跑</template>
            </div>
          </div>

          <!-- 校验下载：这一步自己不点按钮，它校验的是「上一步点完之后落下来的文件」。
               所以 target 只是用来触发那次点击，真正的断言在文件上。 -->
          <div v-if="draft.kind === 'download'" class="slider-body">
            <div class="slider-field">
              <span class="poll-label">触发按钮</span>
              <el-input v-model="draft.target" placeholder="点右侧拾取触发下载的按钮" readonly />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :plain="draft.picking"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器中点选触发下载的按钮' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('')"
              >
                {{ draft.picking ? '请在页面点击…' : '拾取' }}
              </el-button>
            </div>
            <div class="field-hint">
              拾取<b>点一下就下载</b>的那个按钮（导出 / 下载报表），不是文件名也不是列表项。
              <template v-if="draft.picking">Esc 退出拾取</template>
            </div>

            <div class="poll-row">
              <span class="poll-label">文件名</span>
              <el-input
                v-model="draft.downloadName"
                placeholder="留空 = 不限；可写 *.xlsx"
                style="width: 190px"
                @change="syncDownloadParse"
              />
            </div>
            <div class="field-hint">
              填了后缀会顺手把下面的「内容校验」切成对应的解析器
            </div>
            <div class="poll-row">
              <span class="poll-label">最小体积</span>
              <el-input-number
                v-model="draft.downloadMinKb"
                :min="0"
                :max="102400"
                :step="1"
                :precision="2"
                controls-position="right"
                size="small"
                style="width: 120px"
              />
              <span class="poll-unit">KB</span>
            </div>
            <div class="poll-row">
              <span class="poll-label">内容校验</span>
              <el-select v-model="draft.downloadParse" size="small" style="width: 120px">
                <el-option label="不校验" value="none" />
                <el-option label="Excel 行数" value="xlsx" />
                <el-option label="CSV 行数" value="csv" />
              </el-select>
            </div>
            <!-- 行数可以填固定数字，也可以引用一个已提取的变量：导出条数本身是页面上的数时，
                 写死只会在数据变多时误报。这里只做引用、不提供拾取——变量得先在工具栏
                 「提取变量」里建好，两种入口各建一套会变成两个来源。 -->
            <div v-if="draft.downloadParse !== 'none'" class="poll-row">
              <span class="poll-label">最少</span>
              <el-radio-group v-model="draft.downloadRowsUseVar" size="small">
                <el-radio-button :label="false">数字</el-radio-button>
                <el-radio-button :label="true">变量</el-radio-button>
              </el-radio-group>
              <el-input-number
                v-if="!draft.downloadRowsUseVar"
                v-model="draft.downloadRows"
                :min="0"
                :max="100000"
                controls-position="right"
                size="small"
                style="width: 100px"
              />
              <el-select
                v-else
                v-model="draft.downloadRowsVar"
                placeholder="选一个变量"
                clearable
                filterable
                size="small"
                style="width: 140px"
              >
                <el-option
                  v-for="name in captureVars"
                  :key="name"
                  :label="`变量 ${name}`"
                  :value="name"
                />
              </el-select>
              <span class="poll-unit">行</span>
            </div>
            <!-- 页面上的「共 N 条」是数据条数，导出文件里还有一行表头。不把表头补上，
                 「至少 N 行」会被表头凑数：少导一条数据（N-1 条 + 表头）照样通过。 -->
            <div v-if="draft.downloadParse !== 'none' && draft.downloadRowsUseVar" class="poll-row">
              <span class="poll-label">表头</span>
              <el-input-number
                v-model="draft.downloadHeaderRows"
                :min="0"
                :max="10"
                controls-position="right"
                size="small"
                style="width: 100px"
              />
              <span class="poll-unit">行（加在变量值上）</span>
            </div>
            <div
              v-if="draft.downloadParse !== 'none' && draft.downloadRowsUseVar && !captureVars.length"
              class="field-hint is-warn"
            >
              还没有可引用的变量：先去工具栏点「提取变量」，或把这里切回「数字」
            </div>
            <div class="poll-row">
              <span class="poll-label">超时</span>
              <el-input-number
                v-model="draft.downloadTimeout"
                :min="5"
                :max="180"
                :step="5"
                controls-position="right"
                size="small"
                style="width: 100px"
              />
              <span class="poll-unit">秒</span>
              <span class="field-hint" style="margin:0">下载慢的大文件往大调</span>
            </div>
            <div class="field-hint">
              行数含表头。加这一条是为了抓住「导出成功、但表是空的」——
              只断言文件存在的话，空表也会通过。
            </div>
          </div>

          <!-- 手动补一步点击 / 输入：产物和录制得到的步骤完全一样，
               区别只是它不会在当前页面上真的执行。元素必须拾取——
               手写选择器绕开唯一性校验，错了要到回放才暴露。 -->
          <div v-if="draft.kind === 'click' || draft.kind === 'fill'" class="capture-body">
            <div class="slider-field">
              <span class="poll-label">目标</span>
              <el-input v-model="draft.target" readonly
                        :placeholder="draft.kind === 'fill' ? '点右侧拾取，再点输入框' : '点右侧拾取，再点要点击的元素'" />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :disabled="!canInspect"
                :title="canInspect ? '在页面里点一下要操作的元素' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('')"
              >{{ draft.picking ? '请点击…' : '拾取' }}</el-button>
            </div>
            <div v-if="draft.kind === 'fill'" class="slider-field">
              <span class="poll-label">输入内容</span>
              <el-input v-model="draft.actionValue" style="grid-column: 2 / -1"
                        placeholder="要填进去的文字；留空表示回放时清空" maxlength="2000" />
            </div>
            <div class="field-hint">
              <template v-if="draft.kind === 'fill'">这一步不会真的在当前页面输入，只在回放时填。</template>
              <template v-else>回放时先等这个元素可见再点（和录制的点击一致）；这一步不会真的在当前页面点击。</template>
            </div>
          </div>

          <!-- 提取变量：把一处文字读进变量。纯读操作，停止录制后也能加。
               存的是「取第几个数字」这条规则，不是录制那天的具体值。 -->
          <div v-if="draft.kind === 'capture'" class="capture-body">
            <div class="slider-field">
              <span class="poll-label">目标</span>
              <el-input v-model="draft.target" readonly placeholder="点右侧拾取，再点要提取的那段文字" />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :disabled="!canInspect"
                :title="canInspect ? '在页面里点一下要提取的元素' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('')"
              >
                {{ draft.picking ? '请点击…' : '拾取' }}
              </el-button>
            </div>

            <template v-if="draft.captureMode === 'number'">
              <div v-if="captureNumbers.length > 1" class="capture-picks">
                <div class="capture-hint">这段文字里有 {{ captureNumbers.length }} 个数字，点一个存起来</div>
                <div class="capture-chips">
                  <button
                    v-for="(num, i) in captureNumbers"
                    :key="i"
                    type="button"
                    :class="['capture-chip', { 'is-on': draft.captureNth === i + 1 }]"
                    @click="draft.captureNth = i + 1"
                  >
                    {{ num }}<i>第 {{ i + 1 }}</i>
                  </button>
                </div>
              </div>
              <div v-else-if="captureNumbers.length === 1" class="field-hint">
                这段文字里只有 {{ captureNumbers[0] }} 一个数字，已自动选中
              </div>
              <div v-else-if="draft.target" class="field-hint is-warn">
                这段文字里没有数字，切到「整段文字」才能提取
              </div>
            </template>

            <div class="slider-field">
              <span class="poll-label">提取方式</span>
              <el-radio-group v-model="draft.captureMode" size="small">
                <el-radio-button label="number">数字</el-radio-button>
                <el-radio-button label="text">整段文字</el-radio-button>
              </el-radio-group>
            </div>
            <div class="slider-field">
              <span class="poll-label">变量名</span>
              <el-input v-model="draft.captureVar" placeholder="如 total" maxlength="24" />
            </div>
            <div class="slider-field">
              <span class="poll-label">提取前等待</span>
              <div class="wait-inline">
                <el-input-number
                  v-model="draft.captureWait"
                  :min="0"
                  :max="30"
                  :step="0.5"
                  :precision="1"
                  size="small"
                  controls-position="right"
                />
                <span class="field-suffix">秒</span>
              </div>
            </div>
            <div class="field-hint">
              页面刷新后数据经常慢一拍，元素在、内容还是旧的。先等这几秒再读，
              避免提取到上一轮的数值。0 表示不等。
            </div>
            <div class="field-hint">
              回放时现取，不写死当天的值；后面的断言用这个名字引用它
              <template v-if="draft.editNo">。改名会同时改掉引用它的两值比较</template>
            </div>
          </div>

          <el-divider v-if="draft.kind === 'assert'" content-position="left">断言内容（可修改）</el-divider>
          <div v-if="draft.kind === 'assert'" class="form-grid">
            <el-select v-model="draft.intentType" placeholder="意图类型">
              <el-option
                v-for="type in draftTypes"
                :key="type"
                :label="intentLabel(type)"
                :value="type"
              />
            </el-select>

            <!-- 目标元素只能现场拾取。以前这里还有个「已录元素」下拉，看着方便，
                 但断言要成立，那个元素此刻就必须在页面上——选一条旧别名并不会让它重新出现。
                 拾取时还会当场数一遍候选和唯一性，比复用旧定位更可信，所以列表整个去掉了。
                 两值比较的右值另有位置（在下面那张卡里选变量或拾取元素）。 -->
            <div v-if="showTargetPicker" class="slider-field">
              <span class="poll-label">目标</span>
              <el-input :model-value="draft.target || ''" readonly placeholder="点右侧拾取，再点页面上的元素" />
              <el-button
                size="small"
                :type="draft.picking ? 'warning' : 'default'"
                :plain="draft.picking"
                :disabled="!canInspect"
                :title="canInspect ? '在浏览器里点一下要断言的元素' : '浏览器已关闭，无法再拾取'"
                @click="pickForDraft()"
              >{{ draft.picking ? '请点击…' : '拾取' }}</el-button>
            </div>
            <div v-if="showTargetPicker && !draft.target && !canInspect" class="field-hint is-warn">
              浏览器已关闭，拾不到元素了。要加带元素的断言，得重新开始一次录制；
              不需要元素的可以先加：地址包含、整页文字（含/不含）、两值比较。
            </div>
            <!-- 值跟上面那行同一套列：目标行的标签列已经占掉 68px，
                 值输入框如果还是通栏，两行的左缘就会差一截。 -->
            <div v-if="needsValue(draft.intentType)" class="slider-field">
              <span class="poll-label">{{ valueLabel(draft.intentType) }}</span>
              <el-input
                v-model="draft.value"
                placeholder="文字或值"
                maxlength="500"
              />
              <el-button
                v-if="canPickPageText"
                size="small"
                :type="draft.picking && draft.pickField === 'page_text' ? 'warning' : 'default'"
                :plain="draft.picking && draft.pickField === 'page_text'"
                :disabled="!canInspect"
                :title="canInspect ? '在页面里点一下要断言的文字，自动填入输入框' : '浏览器已关闭，无法拾取页面文字'"
                @click="pickForDraft('page_text')"
              >{{ draft.picking && draft.pickField === 'page_text' ? '请点击…' : '拾取' }}</el-button>
            </div>
          </div>
          <div v-if="canPickPageText" class="field-hint">
            <template v-if="draft.picking && draft.pickField === 'page_text'">请在页面里点一下要断言的文字，Esc 退出拾取</template>
            <template v-else>点「拾取」后直接在页面上点那段文字，会自动填进输入框</template>
          </div>

          <!-- 两值比较：两侧都可以是「变量」或「页面元素 + 取第几个数字」。
               元素那一路插入时会自动补两条提取步骤，所以不用先去工具栏建变量——
               只比一次的时候，变量是纯中间物，让用户为它跑两遍表单等于把一件事拆成三遍。 -->
          <div v-if="draft.kind === 'assert' && draft.intentType === 'values_match'" class="match-body">
            <div class="slider-field">
              <span class="poll-label">左值</span>
              <el-radio-group v-model="draft.matchLeftMode" size="small" style="justify-self: start">
                <el-radio-button label="var">变量</el-radio-button>
                <el-radio-button label="element">页面元素</el-radio-button>
              </el-radio-group>
            </div>
            <div v-if="draft.matchLeftMode === 'var'" class="slider-field">
              <span class="poll-label"></span>
              <el-select v-model="draft.matchLeft" placeholder="选一个变量" clearable filterable>
                <el-option
                  v-for="name in captureVars"
                  :key="name"
                  :label="`变量 ${name}`"
                  :value="name"
                />
              </el-select>
            </div>
            <template v-else>
              <div class="slider-field">
                <span class="poll-label"></span>
                <el-input :model-value="draft.matchLeftTarget || ''" readonly placeholder="点右侧拾取，再点左边那个元素" />
                <el-button
                  size="small"
                  :type="draft.picking && draft.pickField === 'match_left' ? 'warning' : 'default'"
                  :plain="draft.picking && draft.pickField === 'match_left'"
                  :disabled="!canInspect"
                  :title="canInspect ? '在浏览器里点一下左边的元素' : '浏览器已关闭，无法再拾取'"
                  @click="pickForDraft('match_left')"
                >{{ draft.picking && draft.pickField === 'match_left' ? '请点击…' : '拾取' }}</el-button>
              </div>
              <div v-if="matchLeftNumbers.length > 1" class="capture-picks">
                <div class="capture-hint">这段文字里有 {{ matchLeftNumbers.length }} 个数字，点一个来比</div>
                <div class="capture-chips">
                  <button
                    v-for="(num, i) in matchLeftNumbers"
                    :key="i"
                    type="button"
                    :class="['capture-chip', { 'is-on': draft.matchLeftPick.mode === 'number' && draft.matchLeftPick.nth === i + 1 }]"
                    @click="draft.matchLeftPick = { mode: 'number', nth: i + 1 }"
                  >
                    {{ num }}<i>第 {{ i + 1 }}</i>
                  </button>
                </div>
              </div>
              <div v-else-if="draft.matchLeftTarget && draft.matchLeftPick.mode === 'number' && !matchLeftNumbers.length" class="field-hint is-warn">
                这段文字里没有数字。换一个元素，或先用「提取变量」按整段文字取
              </div>
              <div v-else-if="draft.matchLeftPick.mode === 'text'" class="field-hint">
                按整段文字比较（旧写法）
              </div>
            </template>
            <div class="slider-field">
              <span class="poll-label">关系</span>
              <el-radio-group v-model="draft.matchOp" size="small">
                <el-radio-button label="equal">相等</el-radio-button>
                <el-radio-button label="not_equal">不相等</el-radio-button>
              </el-radio-group>
            </div>
            <div class="slider-field">
              <span class="poll-label">比法</span>
              <el-select v-model="draft.matchCompare" size="small" style="width: 168px">
                <el-option label="自动" value="auto" />
                <el-option label="按文本" value="text" />
                <el-option label="按数字" value="number" />
              </el-select>
            </div>
            <div class="field-hint">
              自动：两边都能当数字就按数字比，否则按文本全等。编号带前导零（0012 和 12）选「按文本」。
            </div>

            <!-- 右值三种来源。默认「变量」：拿两个提取值互相比是最常见的用法；
                 元素那一路要先拾取；常量那一路是「拿一个固定值去比」，比如
                 「吞吐量不等于 0」——为这个 0 单独建一条提取步骤没有意义。 -->
            <div class="slider-field">
              <span class="poll-label">右值</span>
              <el-radio-group v-model="draft.matchRightMode" size="small" style="justify-self: start">
                <el-radio-button label="var">变量</el-radio-button>
                <el-radio-button label="const">常量</el-radio-button>
                <el-radio-button label="element">页面元素</el-radio-button>
              </el-radio-group>
            </div>
            <template v-if="draft.matchRightMode === 'var'">
              <div class="slider-field">
                <span class="poll-label"></span>
                <el-select v-model="draft.matchRight" placeholder="选另一个变量" clearable filterable>
                  <el-option
                    v-for="name in rightVarOptions"
                    :key="name"
                    :label="`变量 ${name}`"
                    :value="name"
                  />
                </el-select>
              </div>
              <div v-if="!rightVarOptions.length" class="field-hint is-warn">
                除左值外没有别的变量可选。再提取一处，或把右值切到「常量」「页面元素」
              </div>
            </template>
            <template v-else-if="draft.matchRightMode === 'const'">
              <div class="slider-field">
                <span class="poll-label"></span>
                <el-input
                  v-model="draft.matchRightConst"
                  placeholder="0"
                  clearable
                  maxlength="200"
                />
              </div>
              <div class="field-hint">
                手写的固定值，直接拿它去比，不在页面上找元素；数字会自动按数值比（0 等于 0.0）
              </div>
            </template>
            <template v-else>
              <div class="slider-field">
                <span class="poll-label">右边</span>
                <el-input :model-value="draft.target || ''" readonly placeholder="点右侧拾取，再点页面上的元素" />
                <el-button
                  size="small"
                  :type="draft.picking && draft.pickField === 'match_right' ? 'warning' : 'default'"
                  :plain="draft.picking && draft.pickField === 'match_right'"
                  :disabled="!canInspect"
                  :title="canInspect ? '在浏览器里点一下右边那个元素' : '浏览器已关闭，无法再拾取'"
                  @click="pickForDraft('match_right')"
                >{{ draft.picking && draft.pickField === 'match_right' ? '请点击…' : '拾取' }}</el-button>
              </div>
              <div v-if="matchRightNumbers.length > 1" class="capture-picks">
                <div class="capture-hint">这段文字里有 {{ matchRightNumbers.length }} 个数字，点一个来比</div>
                <div class="capture-chips">
                  <button
                    v-for="(num, i) in matchRightNumbers"
                    :key="i"
                    type="button"
                    :class="['capture-chip', { 'is-on': draft.matchRightPick.mode === 'number' && draft.matchRightPick.nth === i + 1 }]"
                    @click="draft.matchRightPick = { mode: 'number', nth: i + 1 }"
                  >
                    {{ num }}<i>第 {{ i + 1 }}</i>
                  </button>
                </div>
              </div>
              <div v-else-if="draft.target && draft.matchRightPick.mode === 'number' && !matchRightNumbers.length" class="field-hint is-warn">
                这段文字里没有数字。换一个元素，或先用「提取变量」按整段文字取
              </div>
              <div v-else-if="draft.matchRightPick.mode === 'text'" class="field-hint">
                按整段文字比较（旧写法）
              </div>
              <div v-if="!canInspect && !draft.target" class="field-hint is-warn">
                浏览器已关闭，拾不到元素了。这条只能改成「变量」，或重新开一次录制
              </div>
            </template>

            <div v-if="!captureVars.length && (draft.matchLeftMode === 'var' || draft.matchRightMode === 'var')" class="field-hint is-warn">
              还没有提取变量的步骤。把那一侧切到「常量」直接写值、「页面元素」直接拾取，或先去工具栏点「提取变量」
            </div>
            <div v-else class="field-hint">
              <template v-if="draft.matchLeftMode === 'element' || draft.matchRightMode === 'element'">
                元素那一侧插入时会自动补一条「提取变量」（变量名取 cmp_1 / cmp_2，插入后能改）
              </template>
              <template v-else>
                两个变量都在回放时现取；想直接拾两处来比，把对应一侧切到「页面元素」
              </template>
            </div>
          </div>

          <!-- 表格行断言：同一行里多列同时成立。拾取只是「认表」——点表格里任意一格，
               后端把表头读回来；条件按表头选列，生成后运行时也按表头找列，
               页面加一列 / 调一下顺序都还对得上。 -->
          <div v-if="draft.kind === 'assert' && draft.intentType === 'row_match'" class="row-assert">
            <div class="slider-field">
              <span class="poll-label">表格</span>
              <el-input
                :model-value="draft.tableTarget || ''"
                readonly
                placeholder="点「拾取」，再点表格里任意一格"
              />
              <el-button
                size="small"
                :type="draft.picking && draft.pickField === 'table' ? 'warning' : 'default'"
                :disabled="!canInspect"
                :title="canInspect ? '在页面里点表格中的任意一格，用来认出这张表' : '浏览器已关闭，无法拾取'"
                @click="pickForDraft('table')"
              >
                {{ draft.picking && draft.pickField === 'table' ? '请点击…' : '拾取' }}
              </el-button>
            </div>
            <div v-if="draft.tableLoading" class="field-hint">正在读取表头…</div>
            <div v-else-if="draft.tableError" class="row-assert-error">{{ draft.tableError }}</div>
            <template v-else-if="draft.table">
              <div class="field-hint">
                <template v-if="draft.table.row_count != null">{{ draft.table.row_count }} 行 · </template>表头：{{ tableHeaderNames }}
                <template v-if="!draft.table.has_header">（这张表没有表头，条件按列序号匹配）</template>
              </div>
              <div class="poll-row">
                <span class="poll-label">行范围</span>
                <el-radio-group v-model="draft.rowScope" size="small">
                  <el-radio-button
                    v-for="item in ROW_SCOPES"
                    :key="item.value"
                    :label="item.value"
                  >
                    {{ item.label }}
                  </el-radio-button>
                </el-radio-group>
                <!-- 自定义行号窗口：写 2 就只认第 2 行，写 2-5 就是第 2~5 行。
                     行号按表格里看到的数（从 1 开始），排序/筛选一变就对不上了。 -->
                <el-input
                  v-if="draft.rowScope === 'custom'"
                  v-model="draft.rowScopeRows"
                  size="small"
                  class="row-scope-input"
                  placeholder="如 2 或 2-5"
                  maxlength="12"
                  title="表格里的第几行（从 1 数）；2-5 表示第 2 到第 5 行"
                />
              </div>
              <div v-for="(col, index) in draft.columns" :key="col.key" class="row-cond">
                <div class="row-cond-line">
                  <el-select
                    v-model="col.header"
                    size="small"
                    class="row-cond-col"
                    @change="syncRowColumnIndex(col)"
                  >
                    <el-option
                      v-for="h in draft.table.headers"
                      :key="h.name + h.index"
                      :label="h.name"
                      :value="h.name"
                    />
                  </el-select>
                  <el-select v-model="col.op" size="small" class="row-cond-op" @change="onRowColumnOpChange(col)">
                    <el-option label="文本" value="text" />
                    <el-option label="时间" value="time" />
                  </el-select>
                  <template v-if="col.op !== 'time'">
                    <el-input
                      v-model="col.value"
                      size="small"
                      placeholder="期望值，可用 * 通配"
                      maxlength="200"
                    />
                    <el-button
                      size="small"
                      :type="draft.picking && draft.pickField === 'row_text' && draft.rowPickKey === col.key ? 'warning' : 'default'"
                      :plain="draft.picking && draft.pickField === 'row_text' && draft.rowPickKey === col.key"
                      :disabled="!canInspect"
                      :title="canInspect ? '在页面里点一下要断言的文字，自动填入这一列的期望值' : '浏览器已关闭，无法拾取页面文字'"
                      @click="pickForDraft('row_text', col.key)"
                    >{{ draft.picking && draft.pickField === 'row_text' && draft.rowPickKey === col.key ? '请点击…' : '拾取' }}</el-button>
                  </template>
                  <el-button
                    text
                    :icon="Delete"
                    :disabled="draft.columns.length <= 1"
                    title="删掉这一列条件"
                    @click="removeRowColumn(index)"
                  />
                </div>
                <!-- 时间列不填录制值：按回放时的当前时间判断（最近 N 分钟 / 今天 / 格式正确）。
                     日志表最新一条在首行时配合「行范围：首行」使用。 -->
                <div v-if="col.op === 'time'" class="row-time">
                  <el-select v-model="col.time.mode" size="small" class="row-time-mode">
                    <el-option v-for="m in TIME_MODES" :key="m.value" :label="m.label" :value="m.value" />
                  </el-select>
                  <el-select
                    v-model="col.time.format"
                    size="small"
                    class="row-time-format"
                    filterable
                    allow-create
                    default-first-option
                    title="单元格里的时间格式；可直接输入 YYYY/MM/DD/HH/mm/ss 的组合"
                  >
                    <el-option v-for="f in TIME_FORMATS" :key="f" :label="f" :value="f" />
                  </el-select>
                  <template v-if="col.time.mode === 'recent'">
                    <span class="row-time-label">最近</span>
                    <el-input v-model="col.time.minutes" size="small" class="row-time-num" maxlength="4" />
                    <span class="row-time-label">分钟 · 容差</span>
                    <el-input v-model="col.time.tolerance" size="small" class="row-time-num" maxlength="4" />
                    <span class="row-time-label">秒</span>
                  </template>
                  <el-select
                    v-model="col.time.timezone"
                    size="small"
                    class="row-time-tz"
                    filterable
                    allow-create
                    default-first-option
                    title="默认按运行机器的本地时区；被测系统显示 UTC 或其他时区时在这里选/填偏移"
                  >
                    <el-option v-for="tz in TIME_TIMEZONES" :key="tz.value" :label="tz.label" :value="tz.value" />
                  </el-select>
                </div>
              </div>
              <el-button
                size="small"
                :icon="Plus"
                :disabled="rowColumnsFull"
                :title="rowColumnsFull ? '这张表的每一列都已经有条件了' : ''"
                @click="addRowColumn"
              >加一列条件</el-button>
              <div class="field-hint">
                同一行里这些条件要同时成立。文本值默认按「包含」比，写 <code>*</code> 或 <code>?</code> 按通配——
                文件名带时间戳时用 <code>RF4039_REF_*</code>。时间列（如操作时间）把匹配方式选成「时间」，
                回放时按当前时间判断，不要把录制那一刻的时间戳填进去；日志表最新一条在第一行时，行范围选「首行」。
              </div>
              <div class="field-hint">
                <template v-if="draft.picking && draft.pickField === 'row_text'">请在页面里点一下要断言的文字，Esc 退出拾取</template>
                <template v-else>点某列右侧的「拾取」，再点页面上的文字（如表格单元格），会自动填入该列期望值</template>
              </div>
            </template>
            <div v-else class="field-hint">
              还不知道是哪张表：先点右侧「拾取」，在页面里点表格中的任意一格。
            </div>
          </div>

          <!-- 高级：把「等待」收进断言。断言与等待本来就只差「容不容忍此刻还没成立」，
               所以不再单开一个按钮，默认不勾就是立即判定，勾上才变成轮询。 -->
          <div
            v-if="draft.kind === 'assert'"
            :class="['advanced-box', { 'is-open': draft.pollOpen, 'is-on': draft.allowWait }]"
          >
            <div class="advanced-head" @click="draft.pollOpen = !draft.pollOpen">
              <span :class="['advanced-caret', { 'is-open': draft.pollOpen }]"></span>
              <span class="advanced-title">等到成立</span>
              <span class="advanced-summary">{{ pollSummary }}</span>
              <el-tooltip placement="top-end" effect="dark" :show-after="200">
                <template #content>
                  <div class="advanced-tip">
                    勾上后，条件暂时不成立不算失败，会一直等到「最多」的秒数用尽才报错。
                    <br>被测页面自己会更新时（前端轮询接口）不要勾刷新，越刷越等不到；
                    设备重启、后台任务这类「页面不会自己变」的场景才需要刷。
                  </div>
                </template>
                <span class="advanced-help" @click.stop>?</span>
              </el-tooltip>
            </div>
            <div v-if="draft.pollOpen" class="advanced-body">
              <div class="poll-row">
                <el-checkbox v-model="draft.allowWait">允许等待</el-checkbox>
                <template v-if="draft.allowWait">
                  <span class="poll-label">最多</span>
                  <el-input-number
                    v-model="draft.timeout"
                    :min="1"
                    :max="MAX_WAIT_SECONDS"
                    :step="5"
                    controls-position="right"
                    size="small"
                  />
                  <span class="poll-unit">秒</span>
                </template>
              </div>
              <div v-if="draft.allowWait" class="poll-row">
                <el-checkbox v-model="draft.reload">期间刷新页面</el-checkbox>
                <template v-if="draft.reload">
                  <span class="poll-label">每</span>
                  <el-input-number
                    v-model="draft.interval"
                    :min="1"
                    :max="MAX_POLL_INTERVAL"
                    :step="1"
                    controls-position="right"
                    size="small"
                  />
                  <span class="poll-unit">秒刷一次</span>
                </template>
              </div>
            </div>
          </div>

          <!-- 插入前验证：只回答「此刻成不成立」，口径必须写清楚，否则会被当成回放结论 -->
          <div v-if="draft.verify" :class="['verify-box', verifyTone]">
            <div class="verify-head">
              <span class="verify-dot"></span>
              <span class="verify-title">{{ verifyTitle }}</span>
              <code v-if="draft.verify.locator" class="verify-loc" :title="draft.verify.locator">{{ draft.verify.locator }}</code>
              <button type="button" class="verify-close" title="关闭这条结果" @click="draft.verify = null">×</button>
            </div>
            <div class="verify-row">
              <span class="verify-key">期望</span>
              <span class="verify-val">{{ draft.verify.expected ?? '—' }}</span>
            </div>
            <div class="verify-row">
              <span class="verify-key">实际</span>
              <span class="verify-val">{{ draft.verify.actual ?? '—' }}</span>
            </div>
            <div v-if="draft.verify.detail" class="verify-detail">{{ draft.verify.detail }}</div>
            <div class="verify-note">{{ verifyNote }}</div>
          </div>

          <div class="draft-actions">
            <!-- 编辑已有步骤时最容易误解的一点：改的是录制数据，已经生成出去的脚本不会自己变。
                 放在按钮同一行，不额外占一行，也不和标题抢位置。 -->
            <span v-if="draft.editNo" class="draft-actions-hint">
              改的是录制配置，需重新生成脚本才会写进产物
            </span>
            <el-button
              v-if="draft.kind === 'assert'"
              :loading="draft.verifying"
              :disabled="!canInspect"
              :title="canInspect ? '在当前页面验证这条断言' : '浏览器已关闭，无法再看当前页面'"
              @click="verifyDraft"
            >
              验证当前页面
            </el-button>
            <el-button v-if="draft.editNo" @click="requestCloseDraft">取消</el-button>
            <el-button type="primary" :loading="draft.inserting" @click="insertFromForm">{{ insertLabel }}</el-button>
          </div>
        </div>
        </Teleport>
      </el-card>

      <!-- 收尾：面板模式下录制中就藏起来，停止或暂停后再出现（录制中空间留给步骤；
           暂停时步骤不再增长，正好可以回放；生成任务书则收掉面板回主配置页做）。 -->
      <aside v-if="session && (!compactMode || isStopped || paused)" :class="['side-rail', { 'is-line': compactMode }]">
        <!-- 面板模式：这一块压成一行——左边状态、右边两颗按钮，标题和说明都不占位置。
             它下面就是步骤区，留 260px 给三行字等于让人看不清步骤（用户实测反馈）。 -->
        <div :class="['rail-head', { 'is-line': compactMode }]">
          <template v-if="compactMode">
            <span class="rail-line-state">
              <span :class="['check-dot', blockers.length ? '' : 'ok']"></span>
              {{ paused ? '暂停中' : (isStopped ? '已停止' : '录制中') }} · <b>{{ steps.length }}</b> 步
              <span v-if="blockers.length" class="rail-line-warn">{{ blockers.length }} 处待确认</span>
            </span>
            <span class="rail-line-acts">
              <el-button size="small" :disabled="!canReplay"
                         :title="canReplay ? '打开独立回放窗口' : '先暂停录制'"
                         @click="openDebugReplay">调试回放</el-button>
              <el-button v-if="planState" size="small" type="primary" @click="openPlanSheet">打开任务书</el-button>
              <!-- 面板窗口只有 420–600 宽，任务书正文在这儿读不开：这颗按钮不再就地规划，
                   而是按「停止录制」的方式关掉面板与录制浏览器，回主配置页再生成。
                   生成仍然只有主窗口那一个入口，不在两个窗口各跑一遍。 -->
              <el-button v-else-if="panelMode" size="small" type="primary" :loading="stopping"
                         :disabled="!canPlan"
                         :title="canPlan ? '停止录制并关闭面板，回 AutoCase 主窗口点「生成任务书」' : (generating ? '正在生成，请等主窗口完成' : (generateBlockReason || '暂不可生成'))"
                         @click="goGenerateInConfig">去生成任务书</el-button>
              <el-button v-else size="small" type="primary" :loading="generating"
                         :disabled="!canPlan" @click="startPlan">生成任务书</el-button>
            </span>
          </template>
          <template v-else>
            <span class="card-title">准备与生成</span>
            <span class="rail-steps">{{ steps.length }} 步</span>
          </template>
        </div>

        <div class="rail-scroll">
          <!-- 面板里状态已经在上面那一行了，这行是给主窗口右侧栏用的 -->
          <div v-if="compactMode && isStopped" class="rail-check-line">
            <button type="button" class="rail-check-toggle" @click="checksOpen = !checksOpen">
              <span :class="['check-dot', blockers.length ? '' : 'ok']"></span>
              <span class="rail-check-text">{{ checksSummary }}</span>
              <span class="rail-check-act">{{ checksOpen ? '收起' : '检查项' }}</span>
            </button>
          </div>

        <!-- 配置收进抽屉后，栏里留三条最常核对的：从哪开始、按什么框架、写到哪。
             点一下就地打开抽屉，不用回页头找按钮。 -->
        <button type="button" class="rail-brief" title="打开配置" @click="configOpen = true">
          <span class="rb-row">
            <span class="rb-k">起始地址</span>
            <span class="rb-v rb-mono" :class="{ 'is-empty': !(config.baseUrl || '').trim() }">{{ (config.baseUrl || '').trim() || '未填写' }}</span>
          </span>
          <span class="rb-row">
            <span class="rb-k">生成框架</span>
            <span class="rb-v">{{ frameworkShort(config.framework) }}</span>
          </span>
          <span class="rb-row">
            <span class="rb-k">目标文件</span>
            <span class="rb-v rb-mono" :class="{ 'is-empty': !(config.targetPath || '').trim() }">{{ (config.targetPath || '').trim() || '由任务书决定' }}</span>
          </span>
          <span class="rb-edit">改</span>
        </button>

        <div v-if="isStopped" v-show="!compactMode || checksOpen" class="checklist">
          <div :class="['check', { ok: steps.length > 0 }]">
            <span class="check-dot"></span>已录制 {{ steps.length }} 步
          </div>
          <div :class="['check', { ok: isStopped }]">
            <span class="check-dot"></span>录制已停止
          </div>
          <div :class="['check', { ok: !blockers.length, warn: blockers.length > 0 }]">
            <span class="check-dot"></span>
            <span class="check-text">
              {{ blockers.length
                ? (browserOpen
                    ? `第 ${blockers.join('、')} 步定位待确认，选定后可生成`
                    : `第 ${blockers.join('、')} 步定位待确认 · 浏览器已关闭，按录制时定位生成`)
                : (pageGoneCount ? '当前页面步骤均有唯一定位' : '所有步骤均有唯一定位') }}
            </span>
            <!-- 页面跑掉的步骤当场框不出来，停在这里还能一条条回去看；
                 浏览器已经关了就没有「回去看」这回事，按钮不出现。 -->
            <el-button v-if="reviewCount && browserOpen" text size="small" class="check-action" @click="startLocReview">
              {{ reviewCount }} 步待确认 · 逐条确认
            </el-button>
          </div>
          <div v-if="pageGoneCount" class="check warn">
            <span class="check-dot"></span>{{ pageGoneCount }} 步页面已翻走 · 按录制定位生成，回放确认
          </div>
          <div v-if="fragileCount" class="check warn">
            <span class="check-dot"></span>{{ fragileCount }} 步为结构定位 · 改版可能失效
          </div>
          <div v-if="suspectCount" class="check warn">
            <span class="check-dot"></span>{{ suspectCount }} 步定位指向其他元素 · 需重新框选
          </div>
          <div :class="['check', { ok: !!config.workspace && !!config.model }]">
            <span class="check-dot"></span>
            <span class="check-text">
              工作区、模型已填写<span v-if="!config.targetPath.trim()"> · 目标文件由任务书决定</span>
            </span>
          </div>
        </div>
        <!-- 没停录制时把 4 行检查压成一行，别占掉半屏；面板里连这一行也省了 -->
        <div v-else v-show="!compactMode" class="gen-compact">
          {{ paused ? '暂停中' : '录制中' }} · 已录 <b>{{ steps.length }}</b> 步 ·
          {{ paused ? '可直接生成任务书' : '停止后可生成' }}
          <span v-if="blockers.length" class="gen-compact-bad">· {{ blockers.length }} 处定位待确认</span>
        </div>

        <div v-if="shownError" class="gen-error">
          <div class="gen-error-title">{{ shownError.message }}</div>
          <ul v-if="shownError.details && shownError.details.length" class="gen-error-list">
            <li v-for="(item, idx) in shownError.details" :key="idx">{{ detailText(item) }}</li>
          </ul>
        </div>

        <div v-if="shownResult" class="gen-result">
          <div class="gen-result-title">已写入 {{ shownResult.path }}</div>
          <div class="field-hint">
            {{ shownResult.validated ? '校验通过' : '未校验' }}
            <template v-if="shownResult.run && shownResult.run.ran">
              · {{ shownResult.run.ok ? `${shownResult.run.total || 1} 个用例通过` : '用例未通过' }}
              <template v-if="shownResult.run.ok && shownResult.run.duration_ms">
                · {{ (shownResult.run.duration_ms / 1000).toFixed(1) }}s
              </template>
            </template>
            <template v-else-if="shownResult.run"> · 未执行</template>
            · 框架 {{ frameworkName(shownResult.framework) }}
          </div>
          <div v-if="shownResult.run && !shownResult.run.ok" class="gen-degraded">
            <div class="gen-degraded-title">
              {{ shownResult.run.ran ? '类型检查通过，用例未通过' : `未执行验证：${shownResult.run.reason || '未知原因'}` }}
            </div>
            <ul v-if="shownResult.run.errors && shownResult.run.errors.length">
              <li v-for="(item, idx) in shownResult.run.errors" :key="idx">{{ item }}</li>
            </ul>
            <div v-if="shownResult.run.note" class="field-hint">{{ shownResult.run.note }}</div>
            <pre v-if="!shownResult.run.ran && shownResult.run.tail" class="gen-run-tail">{{ shownResult.run.tail }}</pre>
            <div class="field-hint">文件已保留，可修改或撤销</div>
          </div>
          <div v-if="shownResult.degraded && shownResult.degraded.length" class="gen-degraded">
            <div class="gen-degraded-title">{{ shownResult.degraded.length }} 步使用了降级定位，请回放确认</div>
            <ul>
              <li v-for="item in shownResult.degraded" :key="item.no">
                第 {{ item.no }} 步「{{ item.alias }}」：匹配 {{ item.matches }} 个，取第 {{ (item.nth ?? 0) + 1 }} 个
              </li>
            </ul>
          </div>
          <!-- 接口步骤的请求头带凭据：脚本里就是明文。生成时不改它（改了必然 401），
               但要在用户分享之前说清楚，而不是等他发出去才发现。 -->
          <div v-if="shownResult.warnings && shownResult.warnings.length" class="gen-degraded">
            <div class="gen-degraded-title">分享前先处理接口里的明文凭据</div>
            <ul>
              <li v-for="(text, index) in shownResult.warnings" :key="index">{{ text }}</li>
            </ul>
          </div>
          <!-- 平台自己写的辅助库：不在任务书里，但不列出来用户只看到 .robot，
               目录里却多出 .autocase/，账对不上。 -->
          <!-- 定位资源单独一块：它是「改版只改一处」的载体，和工具库不是一回事。 -->
          <div v-if="locatorFiles.length" class="gen-platform-files">
            <div class="gen-platform-title">
              定位变量写入了 {{ locatorFiles.length }} 个资源文件
            </div>
            <ul>
              <li v-for="item in locatorFiles" :key="item.path">
                <code>{{ item.path }}</code>
                <span class="gen-file-state">{{ platformStateName(item.state) }}</span>
              </li>
            </ul>
            <div class="field-hint">
              同目录用例共用一份；以后页面改版只改这里，脚本正文不用动
            </div>
          </div>
          <div v-if="utilFiles.length" class="gen-platform-files">
            <div class="gen-platform-title">
              平台另外写入了 {{ utilFiles.length }} 个辅助文件（所有用例共用）
            </div>
            <ul>
              <li v-for="item in utilFiles" :key="item.path">
                <code>{{ item.path }}</code>
                <span class="gen-file-state">{{ platformStateName(item.state) }}</span>
                <span v-if="item.note" class="gen-file-note">{{ item.note }}</span>
              </li>
            </ul>
            <div class="field-hint">内容没变就直接复用，不会重复写</div>
          </div>
          <!-- 写手没有全部走变量时的提醒：脚本还能跑，但失去了「改版改一处」的意义。 -->
          <div v-if="shownResult.locator && shownResult.locator.bare && shownResult.locator.bare.length" class="gen-degraded">
            <div class="gen-degraded-title">
              正文里还有 {{ shownResult.locator.bare.length }} 条定位直接写死了，没走变量
            </div>
            <ul class="gen-outside-list">
              <li v-for="item in shownResult.locator.bare" :key="item"><code>{{ item }}</code></li>
            </ul>
            <div class="field-hint">这些位置改版时要逐个改；其余步骤已用变量</div>
          </div>
          <div v-if="shownResult.outside && shownResult.outside.length" class="gen-degraded">
            <div class="gen-degraded-title">
              目标文件以外还有 {{ shownResult.outside.length }} 个文件被改动（已保留，可逐个还原）
            </div>
            <ul class="gen-outside-list">
              <li v-for="item in shownResult.outside" :key="item">
                <code>{{ item }}</code>
                <el-button
                  text
                  size="small"
                  :loading="reverting === item"
                  :disabled="!shownResult.backup_id || !!reverting"
                  @click="revertOutside([item])"
                >还原</el-button>
              </li>
            </ul>
            <div class="field-hint">
              helper / fixture 建议保留；还原即恢复改动前内容
            </div>
            <div class="gen-outside-actions">
              <el-button
                size="small"
                :loading="reverting === '__all__'"
                :disabled="!shownResult.backup_id || !!reverting"
                @click="revertOutside(shownResult.outside)"
              >全部还原</el-button>
              <span v-if="!shownResult.backup_id" class="field-hint">无可还原备份</span>
            </div>
          </div>
          <div class="gen-result-actions">
            <el-button size="small" :icon="Download" :loading="exportingPackage"
                       :disabled="!shownResult.generation_id" @click="exportGenerationPackage(shownResult)">
              导出生成包
            </el-button>
            <el-button size="small" type="primary" plain @click="$router.push({ path: '/recording/records', query: { id: shownResult.generation_id } })">
              查看生成记录
            </el-button>
            <!-- 弹窗关掉之后这里仍是唯一出口：生成完最自然的下一步就是真跑一遍。 -->
            <el-button size="small" type="primary" @click="goTestRun">去执行测试</el-button>
            <span class="field-hint">预览内容 · 提交 Git · 撤销写入</span>
          </div>
        </div>

        </div>

        <!-- 面板里这一栏大多数时候是空的（按钮都上移了）：没有回放明细、也不在生成中，
             就整块不渲染，别留一段空白 padding 把步骤区往下推。 -->
        <div v-if="!compactMode || generating || replayResult" class="rail-foot">
        <!-- 回放校验：跑的是内存里的录制 IR，不是生成的脚本，所以暂停或停止后就能跑，
             不需要先经过「生成」。按钮放在这里，不要再塞回生成结果卡片里。 -->
        <div v-if="steps.length" class="replay-block">
          <!-- 面板里回放按钮已经挪到上面那一行，这里只留回放结果的明细 -->
          <div v-if="!compactMode" class="replay-row">
            <el-button size="small" type="primary" :disabled="!canReplay"
                       :title="canReplay ? '打开独立回放窗口' : '先暂停录制'"
                       @click="openDebugReplay">调试回放</el-button>
            <!-- 「快速校验」入口已下线（反馈是根本用不上，只留调试回放）。
                 只隐藏 UI，后端一行没动：/automation/recording/replay 接口和
                 replay.replay_checked 都保留着（7 个测试文件仍在覆盖它），
                 要恢复就把下面这行取消注释。 -->
            <!-- <el-button size="small" :loading="replaying" @click="runReplay">快速校验</el-button> -->
            <span class="field-hint">
              {{ !canReplay ? '录制中 · 先暂停才能回放'
                : (browserOpen ? '独立窗口回放，录制页不动' : '浏览器已关闭 · 在当前页打开') }}
            </span>
          </div>
          <div v-if="replayStale" class="replay-stale">
            {{ replayExtra ? `回放之后又录了 ${replayExtra} 步` : '步骤有改动' }}，这次结论只覆盖回放时的 {{ replayResult.total }} 步
          </div>
          <div v-if="replayResult" class="gen-replay">
            <button type="button" class="gen-replay-head" @click="replayOpen = !replayOpen">
              <span :class="['gen-replay-dot', replayResult.ok ? 'ok' : 'bad']"></span>
              <span :class="['gen-replay-title', { bad: !replayResult.ok }]">{{ replayTitle }}</span>
              <span v-if="replayResult.steps.length" class="gen-replay-toggle">
                {{ replayOpen ? '收起明细' : '展开明细' }}
              </span>
            </button>
            <div v-if="!replayResult.ok && replayResult.error" class="gen-replay-error">{{ replayResult.error }}</div>
            <div v-if="config.framework === 'robot-selenium'" class="gen-replay-note">
              Robot 生成的脚本需要 Selenium 环境运行，这里只校验定位是否仍然有效。
            </div>
            <ul v-if="replayOpen" class="gen-replay-steps">
              <li v-for="item in replayResult.steps" :key="item.no" :class="{ bad: !item.ok }">
                <span class="gen-replay-no">{{ item.no }}</span>
                <span class="gen-replay-type">{{ stepKindLabel(item.type) }}</span>
                <span class="gen-replay-alias" :title="item.alias || item.label || item.url || ''">
                  {{ item.alias || item.label || item.url || '—' }}
                </span>
                <code v-if="item.used" class="gen-replay-loc" :title="item.used.syntax">
                  {{ item.used.syntax }}
                </code>
                <span v-else class="gen-replay-loc is-empty">—</span>
                <span v-if="item.used && item.used.nth" class="gen-replay-nth">
                  匹配 {{ item.used.matches }} 取第 {{ item.used.nth }}
                </span>
                <span v-if="item.poll" class="gen-replay-poll">
                  轮询 {{ item.poll.elapsed }}s / 刷新 {{ item.poll.attempts - 1 }} 次
                </span>
                <!-- 文件类步骤的落盘结果：名字、体积、行数。这些比一句「通过」有用得多 -->
                <span v-if="item.file" class="gen-replay-file" :title="fileSummary(item.file)">{{ fileSummary(item.file) }}</span>
                <span v-if="!item.ok && item.error" class="gen-replay-why">{{ item.error }}</span>
              </li>
            </ul>
          </div>
        </div>

        <!-- 生成中：进度条取代按钮。状态来自服务端，主界面和录制面板看到的是同一份，
             不会出现「面板点完、这里还能再点一次」。 -->
        <div v-if="generating" class="gen-progress">
          <div class="gen-progress-head">
            <span class="gen-progress-label">{{ emitLabel }}</span>
            <span class="gen-progress-pct">{{ emitPercent }}%</span>
          </div>
          <el-progress :percentage="emitPercent" :show-text="false" :stroke-width="6" class="emit-progress" />
          <div class="gen-progress-foot">
            <span class="gen-progress-detail">{{ emitDetail }}</span>
            <span class="gen-progress-time">已用 {{ elapsedText }}</span>
            <!-- 规划轮最长 15 分钟，没有取消入口用户只能等或者杀后端 -->
            <el-button v-if="emitRunning" class="gen-cancel" text size="small" @click="cancelEmit">取消</el-button>
          </div>
        </div>
        <!-- 写入的唯一入口在任务书里（「按此执行」）。这里只负责出任务书，
             避免又出现一条绕过规划、直接从零写的路。 -->
        <el-button
          v-else-if="!compactMode && !planState && !shownPlanError"
          class="generate-btn"
          type="primary"
          :disabled="!canPlan"
          @click="startPlan"
        >
          生成任务书
        </el-button>
        <!-- 失败态：生成按钮不能跟着一起消失。原来这里只剩一个「看错误」，
             想重来必须先点进浮层再点「重试规划」，等于把唯一出口藏了两层。 -->
        <div v-else-if="!compactMode && !planState && shownPlanError" class="plan-fail">
          <span class="plan-fail-mark" aria-hidden="true">!</span>
          <div class="plan-fail-main">
            <div class="plan-fail-title">任务书没生成出来</div>
            <!-- 原因一行就够：长错误悬停看全文，剩下的交给「详情」 -->
            <div class="plan-fail-why" :title="planErrorText">{{ planErrorText }}</div>
          </div>
          <el-button size="small" type="primary" :disabled="!canPlan"
                     :title="canPlan ? '' : (generateBlockReason || '当前不能生成任务书')"
                     @click="startPlan">重新生成</el-button>
          <el-button size="small" text @click="openPlanSheet">详情</el-button>
        </div>
        <!-- 任务书只有这一个入口：卡片是 flex:none，永远贴在面板底部，不用滚。
             正文在浮层里读（见下方 Teleport），这里只交代「写到哪、几步」。 -->
        <div v-else-if="!compactMode" class="plan-ready">
          <span :class="['check-dot', shownPlanError || planStale ? '' : 'ok']"></span>
          <div class="plan-ready-main">
            <div class="plan-ready-title">
              <!-- 重新规划失败时旧版还在：说「没生成出来」会误导，得说清用的是哪一版 -->
              <template v-if="shownPlanError">重新规划失败，仍是上一版</template>
              <!-- 暂停时生成完又接着录：任务书对不上新步骤了，必须说清楚，否则会照着旧书写 -->
              <template v-else-if="planStale">任务书已过期 · 步骤有变</template>
              <template v-else>
                任务书已就绪 · {{ planSteps.length }} 步<template v-if="planReusable.length"> · 复用 {{ planReusable.length }} 项</template>
              </template>
            </div>
            <div class="plan-ready-sub">
              <template v-if="shownPlanError">{{ planErrorText }}</template>
              <template v-else-if="planStale">重新规划后再执行</template>
              <template v-else-if="planTarget">写入 <code>{{ planTarget }}</code></template>
              <template v-else>写入位置未定，请打开任务书确认</template>
            </div>
          </div>
          <el-button size="small" type="primary" @click="openPlanSheet">打开任务书</el-button>
        </div>
        <div v-if="!compactMode && !generating && !planState && !canPlan && generateBlockReason" class="gen-block-reason">
          <span class="gen-block-dot"></span>{{ generateBlockReason }}
        </div>
        <div v-else-if="!compactMode && !generating && !planState && !shownPlanError" class="field-hint">
          任务书仅只读；确认后写入<template v-if="paused && isRecording"> · 继续录需重新规划</template>
        </div>
        <div v-else-if="!compactMode && !generating" class="field-hint">
          写入仅在任务书内触发；步骤变更需重新规划
        </div>

        </div>
      </aside>

      <!-- 任务书正文：长文档（表格 + 风险 + 意见）塞不进 420–600 宽的编排面板，
           入口在生成卡里，这里只负责铺开读。浮层打开时后端会把面板窗口铺宽——
           panel=1 时本页就是那个窄窗口，窗口内的 96vw 再大也大不过窗口。 -->
      <Teleport to="body">
        <div v-if="planSheetOpen" class="plan-sheet-mask" @mousedown.self="closePlanSheet">
          <!-- 失败详情：没有任务书正文时，这里不负责「读文档」，只负责说清这次为什么没生成出来。
               和任务书拆成两个壳，标题才对得上用户点的是哪一颗按钮。 -->
          <section v-if="!planData" class="fail-dialog ui-buttons" role="dialog" aria-modal="true" aria-labelledby="fail-dialog-title">
            <header class="fail-head">
              <span id="fail-dialog-title" class="fail-head-title">任务书生成失败</span>
              <button type="button" class="fail-close" title="关闭（Esc）" @click="closePlanSheet">✕</button>
            </header>

            <div class="fail-body">
              <div class="fail-cause">
                <p class="fail-cause-text">{{ planErrorText }}</p>
                <p v-if="planErrorMeta" class="fail-cause-meta">{{ planErrorMeta }}</p>
              </div>

              <div v-if="planErrorDetails.length" class="fail-block">
                <div class="fail-label">明细</div>
                <ul class="fail-detail-list">
                  <li v-for="(item, idx) in planErrorDetails" :key="idx">{{ detailText(item) }}</li>
                </ul>
              </div>

              <div class="fail-block">
                <div class="fail-label">可以这样处理</div>
                <ul class="fail-tips">
                  <li v-for="(tip, idx) in planErrorTips" :key="idx">{{ tip }}</li>
                </ul>
              </div>

              <!-- 重试也是同一条服务端进度：不给进度，用户只能盯着一个转圈的按钮。 -->
              <div v-if="planRunning" class="fail-run">
                <span class="fail-run-label">{{ emitLabel }}</span>
                <span class="fail-run-track"><span class="fail-run-fill" :style="{ width: emitPercent + '%' }"></span></span>
                <span class="fail-run-pct">{{ emitPercent }}%</span>
                <button type="button" class="fail-run-cancel" @click="cancelEmit">取消</button>
              </div>
            </div>

            <footer class="fail-foot">
              <span class="fail-foot-hint">已录的步骤不受影响</span>
              <el-button @click="closePlanSheet">关闭</el-button>
              <el-button type="primary" :loading="planRunning" :disabled="!canPlan"
                         :title="canPlan ? '' : (generateBlockReason || '当前不能生成任务书')"
                         @click="runPlan(true)">重新生成任务书</el-button>
            </footer>
          </section>

          <!-- 任务书正文（只有真的读得到文档时才用这个壳） -->
          <section v-else class="plan-sheet ui-buttons" role="dialog" aria-modal="true" aria-labelledby="plan-sheet-title">
            <header class="plan-sheet-head">
              <span id="plan-sheet-title" class="card-title">任务书</span>
              <span v-if="planData" class="plan-head-meta">
                {{ planSteps.length }} 步<template v-if="planReusable.length"> · 复用 {{ planReusable.length }} 项</template>
              </span>
              <span v-if="planStale" class="chip-warn">步骤已变</span>
              <span v-if="planData" class="plan-sheet-tip">选中正文可单独提意见</span>
              <button type="button" class="plan-sheet-close" title="关闭（Esc）" @click="closePlanSheet">✕</button>
            </header>

            <!-- 错误和正文不互斥：重新规划失败时上一版任务书还在，
                 这时候把旧版藏起来等于让人两手空空地重新点「生成」。
                 这里只剩「有旧版」这一种情况，失败详情本身在 .fail-dialog 里。 -->
            <div v-if="shownPlanError" class="plan-sheet-error">
              <div class="plan-error-card">
                <div class="plan-error-head">
                  <span class="plan-error-mark" aria-hidden="true">!</span>
                  <span class="plan-error-title">重新规划失败，仍是上一版</span>
                </div>
                <p class="plan-error-why">{{ planErrorText }}</p>
                <ul v-if="planErrorDetails.length" class="plan-error-list">
                  <li v-for="(item, idx) in planErrorDetails" :key="idx">{{ detailText(item) }}</li>
                </ul>
                <!-- 和底部决策条里那块同一份进度：错误态下没有决策条，重试时同样要能看到
                     跑到哪一步，否则又是一个只会转圈的按钮。 -->
                <div v-if="planRunning" class="plan-run-progress is-in-error">
                  <div class="plan-run-head">
                    <span class="plan-run-label">{{ emitLabel }}</span>
                    <span class="plan-run-pct">{{ emitPercent }}%</span>
                    <span class="plan-run-time">已用 {{ elapsedText }}</span>
                    <button type="button" class="plan-run-cancel" @click="cancelEmit">取消</button>
                  </div>
                  <div class="plan-run-track">
                    <div class="plan-run-fill" :style="{ width: emitPercent + '%' }"></div>
                  </div>
                  <div class="plan-run-steps">
                    <span
                      v-for="(name, idx) in planRunSteps"
                      :key="name"
                      :class="['plan-run-step', { 'is-on': idx === planStageIndex, 'is-done': idx < planStageIndex }]"
                    >
                      <i class="plan-run-dot"></i>{{ name }}
                    </span>
                  </div>
                </div>
                <div class="plan-error-acts">
                  <el-button @click="closePlanSheet">关闭</el-button>
                  <el-button type="primary" :loading="planRunning" :disabled="!canPlan"
                             :title="canPlan ? '' : (generateBlockReason || '当前不能规划')"
                             @click="runPlan(true)">重新生成任务书</el-button>
                </div>
              </div>
            </div>

            <div v-if="planData" class="plan-sheet-body">
              <!-- 目录：只做定位，不放操作。滚到哪高亮哪，读长文时不至于迷路。 -->
              <nav class="plan-outline" aria-label="任务书目录">
                <button
                  v-for="sec in planSections"
                  :key="sec.id"
                  type="button"
                  :class="['plan-outline-item', { 'is-on': planActiveSection === sec.id }]"
                  @click="scrollPlanTo(sec.id)"
                >
                  <span class="plan-outline-no">{{ sec.no }}</span>
                  <span class="plan-outline-label">{{ sec.title }}</span>
                  <span v-if="sec.count !== null" :class="['plan-outline-count', { 'is-warn': sec.tone === 'warn' }]">{{ sec.count }}</span>
                </button>
              </nav>

              <div
                ref="planBody"
                class="plan-doc"
                @mouseup="onPlanSelect"
                @mousedown="clearSelTip"
                @scroll.passive="onPlanScroll"
              >
                <div v-if="planStale" class="plan-stale">
                  录制步骤已经变了，这份任务书对不上。请重新规划后再执行。
                </div>

                <section v-if="planSummary || planNotDoing.length" id="plan-goal" class="plan-sec" data-plan-anchor="goal">
                  <h3 class="plan-h"><span class="plan-h-no">{{ planSecNo('goal') }}</span>目标与边界</h3>
                  <p v-if="planSummary" class="plan-goal">{{ planSummary }}</p>
                  <div v-if="planNotDoing.length" class="plan-notdoing">
                    <span class="plan-notdoing-title">本次不做</span>
                    <ul class="plan-notdoing-list">
                      <li v-for="(item, idx) in planNotDoing" :key="idx">{{ item }}</li>
                    </ul>
                  </div>
                </section>

                <section v-if="planFiles.length" id="plan-files" class="plan-sec" data-plan-anchor="files">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('files') }}</span>改动清单
                    <span class="plan-h-hint">{{ planFiles.length }} 个文件</span>
                  </h3>
                  <ul class="plan-filelist">
                    <li v-for="file in planFiles" :key="file.path" class="plan-file">
                      <span :class="['plan-file-state', 'is-' + file.state]">{{ planFileStateLabel(file.state) }}</span>
                      <div class="plan-file-body">
                        <code class="plan-file-path">{{ file.path }}</code>
                        <span class="plan-file-why">{{ file.why }}</span>
                      </div>
                      <span v-if="file.actual" :class="['plan-file-actual', 'is-' + file.actual]">
                        {{ planActualLabel(file.actual) }}
                      </span>
                    </li>
                  </ul>
                  <p v-if="!planFilesApplied" class="plan-file-hint">
                    路径按当前写入位置推导；
                    {{ planFilesPathMoved ? '写入位置改过了，执行时会按新路径重算。' : '执行后这里会回填实际结果。' }}
                  </p>
                </section>

                <section id="plan-style" class="plan-sec" data-plan-anchor="style">
                  <h3 class="plan-h"><span class="plan-h-no">{{ planSecNo('style') }}</span>项目风格</h3>
                  <dl class="plan-fields">
                    <dt>runner</dt><dd>{{ planStyle.runner || '—' }}</dd>
                    <dt>断言</dt><dd>{{ planStyle.assertion || '—' }}</dd>
                    <template v-if="planStyle.import_sample">
                      <dt>import</dt><dd><code>{{ planStyle.import_sample }}</code></dd>
                    </template>
                    <dt>复用</dt>
                    <dd>{{ planReusable.length ? planReusable.length + ' 项已封装动作，见下一节' : '无，' + planSteps.length + ' 步全部手写' }}</dd>
                  </dl>
                  <p v-if="planStyle.notes" class="plan-style-note">{{ planStyle.notes }}</p>
                </section>

                <section v-if="planReusable.length" id="plan-reuse" class="plan-sec" data-plan-anchor="reuse">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('reuse') }}</span>可复用的封装
                    <span class="plan-h-hint">{{ planReusable.length }} 项</span>
                  </h3>
                  <ul class="plan-reuse">
                    <li v-for="(item, idx) in planReusable" :key="idx">
                      <code>{{ item.symbol || item.file || item }}</code>
                      <span v-if="item.file && item.symbol" class="plan-reuse-file">{{ item.file }}</span>
                      <span v-if="item.usage" class="plan-reuse-use">{{ item.usage }}</span>
                    </li>
                  </ul>
                </section>

                <section id="plan-steps" class="plan-sec" data-plan-anchor="steps">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('steps') }}</span>逐步做法
                    <span class="plan-h-hint">{{ planSteps.length }} 步 · {{ planWriteMode }}</span>
                  </h3>
                  <ol class="plan-steplist">
                    <li
                      v-for="step in planSteps"
                      :key="step.no"
                      class="plan-steplist-item"
                      :data-plan-anchor="'step-' + step.no"
                    >
                      <span class="plan-steplist-no">{{ String(step.no).padStart(2, '0') }}</span>
                      <span class="plan-steplist-text">
                        {{ step.note || step.target || '—' }}
                        <span v-if="step.action === 'reuse'" class="plan-step-flag">复用</span>
                      </span>
                      <button
                        v-if="notesOfStep(step.no)"
                        type="button"
                        class="plan-step-note-badge"
                        :title="notesOfStep(step.no) + ' 条意见，跳到意见列表'"
                        @click.prevent="scrollPlanTo('notes')"
                      >{{ notesOfStep(step.no) }}</button>
                    </li>
                  </ol>
                </section>

                <section v-if="planCommands.length" id="plan-commands" class="plan-sec" data-plan-anchor="commands">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('commands') }}</span>验收
                    <span class="plan-h-hint">在项目根目录执行</span>
                  </h3>
                  <div v-for="(cmd, idx) in planCommands" :key="idx" class="plan-cmd">
                    <div class="plan-cmd-head">
                      <span class="plan-cmd-label">{{ cmd.label }}</span>
                      <button type="button" class="plan-cmd-copy" @click="copyPlanCommand(cmd.command)">复制</button>
                    </div>
                    <code class="plan-cmd-text">{{ cmd.command }}</code>
                    <div v-if="cmd.note" class="plan-cmd-note">{{ cmd.note }}</div>
                  </div>
                  <p class="plan-file-hint">
                    命令里的解释器取自目标项目；生成后平台也会自动跑一次，没跑过或没通过时文件会保留。
                  </p>
                </section>

                <section v-if="planRisks.length" id="plan-risks" class="plan-sec" data-plan-anchor="risks">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('risks') }}</span>风险
                    <span class="plan-h-hint is-warn">{{ planRisks.length }} 条</span>
                  </h3>
                  <ul class="plan-risklist">
                    <li v-for="(item, idx) in planRisks" :key="idx"><span class="plan-riskdot"></span>{{ item }}</li>
                  </ul>
                </section>

                <section v-if="planNeeds.length" id="plan-needs" class="plan-sec" data-plan-anchor="needs">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('needs') }}</span>待补文件
                    <span class="plan-h-hint">这次没有权限，只记录</span>
                  </h3>
                  <ul class="plan-risklist">
                    <li v-for="(item, idx) in planNeeds" :key="idx">
                      <span class="plan-riskdot is-plain"></span>{{ item.path }}<span v-if="item.reason" class="plan-need-reason"> — {{ item.reason }}</span>
                    </li>
                  </ul>
                </section>

                <section id="plan-notes" class="plan-sec" data-plan-anchor="notes">
                  <h3 class="plan-h">
                    <span class="plan-h-no">{{ planSecNo('notes') }}</span>你的意见
                    <span class="plan-h-hint">{{ planNotes.length ? planNotes.length + ' 条' : '暂无' }}</span>
                  </h3>
                  <p v-if="!planNotes.length" class="plan-empty">
                    选中正文任意一段，就地写意见。无意见可直接执行，意见随写入一起提交。
                  </p>
                  <ul v-else class="plan-notelist">
                    <li v-for="note in planNotes" :key="note.id" :class="['plan-notecard', { 'is-flash': flashNoteId === note.id }]">
                      <div class="plan-notecard-head">
                        <span v-if="note.anchorLabel" class="plan-note-anchor">{{ note.anchorLabel }}</span>
                        <button type="button" class="plan-note-del" @click="removeNote(note.id)">删除</button>
                      </div>
                      <div v-if="note.quote" class="plan-quote">{{ note.quote }}</div>
                      <div class="plan-note-body">{{ note.comment }}</div>
                    </li>
                  </ul>
                  <button type="button" class="plan-add-note" @click="openNote('', '')">补充整体意见</button>
                </section>
              </div>
            </div>

            <!-- 决策条固定在底部：读到第几步都能直接执行，不用滚到末尾找按钮。 -->
            <div v-if="planData" class="plan-doc-foot">
              <!-- 重新规划最长能跑 15 分钟，而任务书是全屏浮层：左侧面板那根进度条
                   被整个盖住，用户只看到按钮在转。这里把同一份服务端进度接过来，
                   三段步骤对应后端 PLAN_STAGES 的 prepare / planning / done。 -->
              <div v-if="planRunning" class="plan-run-progress">
                <div class="plan-run-head">
                  <span class="plan-run-label">{{ emitLabel }}</span>
                  <span class="plan-run-pct">{{ emitPercent }}%</span>
                  <span class="plan-run-time">已用 {{ elapsedText }}</span>
                  <button type="button" class="plan-run-cancel" @click="cancelEmit">取消</button>
                </div>
                <div class="plan-run-track">
                  <div class="plan-run-fill" :style="{ width: emitPercent + '%' }"></div>
                </div>
                <div class="plan-run-steps">
                  <span
                    v-for="(name, idx) in planRunSteps"
                    :key="name"
                    :class="['plan-run-step', { 'is-on': idx === planStageIndex, 'is-done': idx < planStageIndex }]"
                  >
                    <i class="plan-run-dot"></i>{{ name }}
                  </span>
                </div>
              </div>
              <div v-if="planSuggestion && !planTargetChosen" class="plan-suggest-bar">
                <span>规划建议改到 <code>{{ planSuggestion }}</code></span>
                <el-button size="small" type="warning" plain @click="adoptSuggestion">采用这个路径</el-button>
              </div>
              <div class="plan-foot-row">
                <div class="plan-foot-target">
                  <span class="plan-foot-label">写入</span>
                  <code class="plan-foot-path">{{ planTarget || '—' }}</code>
                  <span v-if="planTargetChosen" class="plan-path-badge">AI 选定</span>
                  <!-- 位置改成「选」而不是「敲」：手打一个相对路径，拼错了要到生成时才炸，
                       也看不出同级目录里已经有什么、同名文件在不在。点开就是工作区目录树。 -->
                  <button
                    type="button"
                    class="plan-foot-pick"
                    :disabled="!config.workspace.trim()"
                    :title="config.workspace.trim() ? '在工作区里选写入位置' : '先选择工作区'"
                    @click="openPlanTargetPicker"
                  >
                    <el-icon :size="12"><FolderOpened /></el-icon>
                    选择位置
                  </button>
                </div>
                <div class="plan-foot-actions">
                  <span class="plan-foot-hint">仅写目标文件 · 校验失败保留文件</span>
                  <el-button size="small" :loading="planRunning" :disabled="generating" @click="runPlan(true)">重新规划</el-button>
                  <el-button size="small" type="primary" :loading="writing" :disabled="!canExecute" @click="executePlan(false)">按此执行</el-button>
                </div>
              </div>
              <div v-if="planTargetError" class="plan-target-error">{{ planTargetError }}</div>
              <div v-if="planTargetChanged" class="plan-target-changed">位置已手动修改 · 相对 import 可能失效，建议重新规划</div>
              <div v-if="planResult.reason" class="plan-foot-reason">{{ planResult.reason }}</div>
              <div v-if="!canExecute && executeBlockReason" class="gen-block-reason">
                <span class="gen-block-dot"></span>{{ executeBlockReason }}
              </div>
            </div>
          </section>
        </div>
      </Teleport>
    </div>
    </div>

      <!-- 选文意见：气泡贴在被选中的那一段下方，不再弹居中对话框——
           对话框会把正文整个盖住，写完也看不出这条意见挂在哪。 -->
      <Teleport to="body">
        <div
          v-if="noteComposer.open"
          :class="['note-pop', { 'is-above': noteComposer.above }]"
          :style="{ left: noteComposer.x + 'px', top: noteComposer.y + 'px' }"
          @mousedown.stop
        >
          <div class="note-pop-head">
            <span class="note-pop-title">{{ noteComposer.anchorLabel ? noteComposer.anchorLabel + ' · 意见' : '对任务书的意见' }}</span>
            <button type="button" class="note-pop-close" title="关闭（Esc）" @click="closeNoteComposer">✕</button>
          </div>
          <div v-if="noteComposer.quote" class="note-pop-quote">{{ noteComposer.quote }}</div>
          <textarea
            ref="noteInput"
            v-model="noteComposer.comment"
            class="note-pop-input"
            maxlength="800"
            placeholder="填写修改要求或补充说明"
          ></textarea>
          <div class="note-pop-foot">
            <span class="note-pop-count">{{ noteComposer.comment.length }}/800</span>
            <el-button size="small" text @click="closeNoteComposer">取消</el-button>
            <el-button size="small" type="primary" @click="saveNote">添加意见</el-button>
          </div>
        </div>
      </Teleport>

      <!-- 执行进度：后端一直在报阶段，这里把它摊开成「第几步、在做什么」。
           关掉窗口不取消生成，进度会继续显示在面板底部。 -->
      <Teleport to="body">
        <div v-if="emitModal.open" class="emit-modal-mask">
          <section class="emit-modal" role="dialog" aria-modal="true" aria-labelledby="emit-modal-title">
            <header class="emit-modal-head">
              <span id="emit-modal-title" class="emit-modal-title">{{ emitModalTitle }}</span>
              <span class="emit-modal-meta">{{ emitStageLabel }}<template v-if="emitModalElapsed"> · 已用 {{ emitModalElapsed }}</template></span>
              <button type="button" class="emit-modal-close" title="关闭（生成会继续）" @click="dismissEmitModal">✕</button>
            </header>
            <div class="emit-modal-sub">
              <template v-if="planTarget">
                写入 <code>{{ planTarget }}</code><span class="emit-modal-sep">·</span>{{ emitModalNote }}
              </template>
              <template v-else>正在准备写入目标文件</template>
            </div>

            <div class="emit-modal-body">
              <div v-if="emitModalFailed" class="emit-error">
                <div class="emit-error-title">{{ emitModalFailed.message }}</div>
                <ul v-if="emitModalFailed.details && emitModalFailed.details.length" class="emit-error-list">
                  <li v-for="(item, idx) in emitModalFailed.details" :key="idx">{{ detailText(item) }}</li>
                </ul>
              </div>

              <div v-if="emitModalResult" class="emit-result">
                <div class="emit-result-title">{{ emitResultTitle }}</div>
                <div class="emit-result-text">{{ emitResultText }}</div>
              </div>

              <div v-if="emitModalResult" class="emit-next">
                <div class="emit-next-head">
                  <span class="emit-next-title">下一步 · 执行测试</span>
                  <span class="emit-next-meta">{{ emitNextMeta }}</span>
                </div>
                <div class="emit-next-text">{{ emitNextText }}</div>
              </div>

              <ol class="emit-flow">
                <li
                  v-for="(stage, idx) in emitStages"
                  :key="stage.id"
                  :class="['emit-stage', 'is-' + emitStageState(idx)]"
                >
                  <span class="emit-stage-dot">
                    <template v-if="emitStageState(idx) === 'done'">✓</template>
                    <template v-else-if="emitStageState(idx) === 'failed'">✕</template>
                    <i v-else-if="emitStageState(idx) === 'running'" class="emit-spin"></i>
                  </span>
                  <div class="emit-stage-main">
                    <div class="emit-stage-title">{{ stage.title }}</div>
                    <div class="emit-stage-log">{{ emitStageLine(idx) }}</div>
                    <div v-if="emitStageState(idx) === 'running'" class="emit-stage-rail"><i></i></div>
                  </div>
                  <span v-if="emitStageState(idx) === 'running'" class="emit-stage-live" :title="'本阶段已用 ' + emitStageElapsed">{{ emitStageElapsed }}</span>
                </li>
              </ol>
            </div>

            <footer class="emit-modal-foot">
              <template v-if="emitModalConfirm">
                <span class="emit-foot-warn">停止后这一轮会中断，已经写出的文件保留</span>
                <el-button text @click="emitModalConfirm = false">继续等待</el-button>
                <el-button type="danger" :loading="emitCancelling" @click="doCancelEmit">停止</el-button>
              </template>
              <template v-else-if="emitModalRunning">
                <el-button text type="danger" @click="emitModalConfirm = true">停止生成</el-button>
                <span class="emit-foot-hint">关闭窗口不影响生成，进度会留在面板底部</span>
              </template>
              <template v-else-if="emitModalFailed">
                <el-button @click="dismissEmitModal">关闭</el-button>
                <span class="emit-foot-hint">已写入的文件会保留，上一版快照可还原</span>
                <el-button type="primary" :loading="writing" @click="retryEmit">重新生成</el-button>
              </template>
              <template v-else>
                <el-button @click="dismissEmitModal">关闭</el-button>
                <span class="emit-foot-hint">结果已写回面板</span>
                <el-button @click="showEmitResult">查看结果</el-button>
                <el-button type="primary" @click="goTestRun">去执行测试</el-button>
              </template>
            </footer>
          </section>
        </div>
      </Teleport>

      <!-- 定位详情：这一步采用的定位 + 它此刻在当前页面上的状态。
           打开时后端会把匹配元素框出来（只给数字不画框，等于没验证），关掉即撤。 -->
      <el-dialog
        v-model="locDetail.open"
        class="loc-detail-dialog"
        width="min(520px, calc(100vw - 24px))"
        append-to-body
        @closed="onLocDetailClosed"
      >
        <template #header>
          <div class="ld-head">
            <span class="ld-title">定位详情</span>
            <span class="ld-step">第 {{ locDetail.no }} 步</span>
            <span v-if="locDetail.data && locDetail.data.alias" class="ld-alias">{{ locDetail.data.alias }}</span>
          </div>
        </template>

        <div v-if="locDetail.loading" class="ld-loading">正在当前页面上校验…</div>

        <div v-else-if="locDetail.error" class="ld-error">{{ locDetail.error }}</div>

        <div v-else-if="locDetail.data" class="ld-body">
          <div :class="['ld-verdict', locVerdict.tone]">
            <span class="ld-verdict-title">{{ locVerdict.title }}</span>
            <span class="ld-verdict-sub">{{ locVerdict.sub }}</span>
          </div>

          <div class="ld-block">
            <div class="ld-label">采用的定位</div>
            <code class="ld-code">{{ locDetail.data.code || '无唯一定位' }}</code>
            <div class="ld-meta">
              <span>{{ frameworkShort(locDetail.data.framework) }}</span>
              <span v-if="locDetail.data.kind"> · {{ locDetail.data.kind }}</span>
              <span v-if="locDetail.data.recorded_count !== null && locDetail.data.recorded_count !== undefined">
                · 录制时命中 {{ locDetail.data.recorded_count }} 个
              </span>
              <span v-if="locCheckedAt"> · 校验于 {{ locCheckedAt }}</span>
            </div>
            <!-- 定位里写着会变的数字：不拦着录制，但必须让人看见。
                 否则这条会在回放时变成「取不到值」，而那时已经离录制很远了。 -->
            <div v-if="locVolatile" class="ld-warn">
              这条定位里带着会被提取的数字，页面数据一变就命中 0、取不到值。
              点「重新校验」会重挑一次候选——有 class 或数字通配的候选时，会优先用不会变的那条。
            </div>
          </div>

          <div v-if="locDetail.data.candidates && locDetail.data.candidates.length" class="ld-block">
            <button type="button" class="ld-toggle" @click="locShowCandidates = !locShowCandidates">
              <span class="ld-caret">{{ locShowCandidates ? '▾' : '▸' }}</span>
              <span>{{ locShowCandidates ? '收起' : '查看' }}全部候选（{{ locDetail.data.candidates.length }} 条）</span>
            </button>
            <div v-if="locShowCandidates" class="ld-cands">
              <div class="ld-cands-hint">
                点一行就用它。命中多个的点一下展开、选第几个（序号从 1 数起，
                指到序号上会在被测页面里把那个元素框出来）；命不中的（0 个）选了也跑不通，不给点。
                class 名字不唯一也会列出来——它不依赖元素排在第几个，通常比结构定位（css）稳。
              </div>
              <template v-for="(row, i) in locDetail.data.candidates" :key="i">
                <button
                  type="button"
                  :class="['ld-cand', {
                    'is-adopted': row.adopted,
                    'is-picked': locDetail.data.chosen === row.desc,
                    'is-dead': !row.count,
                  }]"
                  :disabled="!canPickCandidate(row)"
                  :title="candidateTitle(row)"
                  @click="pickCandidate(row)"
                >
                  <span class="ld-cand-kind">{{ row.kind }}</span>
                  <code class="ld-cand-desc">{{ row.desc }}</code>
                  <span v-if="row.adopted" class="ld-cand-adopted">采用</span>
                  <span v-else-if="locDetail.data.chosen === row.desc" class="ld-cand-adopted is-manual">
                    {{ chosenNthLabel(row) }}
                  </span>
                  <span v-if="row.vendor" class="ld-cand-vendor">组件库</span>
                  <span v-if="row.volatile" class="ld-cand-vol">含数字</span>
                  <span v-if="row.count > 1" class="ld-cand-multi">选第几个</span>
                  <span :class="['ld-cand-count', { 'is-multi': row.count > 1, 'is-zero': !row.count }]">{{ row.count }} 个</span>
                </button>
                <!-- 展开后直接点序号采用：不用先去页面上用准星框一遍。
                     序号是这个选择器自己的匹配顺序，换一条候选顺序就变了，所以必须跟着行走。 -->
                <div v-if="locNthFor === row.desc && row.count > 1" class="ld-nth-picks">
                  <span class="ld-nth-hint">用第几个？</span>
                  <button
                    v-for="n in nthOptions(row)"
                    :key="n"
                    type="button"
                    :class="['ld-nth', { 'is-on': isChosenNth(row, n), 'is-peek': nthPeek.n === n && nthPeek.desc === row.desc }]"
                    :title="`采用这条定位命中的第 ${n} 个（指到序号上会在页面上框出来）`"
                    @mouseenter="previewNth(row, n)"
                    @focus="previewNth(row, n)"
                    @click="pickCandidate(row, n - 1)"
                  >{{ n }}</button>
                  <span v-if="row.count > nthOptions(row).length" class="ld-nth-more">
                    …共 {{ row.count }} 个，其余用行上的准星看
                  </span>
                </div>
              </template>
            </div>

            <!-- 只在手动点按钮时调用 AI：不自动触发，避免录制时频繁调模型。
                 模型只从当前页面实时命中的候选里选，结果仍按「手动选定」写入。 -->
            <div class="ld-ai-row">
              <span class="ld-ai-text">
                <template v-if="locAiPick && locAiPick.desc === locDetail.data.chosen">这一步的定位是 AI 选取的</template>
                <template v-else-if="locDetail.data.chosen">这一步的定位是你手动指定的</template>
                <template v-else>当前定位由规则自动挑选，可让 AI 重新选一条</template>
              </span>
              <div class="ld-ai-actions">
                <button
                  type="button"
                  class="ld-ai-btn"
                  :disabled="!canAiPick || locAiPicking"
                  :title="aiPickTitle"
                  @click="aiPickCandidate"
                >{{ locAiPicking ? 'AI 选取中…' : 'AI 选取' }}</button>
              </div>
            </div>
            <div v-if="locAiPick" class="ld-ai-note">
              <b>AI 选取理由：</b>{{ locAiPick.reason }}
            </div>
          </div>

          <div class="ld-note">
            <template v-if="locDetail.data.page_gone">
              这一步录制时页面就已经翻走了，这里的结论只代表当前页面，不代表流程走到这一步时的状态。
            </template>
            <template v-else>
              校验的是<b>此刻</b>的页面<span v-if="locDetail.data.page_url">：{{ locDetail.data.page_url }}</span>
            </template>
          </div>
        </div>

        <template #footer>
          <el-button size="small" :loading="locDetail.loading" @click="runLocDetail(locDetail.no)">重新校验</el-button>
          <el-button size="small" type="primary" @click="locDetail.open = false">关闭</el-button>
        </template>
      </el-dialog>

      <!-- 封装为动作：名字 + 说明 + 参数表。参数表只列输入值，
           断言和点击没有「可替换的值」，硬塞进来只会让表单变长。 -->
      <el-dialog
        v-model="groupDialog.visible"
        :title="groupDialog.mode === 'teardown' ? '设为后置处理' : '封装为动作'"
        width="min(520px, calc(100vw - 24px))"
        :close-on-click-modal="false"
        append-to-body
        class="group-dialog"
      >
        <div class="gd-body">
          <div class="gd-field">
            <span class="gd-label">{{ groupDialog.mode === 'teardown' ? '后置名' : '动作名' }}</span>
            <div class="gd-name-row">
              <el-input v-model="groupDialog.name" size="small" maxlength="40"
                        :placeholder="groupDialog.mode === 'teardown' ? '如：收尾、退出登录' : '如：登录、新增记录'" />
              <!-- AI 起名：点一下问模型要个名字，几秒到十几秒。失败就保留原来的名字，
                   不挡封装——所以它是按钮，不是「打开就必须等」的步骤。 -->
              <el-button
                v-if="groupDialog.mode !== 'teardown'"
                size="small"
                :loading="groupDialog.naming"
                title="按这段步骤让模型起个名字；不满意再点一次"
                @click="suggestGroupName"
              >{{ groupDialog.naming ? '起名中' : 'AI 起名' }}</el-button>
            </div>
          </div>
          <div class="gd-field">
            <span class="gd-label">说明</span>
            <el-input v-model="groupDialog.desc" size="small" maxlength="200" placeholder="可选，写入代码注释" />
          </div>
          <div v-if="groupDialog.mode !== 'teardown'" class="gd-field">
            <span class="gd-label">存放</span>
            <div class="gd-store">
              <el-checkbox v-model="groupDialog.intoLibrary" size="small">
                加入动作库（别处也能复用）
              </el-checkbox>
              <span class="gd-hint">
                {{ groupDialog.intoLibrary
                  ? '写进项目动作库，之后的录制能直接插入这个动作'
                  : '只收拢步骤，不写动作库；生成时照样是一个函数，解封随时能退回' }}
              </span>
            </div>
          </div>
          <div class="gd-section">
            <span>参数</span>
            <span class="gd-sub">自动识别自输入值，取消勾选就写死</span>
          </div>
          <div v-if="!groupDialog.params.length" class="gd-empty">
            这段步骤里没有输入值，封装后是一个不带参数的动作。
          </div>
          <div v-else class="gd-params">
            <div class="gd-param is-head">
              <span></span><span>参数名</span><span>原值</span><span>来源</span>
            </div>
            <div v-for="p in groupDialog.params" :key="p.step + '-' + p.field" class="gd-param">
              <el-checkbox v-model="p.on" size="small" />
              <el-input v-model="p.key" size="small" :disabled="!p.on" maxlength="32" />
              <span class="gd-value" :title="p.value">{{ p.value }}</span>
              <span class="gd-from">第 {{ p.step }} 步</span>
            </div>
          </div>
          <div class="gd-preview">
            包含 {{ groupDialog.steps.length }} 步 · {{ groupDialog.params.filter(p => p.on).length }} 个参数
            <template v-if="groupDialog.mode === 'teardown'"> · 从流程里搬走，收尾时执行</template>
            <template v-else-if="!groupDialog.intoLibrary"> · 只收拢，不进动作库</template>
            <template v-if="groupDialog.noWorkspace && groupDialog.intoLibrary"> · 没选工作区，动作只在本次录制有效</template>
          </div>
        </div>
        <template #footer>
          <el-button size="small" @click="groupDialog.visible = false">取消</el-button>
          <el-button
            size="small"
            type="primary"
            :loading="groupDialog.busy"
            :disabled="!groupDialog.name.trim()"
            @click="submitGroup"
          >{{ groupDialog.mode === 'teardown' ? '设为后置并使用这' : '封装并替换这' }} {{ groupDialog.steps.length }} 步</el-button>
        </template>
      </el-dialog>

      <!-- AI 自动分组：先出方案，确认后才改流程。
           模型要 10~60 秒，所以打开就是转圈；失败/超时都只在这个弹窗里说，
           绝不留半份结果到流程里。 -->
      <el-dialog
        v-model="aiGroup.visible"
        title="AI 自动分组"
        width="min(560px, calc(100vw - 24px))"
        :close-on-click-modal="false"
        append-to-body
        class="ai-group-dialog"
        @closed="onAiGroupClosed"
      >
        <div class="ag-body">
          <div v-if="aiGroup.loading" class="ag-loading">
            <el-icon class="is-loading" :size="20"><Loading /></el-icon>
            <div>
              <div class="ag-loading-text">AI 正在把 {{ aiGroup.total }} 步按业务逻辑切分…</div>
              <div class="ag-loading-hint">通常 10~60 秒，步骤越多越久。它只出方案，不会动你的流程。<template v-if="aiGroup.skipped">已分组的 {{ aiGroup.skipped }} 步保持不动。</template></div>
            </div>
          </div>
          <template v-else-if="aiGroup.groups.length">
            <div class="ag-head">
              <span>{{ aiGroup.groups.length }} 段 · 覆盖 {{ aiGroup.total }} 步</span>
              <span class="ag-sub">名字可以直接改；取消勾选的段不折，步骤原样留在流程里<template v-if="aiGroup.skipped">；已分组的 {{ aiGroup.skipped }} 步保持不动</template></span>
            </div>
            <div class="ag-list">
              <div v-for="(g, i) in aiGroup.groups" :key="i" :class="['ag-row', { 'is-off': !g.on }]">
                <el-checkbox v-model="g.on" size="small" />
                <span class="ag-range">{{ g.from }}–{{ g.to }}<span class="ag-count">{{ g.count }} 步</span></span>
                <div class="ag-main">
                  <el-input v-model="g.name" size="small" maxlength="40" :disabled="!g.on" />
                  <div class="ag-desc">{{ g.desc || '（没有说明）' }}</div>
                </div>
                <span v-if="aiGroupDupNames.has((g.name || '').trim())" class="ag-dup"
                      title="和另一段重名：生成时会是两个同名函数，建议改一个">重名</span>
              </div>
            </div>
            <div class="ag-note">已分组的段不会被改动；分组只折叠列表，不动任何一步；段名会作为生成脚本里的
              关键字 / 函数名，重名会被标出来。</div>
          </template>
          <div v-else class="ag-empty">{{ aiGroup.error || 'AI 没有给出可用的分组' }}</div>
        </div>
        <template #footer>
          <el-button size="small" @click="aiGroup.visible = false">
            {{ aiGroup.loading ? '关闭' : '放弃' }}
          </el-button>
          <!-- 等结果的时候底部只留「关掉」：一个还没轮次可言的「应用 0 段」摆在那里
               只会让人以为已经出错了。 -->
          <template v-if="!aiGroup.loading">
            <el-button v-if="!aiGroup.groups.length" size="small" type="primary"
                       @click="startAiGroup">重试</el-button>
            <el-button
              v-else
              size="small"
              type="primary"
              :loading="aiGroup.busy"
              :disabled="!aiGroupPickedCount || !aiGroupNamesOk"
              @click="applyAiGroup"
            >应用这 {{ aiGroupPickedCount }} 段</el-button>
          </template>
        </template>
      </el-dialog>

      <!-- 改一次调用的实参：同一个动作在不同位置的差异通常只有这一两个值 -->
      <el-dialog
        v-model="argsDialog.visible"
        title="改调用参数"
        width="min(420px, calc(100vw - 24px))"
        append-to-body
      >
        <div class="gd-body">
          <div class="gd-section"><span>{{ argsDialog.name }}</span></div>
          <div v-if="!argsDialog.rows.length" class="gd-empty">这个动作没有参数。</div>
          <div v-for="row in argsDialog.rows" :key="row.key" class="gd-field">
            <span class="gd-label">{{ row.key }}</span>
            <el-input v-model="row.value" size="small" />
          </div>
        </div>
        <template #footer>
          <el-button size="small" @click="argsDialog.visible = false">取消</el-button>
          <el-button size="small" type="primary" :loading="argsDialog.busy" @click="submitArgs">保存</el-button>
        </template>
      </el-dialog>

      <!-- 改动作里的这一步：只改参数（值 / 超时 / 重试 / 模型），换元素和断言内容不在这里。
           改动先攒在草稿里，点「保存」才写回动作定义——动作是共享的，一处改动所有调用点一起变。 -->
      <el-dialog
        v-model="actionStepEdit.visible"
        title="编辑动作里的这一步"
        width="min(460px, calc(100vw - 24px))"
        append-to-body
      >
        <div class="gd-body">
          <div class="gd-section"><span>{{ actionStepEdit.title }}</span></div>
          <div v-if="!actionStepEdit.fields.length" class="gd-empty">这一步没有可在这里改的参数。</div>
          <div v-for="field in actionStepEdit.fields" :key="field.key"
               :class="['gd-field', { 'has-hint': actionStepEdit.hints[field.key] || field.hint }]">
            <span class="gd-label">{{ field.label }}</span>
            <el-switch v-if="field.kind === 'switch'" v-model="actionStepEdit.values[field.key]" size="small" />
            <el-select
              v-else-if="field.kind === 'select'"
              v-model="actionStepEdit.values[field.key]"
              size="small"
              :disabled="!!actionStepEdit.hints[field.key]"
            >
              <el-option v-for="opt in field.options" :key="opt" :label="field.optionLabels?.[opt] || opt" :value="opt" />
            </el-select>
            <el-select
              v-else-if="field.kind === 'model'"
              v-model="actionStepEdit.values[field.key]"
              size="small"
              clearable
              placeholder="跟设置里的模型"
              :disabled="!!actionStepEdit.hints[field.key]"
            >
              <el-option v-for="m in visionModels" :key="m.id" :label="m.label" :value="m.id" />
            </el-select>
            <el-input
              v-else
              v-model="actionStepEdit.values[field.key]"
              size="small"
              :placeholder="field.placeholder || ''"
              :disabled="!!actionStepEdit.hints[field.key]"
              @blur="field.kind === 'number' ? clampActionNumber(field) : null"
            />
            <div v-if="actionStepEdit.hints[field.key]" class="field-hint">{{ actionStepEdit.hints[field.key] }}</div>
            <div v-else-if="field.hint" class="field-hint">{{ field.hint }}</div>
          </div>
        </div>
        <template #footer>
          <el-button size="small" @click="actionStepEdit.visible = false">取消</el-button>
          <el-button size="small" type="primary" @click="submitActionStepEdit">确定</el-button>
        </template>
      </el-dialog>

      <PathPickerDialog
        v-model="picker.visible"
        :mode="picker.mode"
        :workspace="config.workspace.trim()"
        :framework="config.framework"
        :start-path="picker.start"
        :default-name="suggestedFileName"
        @loaded="onRootLoaded"
        @select="onPathSelected"
      />

      <ModelParamsDialog v-model="modelParamsVisible" :model="config.model" />

      <!-- 接口步骤：新建和编辑共用一个弹窗。它不属于「表单卡片」那一套，
           因为字段是嵌套的（请求 / 校验 / 取值），就地编辑放不下。 -->
      <ApiStepDialog
        v-model="apiStep.visible"
        :step="apiStep.step"
        :after-no="apiStep.afterNo"
        :base-url="apiStep.baseUrl"
        :used-vars="captureVars"
        @saved="onApiStepSaved"
      />

      <!-- 任务书的写入位置：独立一个实例，不复用上面那个。
           上面那个是 dir/file 两模式共用，串一次就会把工作区改掉。 -->
      <PathPickerDialog
        v-model="planPicker.visible"
        mode="file"
        :workspace="config.workspace.trim()"
        :framework="config.framework"
        :start-path="planPicker.start"
        :default-name="planPicker.name"
        :initial-name="planPicker.name"
        :z-index="2600"
        @select="onPlanPathSelected"
      />

      <!-- 停止：确认和「正在关闭」放在同一个弹窗里，点完不让它消失，
           改成转圈，直到被测浏览器真的关完 / 面板窗口自己消失。 -->
      <el-dialog
        v-model="stopDialog.visible"
        :show-close="!stopDialog.closing"
        :close-on-click-modal="false"
        :close-on-press-escape="!stopDialog.closing"
        width="400px"
        align-center
        class="stop-dialog"
        append-to-body
      >
        <div v-if="!stopDialog.closing" class="stop-copy">
          <p class="stop-title">{{ stopDialog.title }}</p>
          <p class="stop-text">{{ stopDialog.message }}</p>
        </div>
        <div v-else class="stop-loading" role="status" aria-live="polite">
          <span class="stop-ring" aria-hidden="true"></span>
          <div class="stop-loading-copy">
            <p class="stop-title">{{ stopDialog.timedOut ? '关闭时间较长' : '正在关闭录制窗口' }}</p>
            <p class="stop-text">
              {{ stopDialog.timedOut
                ? '窗口没有自动关闭，请手动关闭这个窗口。'
                : (stopDialog.planNext
                    ? '已停止录制，正在关闭面板与录制浏览器…'
                    : '已停止录制，正在关闭被测浏览器…') }}
            </p>
          </div>
        </div>
        <template #footer>
          <template v-if="!stopDialog.closing">
            <el-button @click="stopDialog.visible = false">{{ stopDialog.planNext ? '取消' : '继续录制' }}</el-button>
            <el-button type="danger" @click="confirmStop">{{ stopDialog.confirm }}</el-button>
          </template>
          <div v-else class="stop-foot">
            <span v-if="!stopDialog.timedOut">请稍候，窗口会自动关闭</span>
            <span v-else>可以直接点窗口右上角的 ×</span>
          </div>
        </template>
      </el-dialog>
    </div>

    <!-- AI 执行用例（最小试跑）：把一条用例交给模型，用原生 Playwright 浏览器工具实际走一遍。
         这里只看操作过程和结论，不往录制步骤里写任何东西，也不改工作区文件。 -->
    <el-dialog
      v-model="aiOp.visible"
      class="ai-op-dialog"
      width="min(760px, calc(100vw - 24px))"
      align-center
      append-to-body
      :close-on-click-modal="false"
      @closed="onAiOpClosed"
    >
      <template #header>
        <div class="aiop-head">
          <span class="aiop-title">AI 执行用例</span>
          <span class="aiop-sub">原生浏览器工具试跑 · 步骤面板在屏幕右侧（默认收起，点把手展开）</span>
        </div>
      </template>

      <div class="aiop-body">
        <div v-if="!aiOp.runOnly" class="aiop-form">
          <div class="aiop-mode" role="tablist" aria-label="用例来源">
            <button
              type="button"
              role="tab"
              :aria-selected="aiOp.mode === 'pick'"
              class="aiop-mode-btn"
              :class="{ 'is-on': aiOp.mode === 'pick' }"
              :disabled="aiOpRunning"
              @click="aiOp.mode = 'pick'"
            >选择已有用例</button>
            <button
              type="button"
              role="tab"
              :aria-selected="aiOp.mode === 'custom'"
              class="aiop-mode-btn"
              :class="{ 'is-on': aiOp.mode === 'custom' }"
              :disabled="aiOpRunning"
              @click="aiOp.mode = 'custom'"
            >手动编写</button>
          </div>

          <template v-if="aiOp.mode === 'pick'">
            <div class="aiop-field">
              <div class="aiop-label">测试用例</div>
              <el-select
                v-model="aiOp.caseId"
                filterable
                clearable
                :loading="aiOp.loadingCases"
                :disabled="aiOpRunning"
                placeholder="搜索并选择一条用例"
                class="aiop-select"
              >
                <el-option
                  v-for="item in aiOp.cases"
                  :key="item.id"
                  :label="aiOpCaseLabel(item)"
                  :value="item.id"
                >
                  <div class="aiop-option">
                    <span class="aiop-option-title">{{ item.title }}</span>
                    <span class="aiop-option-meta">{{ item.module }}<template v-if="item.priority"> · {{ item.priority }}</template></span>
                  </div>
                </el-option>
              </el-select>
              <div v-if="aiOp.casesError" class="aiop-error">{{ aiOp.casesError }}</div>
            </div>

            <div v-if="aiOpSelectedCase" :class="['aiop-case', { 'is-editing': aiOp.edit.active }]">
              <template v-if="aiOp.edit.active">
                <div class="aiop-case-head">
                  <span class="aiop-case-title">编辑用例</span>
                </div>
                <div class="aiop-field">
                  <div class="aiop-label">用例标题<span class="aiop-req">*</span></div>
                  <el-input
                    v-model="aiOp.edit.title"
                    maxlength="200"
                    :disabled="aiOp.edit.saving"
                    placeholder="用例标题"
                  />
                </div>
                <div class="aiop-field">
                  <div class="aiop-label">前置条件</div>
                  <el-input
                    v-model="aiOp.edit.preconditions"
                    type="textarea"
                    :rows="2"
                    resize="vertical"
                    :disabled="aiOp.edit.saving"
                    placeholder="可选，例如：已打开登录页并登录成功"
                  />
                </div>
                <div class="aiop-field">
                  <div class="aiop-label">测试步骤<span class="aiop-req">*</span></div>
                  <el-input
                    v-model="aiOp.edit.steps"
                    type="textarea"
                    :rows="5"
                    resize="vertical"
                    :disabled="aiOp.edit.saving"
                    placeholder="一行一步"
                  />
                </div>
                <div class="aiop-field">
                  <div class="aiop-label">预期结果</div>
                  <el-input
                    v-model="aiOp.edit.expected"
                    type="textarea"
                    :rows="2"
                    resize="vertical"
                    :disabled="aiOp.edit.saving"
                    placeholder="可选，例如：保存成功，列表显示新记录"
                  />
                </div>
                <div v-if="aiOp.edit.error" class="aiop-error">{{ aiOp.edit.error }}</div>
                <div class="aiop-case-actions">
                  <el-button size="small" :disabled="aiOp.edit.saving" @click="cancelAiOpCaseEdit">取消</el-button>
                  <el-button size="small" type="primary" :loading="aiOp.edit.saving" @click="saveAiOpCaseEdit">保存修改</el-button>
                </div>
              </template>
              <template v-else>
                <div class="aiop-case-head">
                  <span class="aiop-case-title">用例内容</span>
                  <button
                    type="button"
                    class="aiop-case-edit-btn"
                    :disabled="aiOpRunning"
                    @click="startAiOpCaseEdit"
                  >
                    <el-icon><EditPen /></el-icon>编辑
                  </button>
                </div>
                <div v-if="aiOpCasePre" class="aiop-case-row">
                  <span>前置</span><p>{{ aiOpCasePre }}</p>
                </div>
                <div class="aiop-case-row">
                  <span>步骤</span>
                  <ol v-if="aiOpCaseSteps.length">
                    <li v-for="(step, index) in aiOpCaseSteps" :key="index">{{ step }}</li>
                  </ol>
                  <p v-else>（这条用例没有提供步骤）</p>
                </div>
                <div v-if="aiOpCaseExpected" class="aiop-case-row">
                  <span>预期</span><p>{{ aiOpCaseExpected }}</p>
                </div>
              </template>
            </div>
          </template>

          <template v-else>
            <div class="aiop-field">
              <div class="aiop-label">用例标题<span class="aiop-req">*</span></div>
              <el-input
                v-model="aiOp.custom.title"
                maxlength="200"
                :disabled="aiOpRunning"
                placeholder="例如：登录后修改 APN 配置"
              />
            </div>
            <div class="aiop-field">
              <div class="aiop-label">前置条件</div>
              <el-input
                v-model="aiOp.custom.preconditions"
                type="textarea"
                :rows="2"
                resize="vertical"
                :disabled="aiOpRunning"
                placeholder="可选，例如：已打开登录页并登录成功"
              />
            </div>
            <div class="aiop-field">
              <div class="aiop-label">测试步骤<span class="aiop-req">*</span></div>
              <el-input
                v-model="aiOp.custom.steps"
                type="textarea"
                :rows="5"
                resize="vertical"
                :disabled="aiOpRunning"
                placeholder="一行一步，例如：&#10;1. 打开配置管理页面&#10;2. 点击新增按钮&#10;3. 填写名称并保存&#10;4. 确认列表中出现新记录"
              />
            </div>
            <div class="aiop-field">
              <div class="aiop-label">预期结果</div>
              <el-input
                v-model="aiOp.custom.expected"
                type="textarea"
                :rows="2"
                resize="vertical"
                :disabled="aiOpRunning"
                placeholder="可选，例如：保存成功，列表显示新记录"
              />
            </div>
          </template>

          <div class="aiop-grid">
            <div class="aiop-field">
              <div class="aiop-label">起始地址</div>
              <el-input
                v-model="aiOp.baseUrl"
                placeholder="http://127.0.0.1:8080/login"
                :disabled="aiOpRunning"
                clearable
              />
            </div>
            <div class="aiop-field">
              <div class="aiop-label">模型</div>
              <div :class="['aiop-static', { 'is-empty': !config.model }]">
                {{ config.model || '未选择（请先在配置里选择模型）' }}
              </div>
            </div>
          </div>
        </div>

        <div v-if="aiOp.error" class="aiop-error aiop-error-box">{{ aiOp.error }}</div>

        <div v-if="aiOp.run" class="aiop-run">
          <div class="aiop-run-head">
            <div class="aiop-run-status">
              <span :class="['aiop-dot', aiOpStatusTone]"></span>
              <span>{{ aiOpStatusText }}</span>
              <span class="aiop-run-meta">{{ aiOp.run.case?.title || '' }}</span>
            </div>
            <div class="aiop-run-actions">
              <el-button v-if="aiOpRunning" size="small" :loading="aiOp.cancelling" @click="cancelAiOp">停止</el-button>
            </div>
          </div>

          <div v-if="aiOpResult" class="aiop-result" :class="aiOpResult.ok ? 'is-ok' : 'is-bad'">
            <div class="aiop-result-head">
              <span class="aiop-result-mark">{{ aiOpResult.ok ? '✓' : '×' }}</span>
              <span>{{ aiOpResult.ok ? 'AI 判断用例通过' : 'AI 判断用例未通过' }}</span>
            </div>
            <p v-if="aiOpResult.summary" class="aiop-result-summary">{{ aiOpResult.summary }}</p>
            <p v-if="aiOpResult.error" class="aiop-result-error">{{ aiOpResult.error }}</p>
            <div v-if="aiOpResultSteps.length" class="aiop-steps">
              <div v-for="(step, index) in aiOpResultSteps" :key="index" class="aiop-step">
                <span :class="['aiop-step-tag', 'is-' + step.status]">{{ aiOpStepStatus(step.status) }}</span>
                <div class="aiop-step-main">
                  <div class="aiop-step-text">{{ step.no }}. {{ step.text }}</div>
                  <div v-if="step.actual" class="aiop-step-actual">{{ step.actual }}</div>
                </div>
              </div>
            </div>
          </div>
          <div v-else-if="aiOp.run.final_text && !aiOpRunning" class="aiop-final">{{ aiOp.run.final_text }}</div>

          <div class="aiop-timeline">
            <div class="aiop-timeline-head">
              <span>操作过程</span>
              <span class="aiop-timeline-count">{{ aiOpEvents.length }} 条</span>
            </div>
            <div v-if="!aiOpEvents.length" class="aiop-empty">
              {{ aiOpRunning ? 'AI 正在打开页面并观察…' : '这次执行没有可显示的操作记录' }}
            </div>
            <div v-else class="aiop-events">
              <div v-for="(event, index) in aiOpEvents" :key="event.id || index" class="aiop-event">
                <template v-if="event.kind === 'tool'">
                  <div class="aiop-event-head">
                    <span :class="['aiop-event-status', 'is-' + event.status]"></span>
                    <span class="aiop-event-tool">{{ aiOpToolLabel(event.tool) }}</span>
                    <span class="aiop-event-title">{{ event.title || '—' }}</span>
                  </div>
                  <div v-if="event.output" class="aiop-event-output">{{ event.output }}</div>
                </template>
                <div v-else class="aiop-event-text">{{ event.text }}</div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <div class="aiop-foot">
          <span class="aiop-foot-hint">{{ aiOp.runOnly ? (aiOpRunning ? 'AI 正在真实浏览器窗口中操作，可在右上角停止。' : '本次执行已结束。') : '会打开一个真实浏览器窗口，请留意页面上的 AI 操作。' }}</span>
          <div class="aiop-foot-actions">
            <el-button
              v-if="aiOp.mode === 'custom' && !aiOpRunning && !aiOp.runOnly"
              size="small"
              :disabled="!aiOpCanSave"
              @click="openAiOpSave"
            >保存为用例</el-button>
            <el-button
              v-if="aiOp.runOnly && !aiOpRunning"
              size="small"
              @click="aiOp.runOnly = false"
            >修改用例</el-button>
            <el-button size="small" @click="aiOp.visible = false">关闭</el-button>
            <el-button
              v-if="!aiOpRunning"
              size="small"
              type="primary"
              :loading="aiOp.starting"
              :disabled="!aiOpCanStart"
              @click="startAiOp"
            >{{ aiOp.run ? '重新执行' : '开始执行' }}</el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 保存手动编写的用例：必须挂到项目和迭代下；没有时可以直接输入新名称新建。 -->
    <el-dialog
      v-model="aiOp.save.visible"
      class="ai-op-dialog"
      width="min(480px, calc(100vw - 24px))"
      align-center
      append-to-body
      :close-on-click-modal="false"
    >
      <template #header>
        <div class="aiop-head">
          <span class="aiop-title">保存为用例</span>
          <span class="aiop-sub">写入用例库，之后可在「测试用例」里查看和编辑</span>
        </div>
      </template>

      <div class="aiop-body">
        <div class="aiop-field">
          <div class="aiop-label">所属项目<span class="aiop-req">*</span></div>
          <el-select
            v-model="aiOp.save.project"
            filterable
            allow-create
            default-first-option
            clearable
            :loading="aiOp.save.loading"
            :disabled="aiOp.save.saving"
            placeholder="选择项目，或输入新名称后按回车新建"
            class="aiop-select"
            @change="onAiOpSaveProjectChange"
          >
            <el-option
              v-for="item in aiOp.save.projects"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
          <div class="aiop-save-hint">列表里没有？直接输入项目名称并按回车即可新建。</div>
        </div>

        <div class="aiop-field">
          <div class="aiop-label">所属迭代<span class="aiop-req">*</span></div>
          <el-select
            v-model="aiOp.save.sprint"
            filterable
            allow-create
            default-first-option
            clearable
            :loading="aiOp.save.loadingSprints"
            :disabled="!aiOp.save.project || aiOp.save.saving"
            placeholder="选择迭代，或输入新名称后按回车新建"
            class="aiop-select"
          >
            <el-option
              v-for="item in aiOp.save.sprints"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
          <div class="aiop-save-hint">列表里没有？直接输入迭代名称并按回车即可新建。</div>
        </div>

        <div class="aiop-field">
          <div class="aiop-label">模块（可选）</div>
          <el-input
            v-model="aiOp.save.module"
            maxlength="100"
            :disabled="aiOp.save.saving"
            placeholder="例如：登录、配置管理"
          />
        </div>

        <div v-if="aiOp.save.error" class="aiop-error aiop-error-box">{{ aiOp.save.error }}</div>
      </div>

      <template #footer>
        <div class="aiop-foot">
          <span class="aiop-foot-hint">保存后直接出现在测试用例列表，不需要再审批。</span>
          <div class="aiop-foot-actions">
            <el-button size="small" :disabled="aiOp.save.saving" @click="aiOp.save.visible = false">取消</el-button>
            <el-button size="small" type="primary" :loading="aiOp.save.saving" @click="saveAiOpCase">保存</el-button>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Aim, ArrowDown, ArrowRight, ArrowUp, Box, CaretRight, CircleCheck, Clock, Close, Connection, Delete, Document, Download, EditPen, Files, FolderOpened, Loading, MagicStick, MoreFilled, Plus, Pointer, Refresh, Search, Setting, Tickets, Timer, Unlock, VideoCamera, VideoPause, VideoPlay } from '@element-plus/icons-vue'
import Sortable from 'sortablejs'
import api from '../api'
import PathPickerDialog from '../components/PathPickerDialog.vue'
import ApiStepDialog from '../components/ApiStepDialog.vue'
import StepInsertMenu from '../components/StepInsertMenu.vue'
import ModelParamsDialog from '../components/ModelParamsDialog.vue'
import { useTheme } from '../composables/useTheme'

// 面板 / 嵌入外壳是独立的浏览器窗口，拿不到主窗口的 localStorage —— 开始录制时
// 得把当前主题一起送过去，否则那边只能按系统偏好猜，深色会变浅色。
const { theme: appTheme, palette: appPalette } = useTheme()

// 与后端保持一致的常量（backend/app/services/recording/intent.py、locators.py）
// short 用于配置区的分段控制器：两个取值要在一行里放下，全称太长会把分段挤成两行。
const FRAMEWORKS = [
  { value: 'robot-selenium', label: 'Robot Framework（SeleniumLibrary）', short: 'Robot Framework' },
  { value: 'playwright-ts', label: 'Playwright TypeScript', short: 'Playwright TS' }
]
// 「不在了」用两个类型表达，不要用 hidden：查询后验证数据消失时，文字版不用拾取、
// 元素版更准（不受筛选条件回显干扰），而 hidden 要求元素先存在。
const ASSERT_TYPES = ['visible', 'hidden', 'absent', 'text_contains', 'text_equals', 'value_equals', 'enabled', 'url_contains', 'page_text_contains', 'page_text_not_contains', 'row_match', 'values_match']
// 行范围：任意一行（默认，抗插队/分页）、只认首行（最新一条）、自定义第几行。
// custom 用在「表里就固定这几条、我认第 2 行」的场景：any 会放宽到全表，first 又对不上。
const ROW_SCOPES = [
  { value: 'any', label: '任意一行' },
  { value: 'first', label: '首行' },
  { value: 'custom', label: '自定义' }
]
// 时间列规则：和后端 ir.TIME_MODES 一致。判定在回放时按当前时间做，
// 录到的具体时间戳只用来认出是哪一列，不写进断言。
const TIME_MODES = [
  { value: 'recent', label: '最近 N 分钟' },
  { value: 'today', label: '今天' },
  { value: 'format', label: '格式正确' }
]
const TIME_FORMATS = ['YYYY-MM-DD HH:mm:ss', 'YYYY-MM-DD HH:mm', 'YYYY/MM/DD HH:mm:ss', 'YYYY-MM-DD']
// local 是表单内部哨兵：落库时转成空串（= 运行机器的本地时区）。
const TIME_TIMEZONES = [
  { value: 'local', label: '本机时区' },
  { value: 'UTC', label: 'UTC' },
  { value: '+08:00', label: '+08:00' }
]
// 合并前的老类型 wait_visible / wait_hidden 只会从历史数据里读到，不再出现在下拉里，
// 落到表单时由 LEGACY_WAIT 拆成 visible / hidden + 「允许等待」。
const SLEEP_TYPES = ['sleep']
const NEEDS_TARGET = new Set(['visible', 'hidden', 'absent', 'text_contains', 'text_equals', 'value_equals', 'enabled', 'wait_visible', 'wait_hidden', 'values_match'])
const NEEDS_VALUE = new Set(['text_contains', 'text_equals', 'value_equals', 'url_contains', 'page_text_contains', 'page_text_not_contains'])
// 「是不是等待」不再看类型，而是看有没有给最长等待：给了就等到成立，没给就是立即判定。
const MAX_WAIT_SECONDS = 3600
const MAX_POLL_INTERVAL = 300
const MAX_SLEEP_SECONDS = 60
const INTENT_LABELS = {
  visible: '元素可见', hidden: '元素隐藏', absent: '元素不存在',
  text_contains: '文字包含', text_equals: '文字等于',
  value_equals: '值等于', enabled: '元素可用', url_contains: '地址包含',
  page_text_contains: '页面包含文字', page_text_not_contains: '页面不含文字',
  wait_visible: '等待出现', wait_hidden: '等待消失', sleep: '固定等待',
  page_ready: '等待加载', row_match: '表格行包含', values_match: '两值比较'
}
// 「等待加载」的三档，与后端 ir.READY_STATES 一一对应。默认 load：
// 用户说的「页面加载完」就是 window.onload，图片样式脚本都就绪那一档。
// 分段里只放短名（面板只有 420~600px），全名和解释放在下面那行 note 里。
const READY_STATES = [
  { value: 'load', label: 'load', note: 'load：等 onload，图片、样式、脚本全部就绪' },
  { value: 'domcontentloaded', label: 'DOM', note: 'domcontentloaded：只等 HTML 解析完，不等图片等资源' },
  { value: 'networkidle', label: 'idle', note: 'networkidle：等网络空闲 500ms，有轮询接口的页面容易等满超时' }
]
const READY_LABELS = { load: '整页加载完', domcontentloaded: 'HTML 解析完', networkidle: '网络空闲' }
const READY_TIMEOUT_DEFAULT = 15
const STEP_LABELS = {
  goto: '打开页面', reload: '刷新', click: '点击', fill: '输入', select: '选择', press: '按键',
  dialog: '弹窗', new_page: '新标签页', call: '动作', close: '关闭浏览器',
  assert: '断言', wait: '等待', sleep: '固定等待', slider: '滑块验证', captcha: '验证码识别',
  upload: '文件操作', download: '文件操作', capture: '提取变量', request: '接口'
}
// 动作调用用紫色系（kind-action 在样式里单独定义）：它不是一种操作，
// 而是「一串操作的入口」，跟任何一种原子步骤共色都会让人误读。
const STEP_TONES = { goto: 'info', reload: 'warning', click: 'primary', fill: 'primary', select: 'primary', press: 'primary', dialog: 'warning', new_page: 'info', assert: 'success', wait: 'warning', sleep: 'danger', call: 'action', slider: 'warning', captcha: 'warning', upload: 'primary', download: 'primary', close: 'danger', capture: 'success', request: 'action' }
const STATE_LABELS = {
  idle: '未开始', starting: '启动中', recording: '录制中', stopping: '停止中', stopped: '已停止',
  cancelled: '已取消', failed: '失败', idle_timeout: '超时已停止', closed: '浏览器已关闭'
}
const STORAGE_KEY = 'autocase.recording.config'
// 与后端 locators.py 保持一致：Playwright 与 RF 两组的优先级，以及结构定位（需标黄）。
// test_attr 是 data-test / data-qa / data-cy 等测试钩子；id/name 是稳定属性；
// alt 是图片语义名称，title 是提示性属性（放在 placeholder 之后、裸 role 之前）。
const PW_ORDER = ['testid', 'test_attr', 'id', 'name', 'role', 'row_scoped', 'label', 'alt',
  'placeholder', 'title', 'role_bare', 'text', 'class_part', 'id_loose', 'css']
// rf_row_scoped 排在 rf_xpath / rf_text_leaf 之后：它本身是用文本 xpath 组出来的，
// 只有「文本在页面上不唯一」时才比裸文本强，不能压过一条本来就唯一的语义定位。
// rf_title 排在文本候选之后、行锚定之前：title 是提示性属性，比可见文本弱，但比只靠行文本直接。
// rf_class_part 是 class 里剥掉构建哈希的名字（_itemMenu_）：比文本弱，但比 css 结构路径强。
// rf_num_wild 是「文本里的数字换成通配」的版本（916终端总数 → 只认终端总数），
// 比原样文本耐得住数据更新，但不如 class 名字直接，所以让 class 先出。
// rf_id_loose 是「带数字、分不清是业务键还是自增序号」的 id，排在语义文本 / 行锚定 /
// class / 通配文本之后，只比结构 css 优先；框架明确的动态 id（input-v-153 等）直接丢弃。
// 要按 id 走，用户在「定位详情」里手选即可。
const RF_ORDER = ['rf_testid', 'rf_test_attr', 'rf_id', 'rf_name', 'rf_aria', 'rf_label', 'rf_alt',
  'rf_xpath', 'rf_text_leaf', 'rf_title', 'rf_row_scoped', 'rf_class_part', 'rf_num_wild',
  'rf_id_loose', 'rf_css']
const FRAGILE_KINDS = ['css', 'rf_css']
// 文本里写着会变的数字（916终端总数），排序时沉到结构化候选之后。
// 和后端 locators.prefer_key 是同一套规则，两边差一条就会「弹窗说用 A、脚本写 B」。
const VOLATILE_FLOOR = { 'robot-selenium': 'rf_num_wild', 'playwright-ts': 'class_part' }

const config = reactive(loadConfig())

// ---- 录制起始地址：协议下拉 + 最近使用地址 ----
// config.baseUrl 始终保存完整 URL（后端/生成链路都依赖它），编辑态拆成协议和地址两段。
const RECENT_URL_KEY = 'autocase.recording.recentUrls'
const MAX_RECENT_URLS = 8

function parseBaseUrl(value) {
  const text = String(value || '').trim()
  const match = text.match(/^(https?):\/\/(.*)$/i)
  if (match) return { scheme: match[1].toLowerCase(), rest: match[2] }
  return { scheme: '', rest: text }
}

function loadRecentUrls() {
  try {
    const raw = JSON.parse(localStorage.getItem(RECENT_URL_KEY) || '[]')
    if (!Array.isArray(raw)) return []
    const seen = new Set()
    const out = []
    for (const item of raw) {
      const url = String(item || '').trim()
      if (!/^https?:\/\//i.test(url) || seen.has(url)) continue
      seen.add(url)
      out.push(url)
      if (out.length >= MAX_RECENT_URLS) break
    }
    return out
  } catch {
    return []
  }
}

const recentUrls = ref(loadRecentUrls())
const baseUrlSchemeFallback = ref('https')

watch(() => config.baseUrl, (value) => {
  const match = String(value || '').trim().match(/^(https?):\/\//i)
  if (match) baseUrlSchemeFallback.value = match[1].toLowerCase()
}, { immediate: true })

const baseUrlScheme = computed({
  get() {
    return parseBaseUrl(config.baseUrl).scheme || baseUrlSchemeFallback.value
  },
  set(scheme) {
    const next = scheme === 'http' ? 'http' : 'https'
    baseUrlSchemeFallback.value = next
    const { rest } = parseBaseUrl(config.baseUrl)
    config.baseUrl = rest ? `${next}://${rest}` : ''
  },
})

const baseUrlRest = computed({
  get() {
    return parseBaseUrl(config.baseUrl).rest
  },
  set(value) {
    const text = String(value || '')
    const match = text.trim().match(/^(https?):\/\/(.*)$/i)
    const scheme = match ? match[1].toLowerCase() : baseUrlScheme.value
    const rest = match ? match[2] : text
    if (match) baseUrlSchemeFallback.value = scheme
    config.baseUrl = rest.trim() ? `${scheme}://${rest.trim()}` : ''
  },
})

function saveRecentUrls() {
  try {
    localStorage.setItem(RECENT_URL_KEY, JSON.stringify(recentUrls.value))
  } catch {
    // 隐私模式或存储被禁用时忽略，只影响地址下拉。
  }
}

function rememberRecentUrl(value) {
  const url = String(value || '').trim()
  if (!/^https?:\/\//i.test(url)) return
  const next = [url, ...recentUrls.value.filter(item => item !== url)].slice(0, MAX_RECENT_URLS)
  if (next.length === recentUrls.value.length && next.every((item, index) => item === recentUrls.value[index])) return
  recentUrls.value = next
  saveRecentUrls()
}

// 刚聚焦时输入框里是当前地址，按它过滤会把其他历史地址全藏掉；这一次先列出全部，
// 之后用户真正输入时再按关键字过滤。
let baseUrlShowAllRecent = false

function onBaseUrlFocus() {
  baseUrlShowAllRecent = true
}

function fetchBaseUrlSuggestions(query, callback) {
  const needle = baseUrlShowAllRecent ? '' : String(query || '').trim().toLowerCase()
  baseUrlShowAllRecent = false
  const items = recentUrls.value
    .filter(url => !needle || url.toLowerCase().includes(needle))
    .map(url => ({ value: url }))
  callback(items)
}

function onPickRecentUrl(item) {
  if (item && item.value) rememberRecentUrl(item.value)
  endEdit()
}

// 首次打开时把当前配置里的地址也收进最近使用，避免刚上线时下拉是空的。
rememberRecentUrl(config.baseUrl)

// 配置不再常驻占一栏：页头一颗按钮打开右侧抽屉，字段一个没少。
// 地址和工作区是开始录制的前提，缺一项就把按钮做成主色，先把人引过去。
const configOpen = ref(false)
const configReady = computed(
  () => !!String(config.baseUrl || '').trim() && !!String(config.workspace || '').trim()
)

// ---- 配置行：默认只读，点开才就地展开 ----
// 六个输入框常驻会把 400px 的侧栏塞成注册表单；默认只显示「值」，
// 点某一行才换成输入框。只记一个字段名，同一时刻只允许一行处于编辑态。
const cfgEditing = ref(null)
const cfgEditRefs = {}
function setEditRef(name, el) {
  if (el) cfgEditRefs[name] = el
}
async function beginEdit(name) {
  cfgEditing.value = name
  // el-input 的 focus() 要等它真的挂上去；同一 tick 里调用会打在旧 DOM 上。
  await nextTick()
  cfgEditRefs[name]?.focus?.()
}
function endEdit() {
  if (cfgEditing.value === 'baseUrl') rememberRecentUrl(config.baseUrl)
  cfgEditing.value = null
}
// 两种「围绕录制」的布局：
// - panel=1：split 模式下的独立面板窗口，后端用 CDP 和被测页面左右并排；
// - embed=1：嵌入模式，本页就是唯一窗口，左边 iframe 加载 target，右边是编排面板。
const route = useRoute()
const router = useRouter()
const panelMode = computed(() => route.query.panel === '1')
const embedMode = computed(() => route.query.embed === '1')
const compactMode = computed(() => panelMode.value || embedMode.value)
// 悬浮面板：被测页面占满整屏，本窗口作为置顶窄条浮在右侧。
// 只有「独立面板窗口 + 后端确认走悬浮」时才成立；嵌入模式仍是同一个窗口里的分栏。
const panelFloat = computed(() => panelMode.value && !!(session.value && session.value.panel_float))
// 收起态：后端把整扇面板窗口挪到屏幕右缘外，只剩 36 CSS 露在屏上，那一条就是把手。
// 以后端为准（snapshot.panel_hidden），本地只做即时反馈——点完不必等下一次轮询才变窄。
const panelHidden = ref(false)
const panelHandle = computed(() => panelMode.value && panelHidden.value)
// 谁负责弹「定位确认」。并排模式下面板窗口才是录制主界面，主配置页只是同一份会话的
// 另一个视图：两个窗口都在轮询、都跑 trackLocConfirm，不加这个判断就会出现
// 「面板先弹一次、配置页再弹一次」。没有面板窗口时（纯主窗口 / 嵌入模式）由本窗口弹。
const locOwner = computed(() => {
  if (panelMode.value || embedMode.value) return true
  return !(session.value && session.value.panel)
})
// 主配置页不弹窗，但不能让人以为「什么都没发生」：面板被别的窗口盖住时，
// 至少这里能看到还有几条待确认。计数直接读步骤状态，面板处理完会自动归零，
// 不依赖本地队列（否则会留下已经处理过的旧条目）。
const locPendingOnPanel = computed(() =>
  locOwner.value ? 0 : steps.value.filter(s => needsLocConfirm(s, true)).length)

// 并排时两个窗口的标题栏是唯一能分清「哪扇是面板」的地方：被测那扇叫目标站的名字，
// 长得又都是 Chromium，不区分的话 Alt+Tab 全靠猜。
watch([panelMode, embedMode], ([panel, embed]) => {
  document.title = panel ? 'AutoCase 录制面板'
    : (embed ? 'AutoCase 录制' : 'AutoCase - AI测试用例生成工具')
}, { immediate: true })
const targetUrl = computed(() => (typeof route.query.target === 'string' ? route.query.target : ''))
const configExpanded = ref(false)
// 标题条只放状态词：窄面板里「录制中 · 192.168.123.135」会被挤成两行，完整标题留给 title。
const panelState = computed(() => {
  if (!compactMode.value) return ''
  if (paused.value && isRecording.value) return '已暂停'
  return STATE_LABELS[session.value?.status || 'idle'] || '录制'
})

const panelTitle = computed(() => {
  if (!compactMode.value) return ''
  const base = paused.value && isRecording.value
    ? '已暂停'
    : (STATE_LABELS[session.value?.status || 'idle'] || '录制')
  return targetUrl.value ? `${base} · ${shortHost(targetUrl.value)}` : base
})
const modelOptions = ref([])
// `opencode/*` 是 opencode 自带的免费试用模型：不用配 key，永远排在 `opencode models`
// 的第一行。它们不是用户选出来的，只是「没模型就取列表第一个」那套兜底逻辑的残值——
// 生成时拿它跑也不稳。所以只要不是用户亲手选的，就换成设置页里的默认模型。
const BUILTIN_MODEL_PREFIX = 'opencode/'

function isBuiltinModel(ref) {
  return String(ref || '').startsWith(BUILTIN_MODEL_PREFIX)
}

/** 挑一个能当默认的：配置里的全局默认优先，其次列表里第一个非内置模型。 */
function pickDefaultModel(defaultRef) {
  const values = modelOptions.value.map(item => item.value)
  if (defaultRef && values.includes(defaultRef)) return defaultRef
  const first = modelOptions.value.find(item => !isBuiltinModel(item.value))
  return first ? first.value : ''
}

/**
 * 把「默认模型」落到配置里。
 *
 * 只在两种情况下动手：还没选过任何模型，或者当前值是内置免费模型（自动兜底的残值）。
 * 用户亲手选过的值一律不动——哪怕他选的就是免费模型，那也是他的决定。
 */
function applyDefaultModel(defaultRef) {
  if (config.modelSource === 'user' && config.model) return
  if (config.model && !isBuiltinModel(config.model)) return
  const picked = pickDefaultModel(defaultRef)
  if (picked) config.model = picked
}

/** 模型下拉里选完：记下「这是用户定的」，以后再换默认值也不能冲掉它。 */
function onModelChange(value) {
  config.modelSource = value ? 'user' : 'auto'
  endEdit()
}
// 模型参数弹窗。参数只作用于生成 / AI 分组，滑块那条链路有自己的一套。
const modelParamsVisible = ref(false)

function openModelParams() {
  if (!config.model) return ElMessage.warning('请先选择模型')
  if (!config.model.includes('/')) return ElMessage.warning('模型引用应形如「服务/模型」，请重新选择')
  modelParamsVisible.value = true
}
const detect = ref(null)
const detecting = ref(false)
const driverDownloading = ref(false)

// 下载与本机 Chrome 同版本的 chromedriver 到机器级共享缓存；成功后重跑一次检测。
async function downloadDriver() {
  const chrome = detect.value?.chrome?.chrome_version || ''
  if (!chrome || driverDownloading.value) return
  driverDownloading.value = true
  try {
    const { data } = await api.downloadRecordingDriver(chrome)
    ElMessage.success(`已下载 chromedriver ${data.version || ''}（共享缓存），重新检测中`)
    await detectWorkspace()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    driverDownloading.value = false
  }
}
// 高级设置（Python 解释器）默认收起：绝大多数工作区能自动找到 .venv。
const showAdvanced = ref(false)

// 面板宽度可拖拽调整；收起后 left iframe 吃掉几乎整个窗口。
// 键带 v2：v1 里存的是 686（用户按老口径拖出来的），并排后占 47% 太宽；
// 换键让新默认 520 立刻生效，不用让用户自己去清 localStorage。
const PANEL_WIDTH_KEY = 'autocase.recording.panelWidth.v2'
const TALL_PANEL_WIDTH = 520
const panelCollapsed = ref(false)
const panelWidth = ref(loadPanelWidth())
const resizing = ref(false)

// 步骤行一律完整显示：拖拽、编辑、更多、删除全在。
// 上移 / 下移已收进「更多」菜单（拖编号排序更快，它们只在精确挪一步时用），
// 常驻图标从六个减到三个，宽度还给标题——面板窄时标题才不会被劈成两行。
// stepsCollapsed 保留成恒 false 的开关位：.is-lean 的行内边距样式还在，将来要恢复行精简只改这一行。
const stepsCollapsed = ref(false)

// 面板最宽 900，同时保证被测页面至少还剩 900（页面优先，面板让位）。
function maxPanelWidth() {
  return Math.max(340, Math.min(900, window.innerWidth - 900))
}

function loadPanelWidth() {
  try {
    const saved = Number(localStorage.getItem(PANEL_WIDTH_KEY))
    if (saved >= 340 && saved <= 900) return saved
  } catch {
    // 隐私模式下读不到，用默认值。
  }
  return TALL_PANEL_WIDTH
}

function startResize(event) {
  // 行精简态不允许拖拽（现在恒展开，留着防回归）：那种宽度由开关控制，拖到一半元素会被挤变形。
  if (stepsCollapsed.value) return
  event.preventDefault()
  const handle = event.currentTarget
  // 指针一旦移到 iframe 上方，事件就进了 iframe 的文档，父窗口收不到。
  // 所以用 pointer capture 把 pointermove 固定在手柄上，并在拖动期间禁用 iframe 的命中测试。
  try {
    handle.setPointerCapture(event.pointerId)
  } catch {
    // 拿不到 capture 时靠下面的 pointer-events 兜底
  }
  resizing.value = true
  const move = (e) => {
    // 面板最宽 900，同时保证被测页面至少还剩 900（页面优先，面板让位）。
    const room = Math.max(340, Math.min(900, window.innerWidth - 900))
    panelWidth.value = Math.min(Math.max(window.innerWidth - e.clientX, 340), room)
  }
  const stop = () => {
    resizing.value = false
    handle.removeEventListener('pointermove', move)
    handle.removeEventListener('pointerup', stop)
    handle.removeEventListener('pointercancel', stop)
    try {
      localStorage.setItem(PANEL_WIDTH_KEY, String(panelWidth.value))
    } catch {
      // 忽略持久化失败
    }
  }
  handle.addEventListener('pointermove', move)
  handle.addEventListener('pointerup', stop)
  handle.addEventListener('pointercancel', stop)
}

function shortHost(url) {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

function applyPanelQuery() {
  if (!compactMode.value) return
  const query = route.query
  // 外壳/面板可能是新的浏览器 profile，localStorage 为空，只能靠后端带过来的参数预填。
  if (typeof query.model === 'string' && query.model) {
    config.model = query.model
    // 带过来的是开始录制那一刻主面板上的值，算用户意志；但内置免费模型除外，
    // 那多半也是主面板「没选过就取第一个」留下的残值，交给默认模型逻辑换掉。
    if (!isBuiltinModel(query.model)) config.modelSource = 'user'
  }
  if (typeof query.workspace === 'string' && query.workspace) config.workspace = query.workspace
  if (typeof query.framework === 'string' && FRAMEWORKS.some(item => item.value === query.framework)) {
    config.framework = query.framework
    // 面板 URL 里的框架是「开始录制那一刻用户选的那个」，属于用户意志：挂载后不许被检测改掉。
    config.frameworkSource = 'user'
  }
  // 目标文件/标题/解释器也必须在开始录制时带过来：录制窗口是独立 profile，
  // 用户在主窗口填的这三项不会出现在这里；目标文件为空时生成按钮会一直不可用。
  if (typeof query.target_path === 'string' && query.target_path) config.targetPath = query.target_path
  if (typeof query.title === 'string' && query.title) config.title = query.title
  if (typeof query.python === 'string' && query.python) config.python = query.python
  const startUrl = typeof query.base_url === 'string' ? query.base_url : ''
  const target = typeof query.target === 'string' ? query.target : ''
  const filled = startUrl || target
  if (filled) config.baseUrl = filled
}
applyPanelQuery()

/**
 * 从记录页「去生成任务书」过来时，把存档里的配置补进来。
 *
 * 步骤本身由后端 `restore_only` 装好了（别名预占、分组、定位 spec 重建都在那边），
 * 前端只补「生成要用到的输入」：工作区、框架、目标文件、模型、名称。
 * 少了这一段，步骤是新的、配置还是上一轮的，生成会写到别的仓库去。
 */
async function applyLoadedDraft() {
  const id = typeof route.query.draft === 'string' ? route.query.draft : ''
  if (!id) return
  try {
    const { data } = await api.getRecordingDraft(id)
    if (data.workspace) config.workspace = data.workspace
    if (data.framework && FRAMEWORKS.some(item => item.value === data.framework)) {
      config.framework = data.framework
      // 存档里的框架是「录制时选的那个」，属于用户意志：别让挂载后的工作区检测改掉。
      config.frameworkSource = 'user'
    }
    config.targetPath = data.target_path || ''
    if (data.title) config.title = data.title
    // 草稿里的模型是「录制当时的配置快照」。如果它只是自动兜底选中的内置免费模型
    // （opencode/big-pickle 这类），就别恢复它——让下面按默认模型重新落一个。
    if (data.model && !isBuiltinModel(data.model)) {
      config.model = data.model
      config.modelSource = 'user'
    }
    if (data.python) config.python = data.python
    if (data.base_url) config.baseUrl = data.base_url
  } catch {
    // 拿不到配置就用手上这份：步骤已经在了，至少还能点生成。
  }
  // 清掉地址栏参数：刷新时不该再按 ?draft= 覆盖一次用户随后的修改。
  router.replace({ path: '/recording' })
}

const session = ref(null)
// 上一次从会话里补进 config.title 的那个名字。只用来判断「标题还是我补的那个、没被用户改过」，
// 不是给界面展示的——补进来的名字被改过之后，后续轮询就不许再覆盖它。
let draftTitleSynced = ''
const starting = ref(false)
const stopping = ref(false)
// 已经有步骤时点「开始」：先问一句保留还是覆盖，别默默清空。
const startChoice = reactive({ visible: false })
// 停止弹窗：确认 → 原地转圈 → 收尾完成 / 窗口消失。closing 时不允许关闭。
const stopDialog = reactive({
  visible: false,
  closing: false,
  timedOut: false,
  title: '',
  message: '',
  confirm: '',
  // 面板里点的是「去生成任务书」：停止只是顺带，弹窗收尾的文案要按这个目的说，
  // 别让人以为这次点的是普通停止。embed 模式不会走这条。
  planNext: false
})
let stopDialogTimer = null
const closingBrowser = ref(false)
// 插入「刷新页面」用的是命令通道（后端要真的刷一次浏览器），和断言草稿分开计数。
const addingReload = ref(false)
const addingClose = ref(false)
const addingGoto = ref(false)
// 正在复制哪一步（0 = 空闲）。菜单是点击即插入，没有草稿卡挡着，连点会复制出好几条。
const duplicatingStep = ref(0)
const draft = ref(null)
// 表格行断言里每条列条件的稳定 key：用自增值，避免用户在表头下拉里换列时
// v-for 按 name 复用 DOM、输入框里的值跟着串到另一行。
let rowColumnSeq = 0
// 导入文件用的原生 file input：只负责唤起系统选文件，选完立刻把字节传给后端。
const uploadInput = ref(null)
// 刚插入的那一步短暂高亮，用来「指认」插入结果
const flashingNo = ref(0)
let flashTimer = 0
// 生成状态以服务端为准：主界面和录制面板是两个独立窗口，本地 loading 互相看不见，
// 会出现「一边点完，另一边还能点」。localPending 只补位「点击 → 下一次轮询」这一秒。
const localPending = ref(false)
const genError = ref(null)
const genResult = ref(null)
// 正在还原的越界文件：单条时是路径，全部还原时是 '__all__'。
const reverting = ref('')
// 导出生成包（脚本 + 定位资源 + 辅助库）：zip 按工作区相对路径镜像，解压即可覆盖。
const exportingPackage = ref(false)
// 任务书：规划是独立的一次请求，结果留在页面上。写脚本必须从这里点「按此执行」，
// 界面上不再提供「不规划直接写」的入口。
const planState = ref(null)      // { result, sig, at }
const planPending = ref(false)   // 规划请求在飞（服务端进度起来之前补位）
const planError = ref(null)
const planNotes = ref([])        // 用户选中任务书片段写的意见
// 任务书是长文档（表格 + 风险 + 意见），面板只有 420–600 宽、正文还被限高到 200px，
// 塞在里面只能来回滚。所以正文搬到浮层：面板里留一行状态，宽屏里读、右侧拍板。
const planSheetOpen = ref(false)
const planBody = ref(null)
const noteInput = ref(null)
// 选文意见：气泡贴在被选中的那一段下方。anchorId 记「这条意见挂在哪」，
// 用于在步骤行尾显示编号、以及在意见卡上标出「第 3 步」。
const noteComposer = reactive({
  open: false, x: 0, y: 0, above: false,
  quote: '', comment: '', anchorId: '', anchorLabel: ''
})
const flashNoteId = ref(0)
let flashNoteTimer = 0
let noteSeq = 0
// 目录高亮：滚动时算一次，不监听每个 section。
const planActiveSection = ref('style')
let planScrollLockUntil = 0
// 写脚本的方式只分三种，直接由复用条数算，不额外让模型说明。
const planWriteMode = computed(() => {
  const total = planSteps.value.length
  const reuse = planSteps.value.filter(s => s.action === 'reuse').length
  if (!total) return '—'
  if (!reuse) return '全部手写'
  return reuse === total ? '全部复用' : `复用 ${reuse} 步`
})
// 章节是动态的：没有复用 / 没有风险时不占编号，目录和正文用的是同一份。
const planSections = computed(() => {
  const list = []
  if (planSummary.value || planNotDoing.value.length) {
    list.push({ id: 'goal', title: '目标与边界', count: null })
  }
  if (planFiles.value.length) list.push({ id: 'files', title: '改动清单', count: planFiles.value.length })
  list.push({ id: 'style', title: '项目风格', count: null })
  if (planReusable.value.length) list.push({ id: 'reuse', title: '可复用的封装', count: planReusable.value.length })
  list.push({ id: 'steps', title: '逐步做法', count: planSteps.value.length })
  if (planCommands.value.length) list.push({ id: 'commands', title: '验收', count: planCommands.value.length })
  if (planRisks.value.length) list.push({ id: 'risks', title: '风险', count: planRisks.value.length, tone: 'warn' })
  if (planNeeds.value.length) list.push({ id: 'needs', title: '待补文件', count: planNeeds.value.length })
  list.push({ id: 'notes', title: '你的意见', count: planNotes.value.length })
  return list.map((item, index) => ({ ...item, no: String(index + 1).padStart(2, '0') }))
})
function planSecNo(id) {
  const found = planSections.value.find(item => item.id === id)
  return found ? found.no : ''
}
function planSectionOffset(host, id) {
  const el = host.querySelector('#plan-' + id)
  if (!el) return null
  return el.getBoundingClientRect().top - host.getBoundingClientRect().top + host.scrollTop
}
function scrollPlanTo(id) {
  const host = planBody.value
  if (!host) return
  const top = planSectionOffset(host, id)
  if (top === null) return
  // 点目录是我们自己在滚：这段时间别让 onPlanScroll 抢走高亮。
  // 短文档滚不到目标位置时会直接到底，高亮就会跳去最后一节，看着像点错了。
  planScrollLockUntil = Date.now() + 600
  host.scrollTo({ top: Math.max(0, top - 6), behavior: 'smooth' })
  planActiveSection.value = id
}
function onPlanScroll() {
  const host = planBody.value
  if (!host) return
  if (Date.now() < planScrollLockUntil) return
  const sections = planSections.value
  if (!sections.length) return
  // 滚到底就认定最后一节：最后一段往往顶不到视口上沿，否则高亮会一直停在前一节。
  if (host.scrollTop + host.clientHeight >= host.scrollHeight - 4) {
    planActiveSection.value = sections[sections.length - 1].id
    return
  }
  // 40 是给标题上方的留白：标题刚露头就该算「读到这一节了」。
  const line = host.scrollTop + 40
  let current = sections[0].id
  for (const section of sections) {
    const top = planSectionOffset(host, section.id)
    if (top !== null && top <= line) current = section.id
  }
  planActiveSection.value = current
}
function notesOfStep(no) {
  return planNotes.value.filter(note => note.anchorId === 'step-' + no).length
}
function anchorLabelOf(anchorId) {
  if (!anchorId) return ''
  if (anchorId.indexOf('step-') === 0) return '第 ' + anchorId.slice(5) + ' 步'
  const map = {
    goal: '目标与边界', files: '改动清单',
    style: '项目风格', reuse: '可复用的封装', steps: '逐步做法',
    commands: '验收', risks: '风险', needs: '待补文件', notes: '你的意见'
  }
  return map[anchorId] || ''
}
// 调试回放：另开一个**独立窗口**看，录制页和被测 iframe 都不动。
// 之前用 router.push 在同一个标签页跳，嵌入模式的被测页会被直接卸载，
// 退出后只能回到一个没有 iframe 的录制页，看起来像「莫名多了个页面」。
async function openDebugReplay() {
  if (!canReplay.value) {
    ElMessage.info('先暂停录制，再打开调试回放')
    return
  }
  // 浏览器已关（比如停止后又点了关闭浏览器）就没有窗口可挂，退回整页跳转。
  if (session.value && session.value.browser_open) {
    try {
      await api.openReplayWindow({ framework: config.framework })
      ElMessage.success('已在新窗口打开调试回放')
      return
    } catch (error) {
      // 开窗失败不挡功能：退回原来的整页跳转，至少还能看回放。
      ElMessage.warning(`打开独立窗口失败，已在当前页打开：${errorText(error)}`)
    }
  }
  router.push({ path: '/recording/replay', query: { framework: config.framework } })
}

// 回放校验：跑的是内存里的录制 IR，和有没有生成产物无关。
// 停止后随时可跑；暂停时步骤集也不会再变，一样可以跑。
const replaying = ref(false)
const replayResult = ref(null)
const replayOpen = ref(false)

let pollTimer = null
let pollMs = 0
// 页面被 keep-alive 缓存时不该继续打接口；回到页面再恢复。
let pollEnabled = true
let tickTimer = null

// ---- 配置持久化（仅浏览器本地便捷设置，不含敏感信息）----
// targetPath 故意不持久化：它跟具体项目绑定，留着上一次的值等于替用户把路径锁死，
// 下次换个项目还是那个路径，又回到「用户盲填、模型不敢改」的老问题。每次默认留空。
// 执行测试是自动化工具的下一步：生成完代码不用再去项目里敲命令，
// 这里把当前工作区带过去，进去就能挑用例。
function goTestRuns() {
  const workspace = config.workspace.trim()
  router.push({ path: '/recording/runs', query: workspace ? { workspace } : {} })
}

function loadConfig() {
  // frameworkSource 记录「这个框架是谁定的」：'user' = 用户自己点过 / 面板 URL 明确带过来的；
  // 'auto' = 还没人选过，允许工作区检测预填。没有它的话，检测结果会把用户的选择一路覆盖
  // 并写回 localStorage，用户下次进来又是另一个框架。
  // modelSource 同理：'user' = 在下拉里亲手选过模型；'auto' = 从没选过，允许用默认值
  // 顶掉「列表第一项」留下的内置免费模型。
  const defaults = { baseUrl: '', workspace: '', framework: 'robot-selenium', frameworkSource: 'auto', targetPath: '', model: '', modelSource: 'auto', title: '', python: '' }
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}')
    delete saved.targetPath
    saved.frameworkSource = saved.frameworkSource === 'user' ? 'user' : 'auto'
    saved.modelSource = saved.modelSource === 'user' ? 'user' : 'auto'
    return { ...defaults, ...saved }
  } catch {
    return defaults
  }
}

watch(config, (value) => {
  try {
    const rest = { ...value }
    delete rest.targetPath
    localStorage.setItem(STORAGE_KEY, JSON.stringify(rest))
  } catch {
    // 隐私模式或存储被禁用时忽略，页面照常工作。
  }
}, { deep: true })

const targetPlaceholder = computed(() => (config.framework === 'robot-selenium'
  ? '留空由任务书决定，或填 tests/login.robot'
  : '留空由任务书决定，或填 tests/login.spec.ts'))

// ---- 路径选择（浏览工作区目录 / 目标文件）----
// 浏览器拿不到本地绝对路径，所以由后端在 AUTOMATION_WORKSPACE_ROOT 内列目录，前端只填相对路径。
const picker = reactive({ visible: false, mode: 'dir', start: '' })
// 接口步骤弹窗：step 非空是编辑，afterNo 决定新建时插在哪一步之后（null = 末尾）。
// baseUrl 用来把请求池里的完整地址折成相对路径——同源写相对，换域名还能用。
const apiStep = reactive({ visible: false, step: null, afterNo: null, baseUrl: '' })
const workspaceRoot = ref('')
const EXT_BY_FRAMEWORK = { 'robot-selenium': '.robot', 'playwright-ts': '.spec.ts' }
const KNOWN_EXTS = ['.spec.ts', '.test.ts', '.robot', '.resource', '.ts']
const suggestedFileName = computed(() => fileSlug(config.title) || 'recorded_flow')

function fileSlug(text) {
  return String(text || '').trim().replace(/[\\/:*?"<>|\s]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 50)
}

function dirnameOf(path) {
  const parts = String(path || '').trim().split('/')
  parts.pop()
  return parts.join('/')
}

// ---- 目标文件：文件条 + 状态标 ----
// 这一行和其他「标签 + 值」不一样：它是产物落点，要同时回答三件事——
// 写到哪个文件、放在哪个目录、会不会盖掉已有的。所以拆成主副两行，
// 再把「存在性」做成一个状态标，而不是让用户在生成之后才发现覆盖。
const targetPathNormalized = computed(() =>
  String(config.targetPath || '').trim().replace(/\\/g, '/').replace(/^\/+/, ''))

const targetName = computed(() => {
  const rel = targetPathNormalized.value
  if (!rel) return '由任务书决定'
  return rel.split('/').pop() || rel
})

const targetSub = computed(() => {
  const rel = targetPathNormalized.value
  if (!rel) {
    // 后缀跟着框架走，这里显式写出来：框架选错（Robot + .spec.ts）时能当场看见。
    return `按项目约定选目录与文件名 · ${EXT_BY_FRAMEWORK[config.framework] || ''}`
  }
  const dir = dirnameOf(rel)
  return dir ? dir + '/' : '工作区根目录'
})

// 文件是否存在：留空不查；查不到（目录还没建、接口报错）一律当「未知」。
// 不要在查不到时报警——新路径本来就还不存在，网络抖一下也不该变成一条错误。
const targetExists = ref(null)   // true / false / null（未知）
const targetState = computed(() => {
  if (!targetPathNormalized.value) return { tone: 'is-auto', text: '自动' }
  if (targetExists.value === true) return { tone: 'is-warn', text: '已存在 · 写入会覆盖' }
  if (targetExists.value === false) return { tone: 'is-new', text: '新建' }
  return { tone: 'is-plain', text: '已指定' }
})

let targetProbeTimer = 0
let targetProbeSeq = 0
function probeTarget() {
  const workspace = config.workspace.trim()
  const rel = targetPathNormalized.value
  if (!workspace || !rel) {
    targetExists.value = null
    return
  }
  const seq = ++targetProbeSeq
  // 只列目标文件所在的那一层，不递归——够判断同名文件在不在，也不会为了一个状态标扫全仓库。
  // silent：路径所指的目录可能还不存在（用户正准备新建），404 是正常结果，不该刷控制台。
  api.browseAutomationFiles(workspace, dirnameOf(rel), config.framework, { silent: true })
    .then(({ data }) => {
      if (seq !== targetProbeSeq) return          // 路径又改过了，这次结果作废
      const name = rel.split('/').pop()
      targetExists.value = (data.files || []).some(item => item.name === name)
    })
    .catch(() => {
      if (seq === targetProbeSeq) targetExists.value = null
    })
}

// 边打字边查会打出十几次请求：停手 350ms 再查一次。
watch(() => [config.workspace, config.framework, targetPathNormalized.value], () => {
  clearTimeout(targetProbeTimer)
  if (!targetPathNormalized.value) {
    targetExists.value = null
    return
  }
  targetProbeTimer = setTimeout(probeTarget, 350)
}, { immediate: true })

onUnmounted(() => clearTimeout(targetProbeTimer))

function openWorkspacePicker() {
  // 从当前工作区的上级开始浏览，方便对比同级目录。
  picker.mode = 'dir'
  picker.start = dirnameOf(config.workspace.trim())
  picker.visible = true
}

function openTargetPicker() {
  if (!config.workspace.trim()) {
    ElMessage.warning('请先选择工作区，再选择目标文件')
    return
  }
  picker.mode = 'file'
  picker.start = dirnameOf(config.targetPath.trim())
  picker.visible = true
}

function onRootLoaded({ root }) {
  workspaceRoot.value = root || ''
}

function onPathSelected({ path }) {
  if (picker.mode === 'dir') {
    const changed = path !== config.workspace.trim()
    config.workspace = path
    if (changed) detect.value = null
    // 目标文件不再按目录名自动猜：留空就是「让任务书按项目约定定」，
    // 偷偷填一个 tests/xxx 反而会把它锁死成用户指定，又回到盲填路径的老路。
    detectWorkspace()
    return
  }
  config.targetPath = path
}

// 切换框架时同步目标文件扩展名，避免出现「Robot 框架 + .spec.ts」这种组合。
watch(() => config.framework, (next) => {
  const current = (config.targetPath || '').trim()
  if (!current) return
  const matched = KNOWN_EXTS.filter(ext => current.endsWith(ext)).sort((a, b) => b.length - a.length)[0]
  const expected = EXT_BY_FRAMEWORK[next]
  if (!matched || !expected || current.endsWith(expected)) return
  config.targetPath = current.slice(0, -matched.length) + expected
})

// ---- 会话状态 ----
const isRecording = computed(() => session.value?.status === 'recording')
// 启动中：本地请求还没回来，或者后端会话已经建好但浏览器还在拉起来（轮询拿到的 starting）。
// 两种都算「正在打开」，界面提示和按钮转圈都认它，否则那几秒看着像什么都没发生。
const booting = computed(() => starting.value || session.value?.status === 'starting')
const isStopped = computed(() => ['stopped', 'idle_timeout', 'closed'].includes(session.value?.status))
const canEdit = computed(() => isRecording.value || isStopped.value)
// 浏览器只在停止后才关闭（或用户手动关），所以「拾取 / 验证」的可用性跟浏览器走，不跟录制状态走。
const browserOpen = computed(() => !!session.value?.browser_open)
const canInspect = computed(() => isRecording.value || (browserOpen.value && isStopped.value))
// 停止后浏览器还开着，但用户可能已经不想要那个窗口了，需要一个显式出口。
const canCloseBrowser = computed(() => browserOpen.value && isStopped.value)
const steps = computed(() => session.value?.steps || [])
// 就地续录的锚点：非空表示接下来录到的步骤会落在这个编号后面，列表里要标出来。
// 锚点步骤被删掉时后端会回 None，界面跟着自动收起标记。
const insertAfterNo = computed(() => session.value?.insert_after ?? null)
// 页面标签的显示值：标题有区分度就用标题，没有就退回路由。
//
// 很多 SPA 从头到尾一个标签页标题（「统一管理平台」），这时所有步骤的 title 都一样，
// 拿它当页面名等于没加。判据是「一个标题是否只对应一条路由」，对应多条就是没区分度。
const usefulPageTitles = computed(() => {
  const routesOf = new Map()
  for (const step of steps.value) {
    const page = step.target && step.target.page
    if (!page || !page.title) continue
    if (!routesOf.has(page.title)) routesOf.set(page.title, new Set())
    routesOf.get(page.title).add(page.route)
  }
  const keep = new Set()
  for (const [title, routes] of routesOf) {
    if (routes.size === 1) keep.add(title)
  }
  return keep
})
// 哪些步骤是「跳到别的页面」的导航。
//
// 录下来的 route 是**点这一下时所在的上一页**：点「终端资产」时还在故障自愈页，
// 点完才到资产页。所以下一步的 route 变了，就说明这一步引起了跳转。
// 这类元素是全局菜单，不属于任何一页——「日常运维」是从小区视图点开的，
// 但它不属于小区视图，给它标页面只会误导。
//
// 最后一步没有下一步可比，用控件的 role 兜底：link / option / tab 都是导航控件。
const NAV_ROLES = ['link', 'option', 'tab', 'menuitem']
const navStepNos = computed(() => {
  const list = steps.value
  const nos = new Set()
  for (let i = 0; i < list.length; i++) {
    const target = list[i].target
    const page = target && target.page
    if (!page) continue
    const next = list[i + 1] && list[i + 1].target && list[i + 1].target.page
    const role = (target.snap && target.snap.role) || ''
    if (next ? next.route !== page.route : NAV_ROLES.includes(role)) nos.add(list[i].no)
  }
  return nos
})
// 路由的中文名：谁跳到了这个路由，就用那个菜单的名字。
// 「终端资产」跳到 /tab-index/asset-list，那这个页面在界面里就叫「终端资产」——
// 比显示 asset-list 强得多，而且名字是用户自己点出来的，不会名不副实。
//
// 同一个路由被两个不同名字命中（详情页先后点开「张三」「李四」），说明它不是固定页面，
// 这时宁可不采用，退回路由本身。
const routeNames = computed(() => {
  const list = steps.value
  const names = new Map()
  const conflicts = new Set()
  for (let i = 0; i < list.length - 1; i++) {
    if (!navStepNos.value.has(list[i].no)) continue
    const next = list[i + 1].target && list[i + 1].target.page
    const alias = (list[i].target && list[i].target.alias) || ''
    if (!next || !alias) continue
    if (names.has(next.route) && names.get(next.route) !== alias) {
      conflicts.add(next.route)
      continue
    }
    names.set(next.route, alias)
  }
  for (const route of conflicts) names.delete(route)
  return names
})
// 本次录制落到过哪些页面。导航步骤不显示页面标签（见 pageLabel），
// 只看标签会以为「没有页面信息」，所以在列表末尾给一份清单。
const recordedPages = computed(() => {
  const seen = new Map()
  for (const step of steps.value) {
    const page = step.target && step.target.page
    if (!page || seen.has(page.route)) continue
    const title = page.title && usefulPageTitles.value.has(page.title) ? page.title : ''
    seen.set(page.route, {
      route: page.route,
      name: title || routeNames.value.get(page.route) || routeLabel(page.route),
    })
  }
  return [...seen.values()]
})
const aliases = computed(() => session.value?.aliases || [])
// 下拉里要能分清「删除」和「删除#2」：别名 + 它来自第几步。
const aliasItems = computed(() => session.value?.alias_items || aliases.value.map((alias) => ({ alias, hint: '', desc: '' })))
// 提取变量要让人看见「这段文字里有几个数字」：13/67 到底取 13 还是 67，只有用户知道，
// 让他数「第几个」比让他看候选更容易错。text 来自 alias_items，是录制时抓的元素原文。
// 两值比较的元素侧复用同一份候选——同一套规则，不该有两套数字数法。
const PICK_NUMBER_RE = /\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?/g
function numbersFor(alias) {
  if (!alias) return []
  const item = aliasItems.value.find(a => a.alias === alias)
  return String(item?.text || '').match(PICK_NUMBER_RE) || []
}
const captureNumbers = computed(() => numbersFor(draft.value?.target))
const matchLeftNumbers = computed(() => numbersFor(draft.value?.matchLeftTarget))
const matchRightNumbers = computed(() => numbersFor(draft.value?.target))
// 取值规则在步骤里是 {mode, nth}；缺省按「数字 / 第 1 个」，和 capture 的默认一致。
function pickRuleOf(element) {
  return { mode: (element && element.mode) || 'number', nth: Number(element && element.nth) || 1 }
}
// 反向：草稿里的「拾取到的别名 + 芯片选的规则」→ 预演用的取值来源。
function elementSideOf(alias, pick) {
  const rule = pick || {}
  return { target: alias, mode: rule.mode || 'number', nth: Number(rule.nth) || 1 }
}
// 两值比较的左边只能引用已插入的提取变量步骤：手写一个变量名会得到永远取不到值的名字，
// 而且要到回放（甚至生成之后）才暴露。
// 能被「两值比较」「导出条数」引用的变量：提取变量步骤，加上接口步骤里取的那些。
// 两者在回放和生成脚本里本来就是同一个命名空间，这里漏掉接口那一路，
// 用户就会遇到「接口明明取了变量，下拉里却选不到」。
const captureVars = computed(() => {
  const names = []
  ;(steps.value || []).forEach(step => {
    if (step.type === 'capture' && step.capture && step.capture.var) {
      names.push(step.capture.var)
    } else if (step.type === 'request') {
      ;(step.captures || []).forEach(row => {
        if (row && row.var) names.push(row.var)
      })
    }
  })
  return Array.from(new Set(names))
})
// 右值的变量列表去掉左值：拿一个变量跟它自己比永远成立，留着只会让人误选。
const rightVarOptions = computed(
  () => captureVars.value.filter(name => name !== (draft.value?.matchLeft || '')))
// 元素拾取行的可见性。两值比较自己画「右值」那一行（变量 / 常量 / 元素都在卡片里选），
// 通用这行对它一律不渲染，否则选「页面元素」时会出现两个拾取按钮。
const showTargetPicker = computed(() => {
  const current = draft.value
  if (!current || !needsTarget(current.intentType)) return false
  return current.intentType !== 'values_match'
})
// 整页文字断言不需要目标元素，但「值」可以从页面上直接点一段文字取回来。
const canPickPageText = computed(() => {
  const current = draft.value
  return !!current && current.kind === 'assert'
    && ['page_text_contains', 'page_text_not_contains'].includes(current.intentType)
})
const canPickRowText = computed(() => {
  const current = draft.value
  return !!current && current.kind === 'assert' && current.intentType === 'row_match'
})
const picking = computed(() => !!session.value?.pick)
const paused = computed(() => !!session.value?.paused)
const pausing = ref(false)

// ---- 就地回放：在录制用的这个浏览器里跑，失败停在原地 ----
// 和后端 session.replay_snapshot() 一一对应；null 表示这次录制还没跑过回放。
const replay = computed(() => session.value?.replay || null)
const replayRunning = computed(() => !!replay.value?.running)
const replayFailed = computed(() => replay.value?.status === 'failed')
const replayDone = computed(() => replay.value?.status === 'done')
const replayFailedNo = computed(() => (replay.value?.failed_no ?? null))
const replayStarting = ref(false)
// 「收起」只影响这一条要不要占版面：后端那份结论要留着——关掉面板再打开，
// 用户不该因为自己收过一次就再也看不到「上次是通过的」。
const replayDismissed = ref(false)
const replayVisible = computed(() => !!replay.value && !replayDismissed.value)
// 这次是从第 1 步跑到底，还是「从这步再跑」。只有全跑完才配说「N 步全部通过」，
// 也只有全跑完才给「去生成任务书」——后半段通过不代表前半段没坏。
const replayAllPassed = computed(() => {
  if (!replayDone.value) return false
  const from = Number(replay.value?.from_no) || 1
  return from <= 1
})
const replayDoneText = computed(() => {
  if (!replayDone.value) return ''
  const secs = replay.value?.seconds ? ` · 用时 ${replay.value.seconds}s` : ''
  const total = steps.value.length || Number(replay.value?.total) || 0
  if (replayAllPassed.value) return `${total} 步全部通过${secs}`
  const from = Number(replay.value?.from_no) || 1
  return `第 ${from}–${total} 步通过（前 ${from - 1} 步这次没跑）${secs}`
})
// 慢速回放：只控制两个用户可见步骤之间的停顿，方便人眼看清操作；不改断言等待和超时。
const REPLAY_SPEEDS = [
  { value: 'normal', label: '正常速度', delay: 0 },
  { value: 'slow', label: '慢速（每步停 0.5 秒）', delay: 500 },
  { value: 'slower', label: '很慢（每步停 1 秒）', delay: 1000 }
]
const replaySpeed = ref('normal')
const replaySpeedItem = computed(() => REPLAY_SPEEDS.find((item) => item.value === replaySpeed.value) || REPLAY_SPEEDS[0])
const replaySpeedLabel = computed(() => replaySpeedItem.value.label)
const replayDelayMs = computed(() => replaySpeedItem.value.delay)
function setReplaySpeed(value) {
  if (REPLAY_SPEEDS.some((item) => item.value === value)) replaySpeed.value = value
}
// 点了停止到真正停下之间：同步调用没法中断，只能等当前这一步跑完（最长 10s）。
// 这段时间按钮必须给反馈，否则看起来就是「点了没反应」。
const replayStopping = ref(false)
let replayStopTimer = null
// 就地回放要复用现场，浏览器关了就无从谈起；停止录制后浏览器会关，所以只认录制态。
// 注意和下面那个 canReplay（打开独立回放窗口）不是一回事：那个是新开一个窗口，
// 这个是在**当前这个窗口**里跑步骤。
const canReplayHere = computed(() => isRecording.value && browserOpen.value)

function shortError(text) {
  const line = String(text || '').split('\n')[0].trim()
  return line.length > 120 ? line.slice(0, 120) + '…' : line
}

async function startReplay(options = {}) {
  if (replayStarting.value) return
  replayStarting.value = true
  // 新的一次回放：上次收起来的结论条要重新出现，否则会以为「这一跑没结果」。
  replayDismissed.value = false
  try {
    // 每次开始都带上当前选中的速度：从头跑和从某步续跑都生效。
    const { data } = await api.startRecordingReplay({ ...options, delay_ms: replayDelayMs.value })
    if (data) applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    replayStarting.value = false
  }
}

// 从某一步接着跑：改完定位/插完步骤，验的就是这一步。
function replayFrom(no) {
  return startReplay({ from_no: Number(no) })
}

function replayFresh() {
  return startReplay({ fresh: true })
}

// 录制风险/回放提示的「一键插入固定等待」：默认插在这步之前，操作后风险插在这步之后。
const insertingWaitNo = ref(0)
function stepWaitHint(step) {
  return step?.replay_hint || step?.risk_hint || null
}
function hintSeconds(step) {
  const raw = Number(stepWaitHint(step)?.seconds)
  return raw > 0 ? Math.round(raw * 10) / 10 : 1
}
function hintPlacement(step) {
  return stepWaitHint(step)?.placement === 'after' ? 'after' : 'before'
}
function hintButtonText(step) {
  const seconds = hintSeconds(step)
  return hintPlacement(step) === 'after' ? `后面插入 ${seconds}s` : `前面插入 ${seconds}s`
}

async function insertWaitAround(step) {
  const no = Number(step?.no)
  if (!no || insertingWaitNo.value) return
  const seconds = hintSeconds(step)
  const position = hintPlacement(step)
  insertingWaitNo.value = no
  try {
    const { data } = await api.insertRecordingWait(no, seconds, position)
    applySession(data)
    const list = data.steps || []
    const landed = list.find((item) => item.type === 'sleep'
      && item.no >= no - 1 && item.no <= no + 2)
    if (landed) revealStep(landed.no)
    ElMessage.success(`已在这步${position === 'after' ? '之后' : '之前'}插入固定等待 ${seconds}s`)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    insertingWaitNo.value = 0
  }
}

// 轮询看到 running=false，说明后端真停了，把「正在停止…」收掉。
watch(() => replay.value?.running, (running) => {
  if (!running && replayStopping.value) {
    replayStopping.value = false
    clearTimeout(replayStopTimer)
  }
})

// 回放跑到哪一步，就把它从折叠的段里放出来，并滚进视野。
// 只动「当前步所在的段」，别的段保持用户自己的收起状态。
watch(() => replay.value?.current, (no) => {
  if (!no) return
  const current = steps.value.find((s) => s.no === no)
  if (current?.group && collapsedGroups.value.has(current.group)) {
    collapsedGroups.value.delete(current.group)
  }
  nextTick(() => {
    const el = timelineEl.value?.querySelector(`[data-step-no="${no}"]`)
    if (el) el.scrollIntoView({ block: 'nearest' })
  })
})

// 把某一步滚到视野中间。失败定位和顶部条的「定位」都走这里：
// 段折叠着就先展开——元素不在 DOM 里时 querySelector 什么也拿不到。
function focusStep(no) {
  const target = Number(no)
  if (!target) return
  const step = steps.value.find((s) => s.no === target)
  if (!step) return
  if (step.group && collapsedGroups.value.has(step.group)) {
    collapsedGroups.value.delete(step.group)
  }
  nextTick(() => {
    const el = timelineEl.value?.querySelector(`[data-step-no="${target}"]`)
    if (el) el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  })
}

// 回放一失败，面板才刚从屏幕右缘移回来，用户第一眼应该看到断在哪里，
// 而不是列表顶部。监听「状态变成 failed」而不是单看 failed_no：
// 同一步第二次失败编号没变，只盯编号不会触发。
watch(() => [replay.value?.status, replay.value?.failed_no], ([status, no], [prevStatus]) => {
  if (status !== 'failed' || prevStatus === 'failed') return
  focusStep(no)
})

// 全部通过之后把列表带回第 1 步。跑到最后一步时列表停在末尾，而「通过了」之后
// 人要做的是回头核对开头几步（往往正是没被单独验过的那几步）。
// 结论条自身挂在卡片头里，恒在视线内，不用再把它滚进来——滚这里只会连页面一起跳。
// 只在「刚刚变成 done」这一刻滚一次，不干扰之后用户自己的滚动。
watch(() => replay.value?.status, (status, prev) => {
  if (status !== 'done' || prev === 'done') return
  nextTick(() => revealReplayScope())
})

function revealReplayScope() {
  const box = document.querySelector('.steps-card .el-card__body')
  if (box) box.scrollTo({ top: 0, behavior: 'smooth' })
}

// 不 await：回放正在执行的这一步要跑完才会轮到这条命令（最长 10s）。
// 后端已经先把标志位落下，滑块/验证码/断言轮询这些循环会在 1 秒内自己退出；
// 只剩普通点击/输入要等它超时。这段时间按钮显示「正在停止…」。
function stopReplay() {
  if (replayStopping.value) return
  replayStopping.value = true
  // 兜底：命令最多等一个单步超时，15s 还没回来就别一直转圈了。
  clearTimeout(replayStopTimer)
  replayStopTimer = setTimeout(() => { replayStopping.value = false }, 15000)
  return api.stopRecordingReplay().catch(() => {})
}
const stateLabel = computed(() => {
  if (paused.value && isRecording.value) return '已暂停'
  return STATE_LABELS[session.value?.status || 'idle'] || '未知'
})

const blockers = computed(() => steps.value
  .filter(s => s.target && !s.target.degraded && ['ambiguous', 'invalid'].includes(effectiveStatus(s)))
  .map(s => s.no))
const fragileCount = computed(() => steps.value.filter(s => s.target && effectiveStatus(s) === 'fragile').length)
// 看着唯一、其实指向了别的元素：这类步骤生成时拿不到定位，必须让用户先看见再处理。
const suspectCount = computed(() => steps.value.filter(s => s.target && effectiveStatus(s) === 'suspect').length)
// 录制时在登录页、停止时已经跳到聊天页的步骤：没法在当前页面复核，但不该报成不唯一。
const pageGoneCount = computed(() => steps.value.filter(s => s.target && s.target.page_gone).length)

// 面板里那串检查项默认收成一行：先说最要紧的那一条，点开才看全。
const checksOpen = ref(false)
const checksSummary = computed(() => {
  if (blockers.value.length) return `${blockers.value.length} 处定位待确认`
  if (suspectCount.value) return `${suspectCount.value} 步定位指向其他元素`
  if (fragileCount.value) return `${fragileCount.value} 步为结构定位`
  if (pageGoneCount.value) return `${pageGoneCount.value} 步页面已翻走`
  return '所有步骤均有唯一定位'
})

// 录完之后还能逐条过一遍的步骤：当场没来得及选的、页面跑掉没框出来的。
// 判据和录制中那套一致，只是额外把 page_gone / unverified 也算进来——
// 这两种恰恰是「页面跑掉了」，正是要能回去看的。
function reviewable(step) {
  const target = step.target
  if (!target || target.degraded) return false
  // 亲手确认过的不用再看
  if (chosenOf(target)) return false
  // 没有截图、页面又已经翻走：弹出来也只能干看，选不了，不进队列。
  if (!target.shot && (target.page_gone || target.unverified)) return false
  // 点完自己就没了的（下拉项、菜单项）：有截图照样能选，没图就跳过。
  if (target.vanished_after && !target.shot) return false
  return needsLocConfirm(step)
}
const reviewCount = computed(() => steps.value.filter(reviewable).length)

// ---- 生成进度（服务端状态，两个窗口共用）----
const emit = computed(() => session.value?.emit || {})
const emitRunning = computed(() => emit.value.status === 'running')
const planRunning = computed(() => planPending.value || (emitRunning.value && emit.value.mode === 'plan'))
const writing = computed(() => localPending.value || (emitRunning.value && emit.value.mode !== 'plan'))
const generating = computed(() => planRunning.value || writing.value)

// 规划只有三段：准备（检查步骤与定位）→ 读项目 → 就绪。后端 PLAN_STAGES 就是
// 这么分的，多拆几段只会让进度在 8% 停十几分钟，看着像卡死。
const planRunSteps = ['准备', '读项目', '已就绪']
const planStageIndex = computed(() => {
  // emit 还没切到 plan（刚点下去、请求在途）时，停在第一段
  if (!emitRunning.value || emit.value.mode !== 'plan') return 0
  const stage = emit.value.stage
  if (stage === 'planning') return 1
  if (stage === 'done') return 2
  return 0
})

// 阶段百分比只给基准值，模型写脚本的耗时装不出来：按 stage_at 指数逼近 cap，
// 前 20 秒爬得快、越接近上限越慢，既不卡死也不会提前满格。
const nowTick = ref(Date.now() / 1000)
const emitPercent = computed(() => {
  const e = emit.value
  if (!emitRunning.value && generating.value) return 4
  if (!e || e.status !== 'running') return Math.round(e?.percent || 0)
  const base = e.percent || 0
  const cap = e.cap || base
  const t = Math.max(0, nowTick.value - (e.stage_at || nowTick.value))
  return Math.min(cap, Math.round(base + (cap - base) * (1 - Math.exp(-t / 25))))
})
const emitLabel = computed(() => {
  if (!emitRunning.value && generating.value) return planRunning.value ? '正在准备规划' : '正在准备写入'
  return emit.value.label || '正在准备'
})
const emitDetail = computed(() => {
  if (!emitRunning.value && generating.value) {
    return planRunning.value ? '正在提交规划请求' : '正在提交写入请求'
  }
  if (emit.value.mode === 'plan') return emit.value.detail || '正在读项目（不设上限，最多 15 分钟）'
  return emit.value.detail || '写入的只有目标文件；校验失败会保留文件'
})
const elapsedText = computed(() => {
  const start = emit.value.started_at
  if (!start) return '0s'
  const end = emit.value.finished_at || nowTick.value
  const seconds = Math.max(0, Math.round(end - start))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`
})

// 另一个窗口跑完 / 跑挂时，这里也要能看到同一条结果，而不是只剩一个「还能点」的按钮。
const shownError = computed(() => {
  if (genError.value) return genError.value
  // 规划失败要显示在任务书卡片里，别和写入失败混在一起。
  return emit.value.status === 'failed' && emit.value.mode !== 'plan' ? emit.value.error : null
})
// 取消不是失败：后端会把进度落回 idle，但另一个窗口可能还挂着上一份 failed，
// 所以这里再挡一道，免得卡片被染红、生成按钮又被藏掉。
const isCancelled = (err) => !!(err && Array.isArray(err.details) && err.details.includes('cancelled'))
const shownPlanError = computed(() => {
  if (planError.value) return planError.value
  const err = emit.value.status === 'failed' && emit.value.mode === 'plan' ? emit.value.error : null
  return isCancelled(err) ? null : err
})
// 标题已经写了「这次没生成出任务书」，原因里再带一遍「规划失败：」只是重复。
// details 的 `cancelled` 是内部标记，不给人看。
const planErrorText = computed(() => String(shownPlanError.value?.message || '')
  .replace(/^(规划失败：|任务书解析失败：)/, '').trim() || '模型没有给出可用的任务书')
const planErrorDetails = computed(() => (shownPlanError.value?.details || [])
  .filter(item => item && item !== 'cancelled'))
// 失败详情里那行小字：跑了多久、用的哪个模型、停在哪个阶段。
// 判断「该不该直接重试」靠的就是这三条，所以单独一行，不塞进主因句子里。
const PLAN_STAGE_NAME = { prepare: '准备', planning: '读项目', done: '完成' }
function durationText(start, end) {
  const seconds = Math.max(0, Math.round(end - start))
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}
const planErrorMeta = computed(() => {
  if (!shownPlanError.value) return ''
  const start = emit.value.started_at
  const end = emit.value.finished_at
  const parts = []
  if (start && end) parts.push(durationText(start, end))
  if (config.model) parts.push(config.model)
  const stage = PLAN_STAGE_NAME[emit.value.stage]
  if (stage && emit.value.stage !== 'done') parts.push(`停在${stage}`)
  return parts.join(' · ')
})
// 「可以这样处理」：按报错里出现的关键词给两条具体动作。
// 不写「请检查日志」这类废话——用户点开详情就是为了知道下一步做什么。
const planErrorTips = computed(() => {
  const text = planErrorText.value
  if (/超时|timeout|timed out/i.test(text)) {
    return ['换一个响应更快的模型再试一次', '步骤多时先在暂停状态下分段生成']
  }
  if (/解析|JSON|格式|拼不成|无法解析/i.test(text)) {
    return ['换一个模型：有些模型很难稳定输出结构化内容', '步骤超过 30 步时，先合并重复步骤再生成']
  }
  if (/工作区|workspace|框架|路径|import/i.test(text)) {
    return ['确认工作区路径存在，且不是空仓库', '核对生成框架和项目实际用的是否一致']
  }
  if (/模型|model|额度|401|403|429/i.test(text)) {
    return ['在设置里换一个可用模型', '确认该模型的密钥与额度仍然有效']
  }
  return ['先直接重试一次，偶发失败多半能过', '连续两次失败就换一个模型']
})
const shownResult = computed(() => {
  const local = genResult.value
  if (!local) {
    const remote = emit.value.status === 'done' ? emit.value.result : null
    // 规划结束也是 done，但它没有 path：不能拿它冒充一次写入结果。
    return remote && remote.path ? remote : null
  }
  // 服务端更近一次生成的结果优先，避免这个窗口还挂着上一次的路径。
  if (emit.value.status === 'done' && emit.value.result
      && emit.value.result.generation_id !== local.generation_id) return emit.value.result
  return local
})
// 平台写了两类文件，界面上分开说：定位资源是「改版只改一处」的载体，
// 工具库是平台自用的运行支撑，混在一起用户看不出哪个才是自己要维护的。
// 按路径分类而不是让后端加字段：两边各有各的写入口，路径是最稳的判据。
const locatorFiles = computed(() => ((shownResult.value || {}).platform_files || [])
  .filter((item) => String(item.path || '').includes('/locators/')))
const utilFiles = computed(() => ((shownResult.value || {}).platform_files || [])
  .filter((item) => !String(item.path || '').includes('/locators/')))

// ---- 执行进度弹窗 ----
// 后端按 11 个阶段推进（见 progress.py），这里合并成 6 个用户能理解的步骤：
// 太细的（detect / snapshot）没人关心，太粗的（整个写入）又看不出在干什么。
// 每步下面那行小字：后端这个阶段带了 detail 就用 detail，没带就用「这一步实际在做什么」兜底。
const EMIT_STAGES = [
  { id: 'prepare', title: '检查录制步骤与定位', stages: ['prepare'] },
  { id: 'scan', title: '识别项目框架与工具链', stages: ['detect', 'snapshot'] },
  { id: 'writing', title: 'AI 写脚本', stages: ['writing'] },
  { id: 'validate', title: '校验脚本', stages: ['check', 'validate', 'repair'] },
  { id: 'run', title: '真实执行一遍', stages: ['run', 'run_repair'] },
  { id: 'record', title: '登记生成记录', stages: ['record'] }
]
// 模板里用同名数组，避免出现「定义了大写常量、模板引用小写变量」这种静默渲染失败。
// Robot Framework 这条链路生成时不真跑（录制侧只有 Playwright），「真实执行一遍」
// 永远停在未开始；留着这一步只会让人以为哪里漏了。真跑交给「执行测试」页。
const emitStages = computed(() => {
  const framework = writing.value
    ? config.framework
    : (shownResult.value?.framework || config.framework)
  return framework === 'robot-selenium'
    ? EMIT_STAGES.filter(item => item.id !== 'run')
    : EMIT_STAGES
})
const emitModal = reactive({ open: false })
const emitCancelling = ref(false)
// 停止是大动作：确认放在弹窗里，别叠一层系统对话框（它会被弹窗盖住）。
const emitModalConfirm = ref(false)
// 每个阶段最后一句 detail：阶段走完后它还要留在界面上，不然只剩一句干巴巴的标题。
const emitStageLogs = reactive({})

function fileBaseName(path) {
  const text = String(path || '')
  const cut = text.lastIndexOf('/')
  return cut >= 0 ? text.slice(cut + 1) : text
}
function stageGroupOf(stage) {
  const found = EMIT_STAGES.find(item => item.stages.indexOf(stage) >= 0)
  return found ? found.id : ''
}
function emitStageFallback(id) {
  if (id === 'prepare') {
    const pending = blockers.value.length
    return `${planSteps.value.length} 步 · ${pending ? pending + ' 步待确认' : '无待确认'}`
  }
  if (id === 'scan') return `${frameworkName(config.framework)} · 已记录快照`
  if (id === 'writing') return `写入 ${fileBaseName(planTarget.value) || '目标文件'}`
  if (id === 'validate') return '语法校验 + 静态检查'
  if (id === 'run') return `${planSteps.value.length} 步 · 跑通才算完成`
  if (id === 'record') return '记录路径、校验结果与改动文件'
  return ''
}
const emitGroupIndex = computed(() => {
  if (emit.value.status === 'done') return emitStages.value.length
  const stage = emit.value.stage
  if (!stage) return -1
  return emitStages.value.findIndex(item => item.stages.indexOf(stage) >= 0)
})
const emitModalRunning = computed(() => emitModal.open && writing.value)
const emitModalFailed = computed(() => (emitModal.open && !writing.value && shownError.value) || null)
const emitModalResult = computed(() => {
  if (!emitModal.open || writing.value || shownError.value) return null
  return shownResult.value
})
const emitModalTitle = computed(() => {
  if (emitModalRunning.value) return '正在生成脚本'
  if (emitModalFailed.value) return '生成失败'
  if (emitModalResult.value) return '已生成脚本'
  return '生成脚本'
})
const emitStageLabel = computed(() => {
  if (emit.value.status === 'done') return `${emitStages.value.length} 个阶段全部完成`
  const index = emitGroupIndex.value
  if (index < 0) return '正在准备'
  return `第 ${Math.min(index + 1, emitStages.value.length)} / ${emitStages.value.length} 阶段`
})
const emitModalElapsed = computed(() => (emitModal.open ? elapsedText.value : ''))
const emitModalNote = computed(() => {
  if (emitModalRunning.value) return '只写这一个文件'
  if (emitModalFailed.value) return '文件保留'
  return '结果已写回面板'
})
const emitStageElapsed = computed(() => {
  const at = emit.value.stage_at
  if (!at) return ''
  const seconds = Math.max(0, Math.round(nowTick.value - at))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`
})
const emitResultTitle = computed(() => {
  const result = emitModalResult.value
  if (!result) return ''
  if (result.run && result.run.ran) {
    return result.run.ok ? '校验通过 · 真实执行通过' : '校验通过 · 用例未通过'
  }
  return result.validated ? '校验通过 · 未真实执行' : '已写入文件'
})
const emitResultText = computed(() => {
  const result = emitModalResult.value
  if (!result) return ''
  const parts = []
  // 标题已经说了「校验通过 / 真实执行通过」，这里只补细节，不重复那句结论。
  if (result.run && result.run.ran) {
    parts.push(result.run.ok ? `${result.run.total || 1} 个用例通过` : '用例未通过')
    if (result.run.ok && result.run.duration_ms) parts.push(`${(result.run.duration_ms / 1000).toFixed(1)}s`)
  } else {
    parts.push(result.validated ? '文件已通过静态校验' : '未做校验')
  }
  if (result.degraded && result.degraded.length) parts.push(`${result.degraded.length} 步降级定位`)
  if (result.outside && result.outside.length) parts.push(`另有 ${result.outside.length} 个文件被改动`)
  return parts.join(' · ')
})
// 生成完成后唯一的下一步：去执行测试页真跑一遍。
// 不在这里直接开跑——RF 用不了录制侧的登录态，先让人看一眼脚本开头有没有登录。
const emitNextMeta = computed(() => {
  const result = emitModalResult.value
  if (!result) return ''
  const name = fileBaseName(result.path)
  const count = (result.test_cases || []).length
  return count ? `${name} · ${count} 条用例` : name
})
const emitNextText = computed(() => {
  const result = emitModalResult.value
  if (!result) return ''
  if (result.framework === 'robot-selenium') {
    return '使用项目 venv 实际运行测试，测试产物将保存至 AutoCase 目录。'
  }
  return '在目标项目中实际运行测试，失败用例的截图与步骤耗时将保存至 AutoCase 目录。'
})
function goTestRun() {
  // 弹窗和面板结果卡共用这一个入口：弹窗关掉之后 result 仍然在 panel 上。
  const result = emitModalResult.value || shownResult.value
  if (!result || !result.path) return
  const query = {
    workspace: result.workspace || config.workspace.trim(),
    file: result.path,
    from: 'generate'
  }
  emitModal.open = false
  router.push({ path: '/recording/runs', query })
}
function emitStageState(index) {
  if (emit.value.status === 'done' || emitModalResult.value) return 'done'
  const current = emitGroupIndex.value
  if (emitModalFailed.value) {
    if (index === current) return 'failed'
    return index < current ? 'done' : 'pending'
  }
  if (index < current) return 'done'
  if (index === current) return 'running'
  return 'pending'
}
function emitStageLine(index) {
  const stage = emitStages.value[index]
  if (!stage) return ''
  const currentId = stageGroupOf(emit.value.stage)
  if (stage.id === currentId && emit.value.detail) return emit.value.detail
  if (emitStageLogs[stage.id]) return emitStageLogs[stage.id]
  return emitStageFallback(stage.id)
}
function openEmitModal() {
  Object.keys(emitStageLogs).forEach(key => { delete emitStageLogs[key] })
  emitModal.open = true
}
function dismissEmitModal() {
  emitModal.open = false
  emitModalConfirm.value = false
  if (writing.value) ElMessage.info('生成继续，进度会留在面板底部')
}
function showEmitResult() {
  emitModal.open = false
  nextTick(() => {
    const card = document.querySelector('.gen-result')
    if (card && card.scrollIntoView) card.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  })
}
async function retryEmit() {
  if (writing.value) return
  emitModal.open = true
  await executePlan(true)
}
// detail 是这一阶段「正在做什么」的唯一实时来源：阶段切换后它就不再更新，
// 所以每来一条就按阶段存下来，走完的步骤才不会只剩标题。
watch(() => emit.value.detail, (detail) => {
  if (!detail) return
  const id = stageGroupOf(emit.value.stage)
  if (id) emitStageLogs[id] = detail
})
// 新一轮开跑：上一轮残留的阶段说明必须清掉，否则会出现「已经写完了还写着读项目」。
watch(() => emit.value.status, (status, prev) => {
  if (status === 'running' && prev !== 'running') {
    Object.keys(emitStageLogs).forEach(key => { delete emitStageLogs[key] })
  }
})
// 刷新时如果生成还在跑，主窗口直接把进度摊开；面板窗口不放，
// 它本身就是录制时贴边的小窗，再盖一层弹窗什么都看不见了。
watch(writing, (running) => {
  if (running && !emitModal.open && !compactMode.value) openEmitModal()
})

// ---- 任务书（plan）----
const planResult = computed(() => planState.value?.result || null)
const planData = computed(() => planResult.value?.plan || null)
const planStyle = computed(() => planData.value?.project_style || {})
const planSteps = computed(() => planData.value?.steps || [])
const planReusable = computed(() => planData.value?.reusable || [])
const planRisks = computed(() => planData.value?.risks || [])
const planNeeds = computed(() => planData.value?.needs || [])
// 目标与边界：模型给的一句话 + 本次不做。没给就退回配置里的标题，别空着。
const planSummary = computed(() => String(planData.value?.summary || '').trim()
  || String(config.title || '').trim())
const planNotDoing = computed(() => planData.value?.not_doing || [])
const planCommands = computed(() => planData.value?.commands || [])

// 改动清单：路径由平台按目标文件推导，主文件跟随底部编辑实时变。
// 生成完成后按路径回填实际状态——只认「同一份任务书 + 同一个写入路径」的结果，
// 重新规划后旧结果还在，不能张冠李戴。
const PLAN_FILE_STATE = { create: '新建', overwrite: '覆盖', update: '按需更新' }
const PLAN_ACTUAL_LABEL = {
  created: '已创建', updated: '已更新', reused: '内容未变，复用',
  written: '已写入', unchanged: '内容无变化', missing: '未写入'
}
const planResultSame = computed(() => {
  const res = shownResult.value
  const plan = planData.value
  if (!res || !plan || !res.plan) return false
  return res.plan.steps_sig === plan.steps_sig && res.path === planTarget.value
})
const planFiles = computed(() => {
  const res = shownResult.value
  const same = planResultSame.value
  const platformStates = !same || res?.framework !== 'robot-selenium'
  return (planData.value?.files || []).map((item) => {
    const path = item.role === 'target' && planTarget.value ? planTarget.value : item.path
    let actual = ''
    if (same) {
      if (item.role === 'target') {
        actual = res.path ? (res.changed ? 'written' : 'unchanged') : 'missing'
      } else if (!platformStates) {
        // platform_files 只有 RF 会记：PW 的 utils 是直接覆盖写，没有状态可回填。
        const hit = (res.platform_files || []).find((f) => f.path === item.path)
        actual = hit ? hit.state : 'missing'
      }
    }
    return { ...item, path, actual }
  })
})
const planFilesApplied = computed(() => planFiles.value.some((f) => f.actual))
// 清单只把主文件跟着新路径走，平台文件的目录仍是按原路径算的：改过路径就要说清。
const planFilesPathMoved = computed(() => !!planTarget.value
  && planTarget.value !== (planData.value?.target_path || ''))
function planFileStateLabel(state) {
  return PLAN_FILE_STATE[state] || state
}
function planActualLabel(state) {
  return PLAN_ACTUAL_LABEL[state] || state
}
async function copyPlanCommand(text) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('命令已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中命令')
  }
}
// 最终写哪个文件：任务书里的 target_path 才是唯一事实，配置只是「要不要锁死它」。
// 用户在卡片上改路径时改的是这里，不是全局配置——改配置会影响下一次录制。
const planTargetOverride = ref('')
// 只有「用户自己敲的路径」才提示 import 可能失效：采用规划建议时，
// 那套 import 本来就是按建议位置算的，再吓唬他一次没有意义。
const planTargetManual = ref(false)
const planTarget = computed(() =>
  planTargetOverride.value || String(planData.value?.target_path || ''))
const planTargetChanged = computed(() => planTargetManual.value && !!planTargetOverride.value
  && planTargetOverride.value !== String(planData.value?.target_path || ''))
const planSuggestion = computed(() => {
  const suggestion = planResult.value?.suggestion || ''
  // 已经采纳过（写入位置 == 建议路径）就不再提示，否则黄框会一直挂着。
  return suggestion && suggestion !== planTarget.value ? suggestion : ''
})
// AI 自己定的位置：需要在卡片上明确「这是它选的，你确认后才写」。
const planTargetChosen = computed(() => !!planResult.value?.chosen)
// 写入位置改由工作区目录树来选，不再是行内输入框。
const planPicker = reactive({ visible: false, start: '', name: '' })
const planTargetError = ref('')
// 录制步骤变了（增删、改写），旧任务书就不再可信：后端也会用 plan_stale 拦一次，
// 这里提前把「按此执行」置灰，别让用户白等一次请求。
const stepsSignature = computed(() => steps.value
  .map(s => `${s.no}:${s.type}:${s.action || s.target?.alias || ''}`).join('|'))
const planStale = computed(() => !!planState.value
  && (planState.value.stale || planState.value.sig !== stepsSignature.value))

// 另一个窗口一开跑，这里就把上一次的错误和结果收掉，不然会和进度条同时出现。
watch(() => emit.value.status, (status) => {
  if (status === 'running') {
    genError.value = null
    genResult.value = null
  }
})

// 暂停等同于「这一段落定稿」：步骤不再增长，规划基于的快照是稳定的。
// 继续录之后步骤会变，任务书自动变成过期态（见 planStale），需要重新规划。
const settled = computed(() => isStopped.value || (isRecording.value && paused.value))
const canPlan = computed(() =>
  settled.value && steps.value.length > 0 &&
  !!config.workspace.trim() && !!config.model && !generating.value
)
const canExecute = computed(() =>
  !!planData.value && !!planTarget.value && !planStale.value && !generating.value
)
// 按钮置灰时，告诉用户第一个不满足的条件是什么（定位不唯一不再是阻断项，见 executePlan 的确认框）
const generateBlockReason = computed(() => {
  // 录制中（未暂停）由「gen-compact」那一行说明原因，不重复
  if (!settled.value) return ''
  if (!steps.value.length) return '尚未录制步骤'
  if (!config.workspace.trim()) return '未填写工作区（Git 目录）'
  if (!config.model) return '未选择模型'
  return ''
})
const executeBlockReason = computed(() => {
  if (!planData.value) return '尚未生成任务书'
  if (!planTarget.value) return '任务书未给出写入路径，请重新规划'
  if (planStale.value) return '步骤已变化，请重新规划'
  if (generating.value) return ''
  return ''
})

// 与后端 best_effort 对齐：目标框架下「命中最少」的那条候选 + 录制时算出的序号。
// 只用于生成前的确认文案，真正的定位由后端算。
function degradePlan(step) {
  const target = step.target || {}
  // 用户选过的就是实际会生成的那条，确认框不能按自动选择去描述。
  const picked = chosenOf(target)
  if (picked && picked.desc) {
    const hit = (target.candidates || []).find(c => c.desc === picked.desc)
    if (hit && hit.count > 1) return { locator: picked.desc, count: hit.count, index: picked.index }
  }
  const order = config.framework === 'robot-selenium' ? RF_ORDER : PW_ORDER
  const base = (target.candidates || []).filter(
    c => order.includes(c.kind) && c.count > 0 && hitsTarget(c))
  if (!base.length) return null
  // 与后端 auto_pool 一致：有可用语义候选时，css 不参与自动降级。
  const semantic = base.filter(c => !FRAGILE_KINDS.includes(c.kind))
  const pool = semantic.length ? semantic : base
  const best = pool.slice().sort((a, b) => a.count - b.count || order.indexOf(a.kind) - order.indexOf(b.kind))[0]
  return { locator: best.desc, count: best.count, index: best.index }
}

// 断言解析器（录制期常驻的 opencode 进程）状态。后端每次轮询都会带回 ask 字段。
const askState = computed(() => {
  const ask = session.value && session.value.ask
  return ask && ask.status !== 'off' ? ask : null
})

const askHint = computed(() => {
  const ask = askState.value
  if (!ask) return ''
  if (ask.status === 'ready') {
    return ask.detail ? '断言解析器已就绪（预热未完成，第一次解析可能偏慢）' : '断言解析器已就绪，解析约 2 秒'
  }
  if (ask.status === 'failed') return '断言解析器不可用，解析将退回慢路径（约 7 秒）'
  if (ask.status === 'stopped') return '断言解析器已关闭'
  return `断言解析器${ask.label}`
})

// ---- 轮询的「没变就别重渲染」----
// /current 每秒回一份完整快照（83 步实测 141KB）。以前拿到就往 session.value 里塞，
// 整棵步骤列表跟着 diff 一遍——实测 220ms 一个长任务，而且暂停时数据一秒都没动。
// 启动幕揭幕正好落在这个节奏里，看起来就是「动画末尾卡一下」。
// 比引用没用（每次都是新对象），比内容最直接：141KB 序列化 1~2ms，换掉 220ms 的 diff。
let sessionSignature = ''
function sessionSignatureOf(data) {
  try { return JSON.stringify(data) } catch (e) { return '' }
}

// 上一次已经自动展开过的失败步：同一个失败反复轮询到时不重复展开。
let seenReplayFailed = null

function applySession(data) {
  // 换了一个录制会话：事件游标必须从头开始，否则新会话的 seq 都小于旧游标，
  // 增量接口永远返回空，弹窗就再也不弹了。
  const sid = data && data.id
  if (sid !== eventSessionId) {
    eventSessionId = sid || null
    eventCursor = -1
    // 换了一份录制：默认把段全收起来。83 步铺开进来既看不清结构，
    // 首屏也要多建几十行；想看哪段点开就行。
    collapsedGroups.value = new Set((data.groups || []).map((g) => g.id))
    warmMenus.value = new Set()
  }
  // 新步骤落地的那一轮就检查定位：录得快时，等回到列表再点准星，页面早不是当时的样子了。
  const fresh = freshSteps(data.steps)
  session.value = data
  // 存档名随会话回来：config 是每个窗口各自的一份，保存发生在别的窗口（面板）时这里拿不到，
  // 只能靠快照里的 draft_title 补。只在「本窗口还没名字」或「上次补进来的那个名字没被改过」
  // 时才写——用户自己改过的标题不能被下一轮轮询覆盖。
  if (data.draft_title && (!config.title || config.title === draftTitleSynced)) {
    config.title = data.draft_title
    draftTitleSynced = data.draft_title
  }
  // 回放失败：把失败那一步所在的段展开。段默认是收起的（见上面的设置），
  // 不展开的话用户只看到一条红条，真正要看的那一步还藏在折叠里。
  // 只在新出现一个失败编号时做一次，否则用户手动收起后会被反复撑开。
  const rep = data.replay
  if (rep && rep.status === 'failed' && rep.failed_no && seenReplayFailed !== rep.failed_no) {
    seenReplayFailed = rep.failed_no
    const failedStep = (data.steps || []).find((s) => s.no === rep.failed_no)
    if (failedStep && failedStep.group) collapsedGroups.value.delete(failedStep.group)
  }
  // 删除 / 拖拽 / 中间插入都会重编号，编辑中的那一步可能已经不是原来的那一步了。
  // 继续往旧编号上写会改错一步，比直接收掉表单糟得多。
  if (draft.value && draft.value.editNo && !editedStepAlive()) {
    closeDraft()
    ElMessage.info('步骤顺序变了，已退出编辑')
  }
  // 收起 / 展开是后端摆窗口的结果，别的窗口（页内浮层、另一个标签页）点了也要跟着变。
  panelHidden.value = !!data.panel_hidden
  // 任务书存在服务端（随 /current 一起回来）：刷新页面、换到另一个窗口都能接着执行，
  // 不用重新规划——重规划意味着模型要重新读一遍项目。本地已有就不覆盖（可能刚改过路径）。
  const savedPlan = data.emit && data.emit.plan
  if (!planState.value && savedPlan && savedPlan.result) {
    planState.value = { result: savedPlan.result, sig: savedPlan.sig, at: savedPlan.at }
  }
  // 点击步骤的「重新拾取定位」：拿到新元素就直接落到这一步，不用再点保存。
  // 先关掉拾取再改，否则改完回来的那一份 snapshot 会再触发一次同样的分支。
  const clickEdit = editing.value
  if (clickEdit && clickEdit.picking && data.picks
      && data.picks.length > clickEdit.pickBaseline) {
    const latest = data.picks[data.picks.length - 1]
    clickEdit.picking = false
    clickEdit.pickBaseline = data.picks.length
    if (data.pick) togglePick(false, true)
    applyRepick(latest.target && latest.target.alias)
  }
  // 拾取模式下，新出现的拾取元素会被草稿自动选中，然后关闭拾取。
  if (draft.value && draft.value.picking && data.picks && data.picks.length > draft.value.pickBaseline) {
    const latest = data.picks[data.picks.length - 1]
    if (draft.value.kind === 'slider') {
      // 滑块没有目标元素，拾取只是为了拿到「验证码在哪」这段选择器。
      draft.value.sliderSelector = sliderSelectorFrom(latest.target)
      draft.value.sliderPicked = (latest.target && latest.target.alias) || '已拾取'
    } else if (draft.value.kind === 'captcha') {
      // 验证码同理：拾取只取位置，不存 target。两个拾取按钮靠 pickField 区分。
      const selector = sliderSelectorFrom(latest.target)
      const alias = (latest.target && latest.target.alias) || '已拾取'
      if (draft.value.pickField === 'input') {
        draft.value.captchaInputSelector = selector
        draft.value.captchaPicked = '输入框：' + alias
      } else {
        draft.value.captchaSelector = selector
        draft.value.captchaPicked = '验证码：' + alias
      }
    } else if (draft.value.intentType === 'row_match' && draft.value.pickField === 'table') {
      // 行断言里这一格只是「认表」的锚点，不是断言目标：只拿它的别名回去读表头。
      draft.value.tableTarget = latest.target.alias
      loadTable(latest.target.alias)
    } else if (draft.value.pickField === 'row_text') {
      // 行断言某一列的期望值：点到的元素只用来取文字，不保存目标元素。
      // 优先 innerText 口径（snap.text），和 table_probe 判单元格文字的口径一致。
      const col = (draft.value.columns || []).find((c) => c.key === draft.value.rowPickKey)
      const pickedText = pageTextFromPick(latest.target, { innerFirst: true, max: 200 })
      if (!col) {
        ElMessage.warning('这一列条件已经不在了，请重新点「拾取」')
      } else if (col.op === 'time') {
        ElMessage.warning('这一列现在是时间条件，不需要填期望值')
      } else if (pickedText) {
        col.value = pickedText
      } else {
        ElMessage.warning('这个元素上没有可读取的文字，请重新拾取并点一段文字')
      }
    } else if (draft.value.pickField === 'match_left') {
      // 两值比较的左侧另存一个字段：两侧都可能是元素，共用一个 target 会互相覆盖。
      draft.value.matchLeftTarget = latest.target.alias
      // 换了元素，上一次选的「第几个」可能已经超出这段文字的数字个数。
      draft.value.matchLeftPick = { mode: 'number', nth: 1 }
    } else if (draft.value.pickField === 'page_text') {
      // 整页文字断言：点到的元素只用来取它显示的文字，不保存目标元素。
      const pickedText = pageTextFromPick(latest.target)
      if (pickedText) {
        draft.value.value = pickedText
      } else {
        ElMessage.warning('这个元素上没有可读取的文字，请重新拾取并点一段文字')
      }
    } else {
      draft.value.target = latest.target.alias
      if (draft.value.intentType === 'values_match') {
        draft.value.matchRightPick = { mode: 'number', nth: 1 }
      }
    }
    draft.value.picking = false
    draft.value.pickField = ''
    draft.value.rowPickKey = null
    if (data.pick) togglePick(false, true)
    // 停止后浏览器还开着，拾取靠轮询拿结果；拿到就收，别一直在后台拉。
    if (data.status !== 'recording' && data.status !== 'starting') stopPolling()
  }
  // 这个弹窗只属于「正在录制」：停止 / 关浏览器 / 超时之后一律收掉，别让它留在页面上挡路。
  // 例外是用户自己点「逐条看」打开的那份——那是他要看的，只要浏览器还活着就留着。
  if (!canAnswerLoc()) dropLocConfirm('录制已结束，这一步的定位已留到步骤列表')
  else if (locAuto && locConfirm.value && data.status !== 'recording') {
    dropLocConfirm('录制已结束，这一步的定位已留到步骤列表')
  }
  trackLocConfirm(fresh, data)
  seenStepNos = new Set((data.steps || []).map(s => s.no))
  // 列表结构变了，拖拽实例要跟着（重）建。
  nextTick(initSortable)
  // 记下这一份长什么样：轮询下一拍拿到相同内容就不再走上面这一整套。
  sessionSignature = sessionSignatureOf(data)
}

// ---- 定位预览：在浏览器里把匹配元素框出来，人眼确认「生成时会点到谁」 ----
// peek.no 是当前展开的步骤号；只有它等于某一步时才在该步下面显示候选条。
const peek = ref({})

// 执行前等待的秒数弹层：同一时刻只开一个，值是步骤号。
const settleEditNo = ref(null)

async function peekTarget(step) {
  if (peek.value.no === step.no) {
    await closePeek()
    return
  }
  // 页面已经翻走的步骤在当前页面上一个匹配都数不到，后端只能回 no_candidate；
  // 直接说清楚原因，别让用户以为是定位本身没生成出来。
  if (step.target?.page_gone) {
    peek.value = {
      no: step.no,
      loading: false,
      count: 0,
      items: [],
      active: 0,
      note: '这一步录制时在别的页面，停止时页面已经翻走，当前页面框不出来；生成会使用录制时的定位'
    }
    return
  }
  await runPeek(step.no, null)
}

async function runPeek(no, index) {
  peek.value = { no, loading: true, count: 0, items: [], active: 0, note: '' }
  try {
    const { data } = await api.highlightRecordingStep(no, index, config.framework)
    if (!data.ok) {
      peek.value = { no, loading: false, count: 0, items: [], active: 0, note: peekErrorText(data) }
      return
    }
    peek.value = {
      no,
      loading: false,
      desc: data.desc,
      count: data.count,
      active: data.active,
      items: data.items || [],
      note: ''
    }
  } catch (error) {
    peek.value = { no, loading: false, count: 0, items: [], active: 0, note: errorText(error) }
  }
}

function peekErrorText(data) {
  if (data.reason === 'not_found') {
    return '当前页面上已经数不到这个元素了：这一步可能发生在别的页面，或页面已经跳转'
  }
  if (data.reason === 'frame_lost') return '页面已关闭或正在跳转，暂时框不出来'
  if (data.reason === 'no_frame') return '浏览器已关闭，无法框出元素'
  if (data.reason === 'no_candidate') return '这一步没有可用的定位'
  return data.detail || '框不出来'
}

async function choosePeek(index) {
  const { no, desc } = peek.value
  if (!no || !desc) return
  try {
    // 必须先落库再重画：重画用的是「当前选中」，顺序反了会框回原来那个。
    const { data } = await api.chooseRecordingTarget(no, desc, index)
    applySession(data)
    await runPeek(no, index)
    peek.value.note = `已记下：生成时取第 ${index + 1} 个`
  } catch (error) {
    ElMessage.warning(errorText(error))
  }
}

async function closePeek() {
  const had = !!peek.value.no
  peek.value = {}
  if (!had) return
  try {
    await api.clearRecordingHighlight()
  } catch {
    // 浏览器可能已经关了，清不掉也无所谓：浮层随页面一起消失。
  }
}

// ---- 定位详情：采用的到底是哪一条、此刻页面上还在不在、唯不唯一 ----
// 和准星的分工：准星是「把匹配圈出来我自己看」，这里是「给我一个结论 + 逐条候选」。
// 结论口径由后端和生成脚本共用（emit._locator_info），这里只负责翻译成人话。
const locDetail = ref({ open: false, loading: false, no: 0, error: '', data: null })
const locShowCandidates = ref(false)
// AI 选取只由用户手动点击触发：记录最近一次推荐理由，刷新/手选后清掉。
const locAiPicking = ref(false)
const locAiPick = ref(null)

const locAiCandidates = computed(() => (
  (locDetail.value.data && locDetail.value.data.candidates) || []
))
const canAiPick = computed(() => (
  !!locDetail.value.data
  && !locDetail.value.loading
  && !locAiPicking.value
  && !!String(config.model || '').trim()
  && locAiCandidates.value.some(row => row && row.count >= 1)
))
const aiPickTitle = computed(() => {
  if (!String(config.model || '').trim()) return '请先在配置里选择模型'
  if (!locAiCandidates.value.some(row => row && row.count >= 1)) return '当前没有可选的候选'
  return '让 AI 从当前候选里选一条更稳定的定位（仅手动触发）'
})

async function openLocDetail(step) {
  // 和行内 peek 共用页面上同一块浮层：先把 peek 收掉，否则关弹窗那一下会把它的框一起清掉。
  if (peek.value.no) await closePeek()
  locShowCandidates.value = false
  locAiPick.value = null
  locDetail.value = { open: true, loading: true, no: step.no, error: '', data: null }
  await runLocDetail(step.no)
}

async function runLocDetail(no) {
  if (!no) return
  locDetail.value.loading = true
  // 重新校验会拿到一份新的候选：上一条展开的「第几个」可能已经不在列表里了，
  // 留着它只会让下一次点行时看不出为什么没展开。
  locNthFor.value = ''
  locAiPick.value = null
  clearNthPeek()
  try {
    const { data } = await api.locateRecordingStep(no, config.framework)
    locDetail.value.data = data
    locDetail.value.error = ''
  } catch (error) {
    locDetail.value.data = null
    locDetail.value.error = errorText(error)
  } finally {
    locDetail.value.loading = false
  }
}

async function aiPickCandidate() {
  if (!canAiPick.value) return
  const no = locDetail.value.no
  locAiPicking.value = true
  locAiPick.value = null
  try {
    const { data } = await api.aiPickRecordingTarget(no, config.model, config.framework)
    const ai = data && data.ai_pick
    applySession(data)
    await runLocDetail(no)
    locAiPick.value = ai || null
    locNthFor.value = ''
    const nth = ai && typeof ai.nth === 'number' ? ai.nth : null
    ElMessage.success(nth ? `AI 已选取第 ${nth} 个匹配` : 'AI 已选取定位')
  } catch (error) {
    ElMessage.error(errorText(error) || 'AI 选取失败')
  } finally {
    locAiPicking.value = false
  }
}

async function onLocDetailClosed() {
  locDetail.value.data = null
  clearNthPeek()
  // 框是为这一次检查画的，关掉就撤掉，别在页面上留一堆编号。
  try {
    await api.clearRecordingHighlight()
  } catch {
    // 浏览器可能已经关了，撤不掉也无所谓。
  }
}

function frameworkShort(value) {
  // 弹窗那一行还要塞 kind / 命中数 / 校验时间，用 short 全称会把整行撑到换行。
  const hit = FRAMEWORKS.find(item => item.value === value)
  return hit ? hit.short : (value || '')
}

const locCheckedAt = computed(() => {
  const at = locDetail.value.data && locDetail.value.data.checked_at
  if (!at) return ''
  try {
    return new Date(at * 1000).toLocaleTimeString('zh-CN', { hour12: false })
  } catch {
    return ''
  }
})

// 采用的那条定位里写着会变的数字（「916终端总数」）：今天能跑，页面数据一更新就命中 0。
// 这不是功能坏了，是定位跟着数字一起变了——提取变量会报「读不到值」，而且报得离现场很远。
const locVolatile = computed(() => {
  const rows = (locDetail.value.data && locDetail.value.data.candidates) || []
  return rows.find((row) => row.adopted && row.volatile) || null
})

// 候选能不能点：命不中的（0 个）选了必然失败；多个匹配的还得先定「第几个」，
// 这里没有序号选择，硬选一条会在生成时按 .nth(0) 写出去、点错元素——
// 那比不让选更糟，所以只放行「唯一命中」的那条。
function canPickCandidate(row) {
  // 命中 0 个的选了必然跑不通；命中多个的现在也能选——点开选第几个。
  return Boolean(row && row.count >= 1)
}

function candidateTitle(row) {
  if (!row) return ''
  if (!row.count) return '这条此刻命不中，选了也跑不通'
  if (row.count > 1) return `命中 ${row.count} 个，点一下展开选第几个`
  if (row.adopted) return '生成时用的就是这条'
  if (row.volatile) return '这条定位里带着会变的数字，页面数据一更新就可能命不中'
  if (row.vendor) return '组件库给的类名：不依赖元素位置，但同一个页面上同类控件都叫这个名字'
  return '用这一条作为生成时的定位'
}

// 展开中/收起中的候选（按 desc 认，同一条候选只有一行）。
const locNthFor = ref('')
// 序号太多不铺满弹窗：20 个以上已经很难靠眼睛数了，后面的让人用准星在页面上看。
const NTH_OPTIONS_MAX = 12
function nthOptions(row) {
  const total = Math.min(Number(row?.count) || 0, NTH_OPTIONS_MAX)
  return Array.from({ length: total }, (_, i) => i + 1)
}

// 行上标的是「手动 · 第 N 个」还是「手动」：只有 count > 1 选过序号的才谈得上第几个。
function chosenNthLabel(row) {
  const index = locDetail.value.data && locDetail.value.data.chosen_index
  if (typeof index === 'number' && index >= 0 && row && row.count > 1) {
    return `手动 · 第 ${index + 1} 个`
  }
  return '手动'
}

function isChosenNth(row, n) {
  const data = locDetail.value.data || {}
  return data.chosen === row.desc && data.chosen_index === n - 1
}

// 序号上悬停时，在**被测页面**上把那个元素实心框出来：一排「1 2 3」光看数字
// 分不清谁是谁，尤其表格里同一列的几个按钮长得一模一样。
// 只预览、不落库——真采用仍然是点下去那一下（pickCandidate）。
const nthPeek = ref({ desc: '', n: 0 })
let nthPeekTimer = null

function previewNth(row, n) {
  if (!locDetail.value.open || !row || row.count < 2) return
  // 序号只对「这一条候选」有意义：两条候选的匹配顺序不一定一样，
  // 所以 desc 必须一起带上，否则框出来的可能是另一条候选的第 n 个。
  nthPeek.value = { desc: row.desc, n }
  const no = locDetail.value.no
  clearTimeout(nthPeekTimer)
  // 鼠标划过一排 12 个序号不该发 12 次跨线程命令：停住一下再画。
  nthPeekTimer = setTimeout(async () => {
    try {
      await api.highlightRecordingStep(no, n - 1, config.framework, row.desc)
    } catch {
      // 页面已经翻走 / 浏览器已关：这一步只是「看一眼是哪个」，
      // 框不出来就算了，不要用报错打断正在挑序号的人。
    }
  }, 160)
}

function clearNthPeek() {
  clearTimeout(nthPeekTimer)
  nthPeek.value = { desc: '', n: 0 }
}

// 手动选定：写的是「这条候选的第几个」，所以 index 要一起传（0 基）。
// index 留空表示「这条候选本来就唯一」，让后端别写 .nth(0) —— 对唯一匹配来说是多余的。
async function pickCandidate(row, index = null) {
  if (!canPickCandidate(row)) return
  // 多匹配的行第一下只是展开序号：直接采用会替用户猜「第 1 个」，
  // 而第 1 个往往不是他点的那个（同一排按钮里，顺序是按 DOM 走的）。
  if (row.count > 1 && index == null) {
    locNthFor.value = locNthFor.value === row.desc ? '' : row.desc
    return
  }
  const no = locDetail.value.no
  try {
    const { data } = await api.chooseRecordingTarget(no, row.desc, index)
    applySession(data)
    await runLocDetail(no)
    // 选完把展开收掉：结论已经在行上（手动 · 第 N 个）和「采用的定位」那一行里了。
    locNthFor.value = ''
    locAiPick.value = null
    ElMessage.success(index == null
      ? '已按这条定位生成'
      : `已按这条定位的第 ${index + 1} 个生成`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

const locVerdict = computed(() => {
  const data = locDetail.value.data
  if (!data) return { tone: '', title: '', sub: '' }
  if (!data.ok) {
    // 每种失败都要说清「为什么没结论」，否则用户会以为是定位坏了。
    const reasons = {
      no_target: ['这一步没有目标元素', '只有指向元素的步骤才带定位，断言和等待没有'],
      no_frame: ['看不到页面', '浏览器已经关了，或者这一步所在的标签页被关掉了'],
      no_candidate: ['录制时就没数到元素', '页面当时已经翻走，留下的候选在当前页面上都是 0 个'],
      frame_lost: ['这一步的页面已不存在', '所在 frame 已销毁，无法在当前页面校验'],
      overlay_failed: ['定位成功，但画框失败', '元素存在，页面仍在变化；可重试一次']
    }
    const hit = reasons[data.reason] || ['无法校验', String(data.reason || '')]
    return { tone: 'is-bad', title: hit[0], sub: hit[1] }
  }
  if (!data.count) {
    return { tone: 'is-bad', title: '当前页面上找不到它', sub: '定位没变，但此刻在页面里数到 0 个' }
  }
  if (data.count === 1) {
    return {
      tone: 'is-ok',
      title: '存在 · 唯一',
      sub: data.visible ? '此刻可见' : '此刻不可见（被折叠、滚出视口，或还在加载）'
    }
  }
  return {
    tone: 'is-warn',
    title: `存在，但匹配到 ${data.count} 个`,
    sub: `生成时会取第 ${(data.index || 0) + 1} 个`
  }
})

// ---- 定位待确认：不唯一就当场选，别留到「回列表再点准星」 ----
// 实测痛点：录得快时来不及选，等事后回到步骤列表再点准星，被测页面已经走远，
// 框出来的根本不是当时那几个元素，选了也是瞎选。所以新步骤一落地就弹这张卡，
// 趁着页面还是录制时的状态把「第几个」定下来；事后想改再走行尾的准星。
// 规则：当前框架下没有唯一候选（真·不唯一），或者页面上有多个同名元素、
// 只是靠结构路径碰巧唯一的（结构定位），两者都要当场选——后者正是「事后回列表
// 已经框错了」的主要来源。页面已翻走 / 元素已消失的步骤不弹，那时选了也是瞎选。
const locConfirm = ref(null)     // { no, label, desc, count, items, picked, note, loading, gone, returnUrl }
// 自动弹的（录制中）和用户点「逐条看」打开的（停止后）不是一回事：
// 前者一停录就必须收掉，后者是用户自己要看的，只要浏览器还活着就留着。
let locAuto = true
const locQueue = ref([])         // 等待确认的步骤号，录得快时会排队
const locPicking = ref(false)
const locDegrading = ref(false)
// 鼠标停在哪个候选上：图上和列表里的 A/B/C 要能互相指认，光靠字母还是容易看串行。
const hoverLoc = ref(null)
// 图默认聚焦到候选那一块（整页缩到 700px 里字太小）；点「看整页」才退回全图看上下文。
const locFull = ref(false)
const GOTO_STEP_REASONS = {
  no_url: '这一步没有记下页面地址，翻不回去',
  no_frame: '找不到可操作的页面，浏览器可能已经关了',
  goto_failed: '那一页打不开了'
}
// 上一轮已知的步骤号：null 表示还没拿到首帧快照（刚打开面板时不能把历史步骤都当成新的）
let seenStepNos = null

function freshSteps(list) {
  if (seenStepNos === null) return []
  return (list || []).filter(s => !seenStepNos.has(s.no))
}

function needsLocConfirm(step, auto = false) {
  const target = step.target
  if (!target || target.degraded) return false
  // 已经亲手确认过的步骤不再打扰。
  if (chosenOf(target)) return false
  const status = effectiveStatus(step)
  // fragile = 只能靠结构路径才唯一。它也要人看一眼，但不该在录制中自动弹：
  // 图标按钮多的时候每一下都弹，录制根本进行不下去。auto 只留给 ambiguous/suspect，
  // fragile 进停止后的「逐条确认」清单。
  if (status !== 'ambiguous' && status !== 'suspect') {
    if (!(status === 'fragile' && !auto)) return false
  }
  // 有「按下鼠标那一刻」的截图：页面跑没跑、元素有没有被这一下点击带走，都不影响在图上选。
  if (target.shot) return true
  // 没图就只能靠实时框选，那几种情况框出来是错的（页面已翻走 / 元素已被点走），不弹。
  return !(target.page_gone || target.unverified || target.vanished_after)
}

// 快照里的候选（target.matches.items）没带序号，只有框出来的那份才带：
// 统一按数组下标补一个，序号才和页面上的编号对得上。
function withIndex(items) {
  return (items || []).map((item, i) => ({ ...item, index: typeof item.index === 'number' ? item.index : i }))
}

// 行文本是弹窗的主判据：它在页面 pointerdown 那一刻就同步读进 payload 了，
// 导航再快也不会变；图只是用来确认位置。空白压成一个空格，长文本交给 CSS 截两行。
function rowLabel(item) {
  const text = String(item?.row || item?.text || item?.tag || '元素').replace(/\s+/g, ' ').trim()
  return text || '元素'
}

// 有没有一张能看的图：URL 有、且没有加载失败。没图时整块左栏收起，列表占满。
const hasShot = computed(() => !!(locConfirm.value?.shotUrl && !locConfirm.value?.shotMissing))

// 这个弹窗只属于「还活着的录制」：浏览器一关，后面所有命令都会 409「录制已结束」，
// 弹窗既选不了也关不掉，遮罩会把整页锁死。所以只要录制不能再回答，就立刻收掉。
function canAnswerLoc() {
  if (!session.value || session.value.browser_open === false) return false
  return !['closed', 'failed', 'cancelled'].includes(session.value.status)
}

// 只清本地状态，不碰后端（后端这时可能已经不可用了）。
function dropLocConfirm(reason) {
  restoreLocPanel()
  if (!locConfirm.value && !locQueue.value.length) return
  locConfirm.value = null
  locQueue.value = []
  hoverLoc.value = null
  if (reason) ElMessage.info(reason)
}

// 面板窗口只有 420~900 宽，弹窗 append-to-body 到窗口里就只能拿到 568，
// 单列之下 1600 宽的帧缩到 0.33 倍——图上的字只剩 4px，等于没有图。
// 所以弹窗一出现就把窗口临时放大到双栏宽度。恢复不放在这个 watch 里：
// closeLocConfirm 会先置空、220ms 后才开下一条，在这里收窗口就会「缩回去再撑开」。
// 只在并排模式（panel=1）这么做：嵌入模式和主窗口本来就够宽。
let locPanelWide = false
watch(locConfirm, async (val) => {
  if (!panelMode.value || !val || locPanelWide) return
  locPanelWide = true
  try {
    await api.expandRecordingPanel()
  } catch (error) {
    // 放大失败就退回窄窗口单列：弹窗本身还能用，不该因此拦住录制。
    locPanelWide = false
  }
})

// 弹窗全部处理完（队列空了）才把窗口摆回去。走这里的只有三处：最后一条点完、
// dropLocConfirm（录制结束）、页面卸载。
function restoreLocPanel() {
  if (!locPanelWide) return
  locPanelWide = false
  api.restoreRecordingPanel().catch(() => {
    // 会话已结束 / 窗口已经关了：没有可恢复的东西。
  })
}

function trackLocConfirm(fresh, data) {
  // 停录/暂停期间不再弹：那已经不是「当场」了，硬弹只会打断收尾。
  if (data.status !== 'recording' || data.paused) return
  // 有独立面板窗口时，这条队列归面板管；主配置页连排队都不要参与，
  // 否则面板处理完、这边还留着一条旧的，切回来又弹一次。
  if (!panelMode.value && !embedMode.value && data.panel) return
  if (!canAnswerLoc()) return
  const hits = fresh.filter(s => needsLocConfirm(s, true)).map(s => s.no)
  if (!hits.length) return
  locQueue.value = [...locQueue.value, ...hits.filter(no => no !== locConfirm.value?.no)]
  if (!locConfirm.value) openNextLocConfirm(true)
}

// 停止后逐条过一遍：录制中漏掉的（页面跑掉了、当场点了「稍后再选」）在这里补齐。
// 每条都能「回到那一步的页面」重新框——这正是录制中来不及做的动作。
function startLocReview() {
  const hits = steps.value.filter(reviewable).map(s => s.no)
  if (!hits.length) {
    ElMessage.info('没有需要确认的步骤')
    return
  }
  // 「逐条看」要靠浏览器重新框选 / 翻回那一页；浏览器关了就只能走录制时的快照，
  // 打开也只会是一张点不动的卡。
  if (!canAnswerLoc()) {
    ElMessage.info('浏览器已关闭，没法逐条确认了；可以在步骤行里看当时记下的定位')
    return
  }
  // 弹窗归面板窗口：主配置页点这个按钮只会攒一条看不见的队列，直接说清楚去哪儿点。
  if (!locOwner.value) {
    ElMessage.info('逐条确认在录制面板窗口里进行：切到面板，点同一个按钮即可')
    return
  }
  locQueue.value = hits.filter(no => no !== locConfirm.value?.no)
  if (!locConfirm.value) openNextLocConfirm(false)
}

async function openNextLocConfirm(auto = true) {
  if (locConfirm.value || !locQueue.value.length) return
  // 排队期间录制可能已经结束（上一条点完到这一条之间有 220ms），别再开。
  if (!canAnswerLoc()) {
    dropLocConfirm()
    return
  }
  const [no, ...rest] = locQueue.value
  locQueue.value = rest
  const step = steps.value.find(s => s.no === no)
  if (!step) {
    openNextLocConfirm(auto)
    return
  }
  const snap = step.target?.matches
  // 按下鼠标那一刻的截图：有它就不再去动真实页面（highlight 会 scrollIntoView，
  // 等于替用户把页面滚了），弹窗自己就能说清楚。
  const shot = step.target?.shot
  hoverLoc.value = null
  locFull.value = false
  locAuto = auto
  locConfirm.value = {
    no,
    label: stepDescription(step),
    loading: !shot,
    // 先用录制时存的快照垫底：浏览器那边框不出来时，列表至少还是当时那几个。
    desc: snap?.desc || '',
    count: snap?.count || 0,
    items: withIndex(snap?.items),
    // 录制时点的是第几个：用来在图上把「原来那一下」标出来。没选过就取主候选的序号。
    active: chosenOf(step.target)?.index ?? step.target?.primary?.index ?? null,
    picked: null,
    note: '',
    shot,
    shotUrl: shot?.id ? api.recordingStepShotUrl(no, shot.id) : '',
    // 截图失败的原因：后端现在会把「页面跳走了 / 截图超时 / 浏览器关了」带上来。
    shotError: shot?.error || '',
    shotMissing: false,
    // 停止后复核时页面可能已经翻走：图仍然是按下那一刻的，但界面要说明这件事。
    pageGone: !!step.target?.page_gone,
    // 页面跑掉时的兜底入口；有截图这条路径根本不走它。
    gone: false,
    returnUrl: '',
    reopening: false,
    returning: false
  }
  if (shot) return
  // 没有截图（按下时页面已在变）：退回让浏览器重新框一次，至少还能看实时的那几个。
  if (peek.value.no) await closePeek()
  await refreshLocConfirm(no)
}

/** 让浏览器重新框一次这一步的目标。页面跑了就标 gone，界面据此给出「回去看」。 */
async function refreshLocConfirm(no) {
  try {
    const { data } = await api.highlightRecordingStep(no, null, config.framework)
    if (!locConfirm.value || locConfirm.value.no !== no) return
    if (data.ok) {
      locConfirm.value = {
        ...locConfirm.value,
        loading: false,
        desc: data.desc,
        count: data.count,
        items: withIndex(data.items),
        active: data.active,
        gone: false
      }
    } else {
      locConfirm.value = {
        ...locConfirm.value,
        loading: false,
        // not_found / frame_lost 才是「页面跑掉了」，重开那一页能救；
        // no_candidate 这类是定位本身没候选，回去也白回。
        gone: data.reason === 'not_found' || data.reason === 'frame_lost',
        note: `${peekErrorText(data)}；只能按录制时的快照选`
      }
    }
  } catch (error) {
    if (!locConfirm.value || locConfirm.value.no !== no) return
    locConfirm.value = { ...locConfirm.value, loading: false, note: errorText(error) }
  }
}

// 用录制时记下的地址把那一页重新打开（不走浏览器后退，那个在 SPA 上会退飞）。
async function reopenStepPage() {
  const current = locConfirm.value
  if (!current || current.reopening) return
  current.reopening = true
  try {
    const { data } = await api.gotoRecordingStepDoc(current.no)
    if (!locConfirm.value || locConfirm.value.no !== current.no) return
    if (!data.ok) {
      ElMessage.warning(GOTO_STEP_REASONS[data.reason] || '翻不回那一步的页面')
      return
    }
    locConfirm.value = { ...locConfirm.value, returnUrl: data.return_url || '', note: '' }
    // 回来了再框一次，这次元素应该在页面上。
    await refreshLocConfirm(current.no)
    if (!locConfirm.value?.count) {
      locConfirm.value = {
        ...locConfirm.value,
        note: '页面回来了，但这一步的元素已经不在了（数据变了或列表刷新过）'
      }
    }
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    if (locConfirm.value) locConfirm.value.reopening = false
  }
}

async function returnFromStepPage() {
  const current = locConfirm.value
  if (!current || current.returning) return
  current.returning = true
  try {
    const { data } = await api.gotoRecordingBack()
    if (!locConfirm.value || locConfirm.value.no !== current.no) return
    locConfirm.value = {
      ...locConfirm.value,
      returnUrl: '',
      note: data.ok ? '已回到刚才的页面' : '回不去了，那一页可能已经关掉'
    }
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    if (locConfirm.value) locConfirm.value.returning = false
  }
}

// 图的宽高比交给 CSS：弹窗宽高怎么变，图都按原比例缩放，框的百分比定位依然对得上。
// 不写死宽高是因为面板窗口可能只有 600px，硬撑会把图拉变形。
const shotStageStyle = computed(() => {
  const shot = locConfirm.value?.shot
  if (!shot?.w || !shot?.h) return {}
  const rect = focusRect.value
  return { '--shot-ratio': String((rect?.w || shot.w) / (rect?.h || shot.h)) }
})

// ---- 聚焦：整页图直接缩进 500px 的框里是 0.26 倍，字糊、框叠 ----
// 所以按候选的外接矩形裁一块出来放大，其余部分留在画布外（overflow:hidden 裁掉）。
// 数值都是**截图像素**（跟 shot.w/h 同一套坐标），百分比换算交给 CSS。
const FOCUS_PAD = 44          // 框外留多少上下文：太少认不出在哪，太多又白占地方
const FOCUS_COVER = 0.9       // 聚焦区占满整图就别放大了，放大反而看不出两者关系
const FOCUS_RATIO_MIN = 1.15  // 画面比例下限：窄成一条竖缝没法看
const FOCUS_RATIO_MAX = 3.0   // 上限：一行表格压成一条横缝也一样
// 窗口最窄留多少页面像素。这个数直接决定放大倍数：画布约 460 宽，460/150 ≈ 3 倍。
// 再窄就是拿几十个像素硬撑，糊得认不出；再宽又回到「18px 的图标只有 29px」。
const FOCUS_MIN_PX = 150

// 元素落在截图里的那一块；完全在图外（滚动出视口）返回 null。
function visibleBox(item, shot) {
  const left = Math.max(0, item.x || 0)
  const top = Math.max(0, item.y || 0)
  const right = Math.min(shot.w, (item.x || 0) + (item.w || 0))
  const bottom = Math.min(shot.h, (item.y || 0) + (item.h || 0))
  if (right - left < 1 || bottom - top < 1) return null
  return { left, top, right, bottom }
}

// 行矩形：候选在表格里时，按钮都在最右列，只按元素矩形聚焦会得到一条竖缝，
// 看不到「张三还是李四」。聚焦和缩略图用整行，画框仍然画在按钮上。
function rowBox(item) {
  if (typeof item.row_w === 'number' && item.row_w > 0) {
    return { x: item.row_x || 0, y: item.row_y || 0, w: item.row_w, h: item.row_h || item.h || 0 }
  }
  return { x: item.x || 0, y: item.y || 0, w: item.w || 0, h: item.h || 0 }
}

function visibleRowBox(item, shot) {
  const box = rowBox(item)
  const left = Math.max(0, box.x)
  const top = Math.max(0, box.y)
  const right = Math.min(shot.w, box.x + box.w)
  const bottom = Math.min(shot.h, box.y + box.h)
  if (right - left < 1 || bottom - top < 1) return null
  return { left, top, right, bottom }
}

const focusRect = computed(() => {
  const shot = locConfirm.value?.shot
  if (!shot?.w || !shot?.h) return null
  const full = { x: 0, y: 0, w: shot.w, h: shot.h }
  if (locFull.value) return full
  const boxes = (locConfirm.value.items || []).map(it => visibleRowBox(it, shot)).filter(Boolean)
  if (!boxes.length) return full
  let left = Math.min(...boxes.map(b => b.left)) - FOCUS_PAD
  let top = Math.min(...boxes.map(b => b.top)) - FOCUS_PAD
  let right = Math.max(...boxes.map(b => b.right)) + FOCUS_PAD
  let bottom = Math.max(...boxes.map(b => b.bottom)) + FOCUS_PAD
  const cx = (left + right) / 2
  const cy = (top + bottom) / 2
  let w = Math.max(right - left, 1)
  let h = Math.max(bottom - top, 1)
  // 只有宽度要设下限：高度靠下面的比例钳制就够，硬给它兜个「至少四分之一屏」
  // 反而会把一行按钮压成半屏白。
  w = Math.max(w, Math.min(FOCUS_MIN_PX, shot.w))
  // 先按中心把比例拉进可看的区间，再夹回图内（夹完可能比例略变，无所谓，本来就只是观感）
  if (w / h > FOCUS_RATIO_MAX) h = w / FOCUS_RATIO_MAX
  else if (w / h < FOCUS_RATIO_MIN) w = h * FOCUS_RATIO_MIN
  w = Math.min(w, shot.w)
  h = Math.min(h, shot.h)
  const x = Math.min(Math.max(cx - w / 2, 0), shot.w - w)
  const y = Math.min(Math.max(cy - h / 2, 0), shot.h - h)
  // 候选散在整页四角时（占九成以上）退回整页：放大也框不住「它们在哪」
  if (w >= shot.w * FOCUS_COVER && h >= shot.h * FOCUS_COVER) return full
  return { x, y, w, h }
})

// 整张图放在「聚焦框」坐标系里的位置：负偏移 + 按比例撑大。
// 用百分比而不是 px，是因为画布宽度由 CSS 决定（面板 600 和弹窗 900 算不出来同一个值）。
const shotInnerStyle = computed(() => {
  const shot = locConfirm.value?.shot
  const rect = focusRect.value
  if (!shot?.w || !shot?.h || !rect) return {}
  return {
    left: (-rect.x / rect.w) * 100 + '%',
    top: (-rect.y / rect.h) * 100 + '%',
    width: (shot.w / rect.w) * 100 + '%',
    height: (shot.h / rect.h) * 100 + '%'
  }
})

// 截图里的框：百分比相对整张图（shot-inner 就是整张图），聚焦与否都一样，不用改。
// 完全在视口外的元素（截图里根本没有它）不画框，只在下面对应那条上标「不可见」。
function shotBoxStyle(item) {
  const shot = locConfirm.value?.shot
  if (!shot || !shot.w || !shot.h) return { display: 'none' }
  const box = visibleBox(item, shot)
  if (!box) return { display: 'none' }
  return {
    left: (box.left / shot.w) * 100 + '%',
    top: (box.top / shot.h) * 100 + '%',
    width: ((box.right - box.left) / shot.w) * 100 + '%',
    height: ((box.bottom - box.top) / shot.h) * 100 + '%'
  }
}

// 字母徽标压在框的左上角会盖住元素开头的字，上方有地方就挪到框外面去。
// 截图坐标和渲染尺寸基本是 1:1（聚焦就是为了这个），所以直接按截图像素判断。
const TAG_OUT_SPACE = 20
function shotTagOutside(item) {
  const shot = locConfirm.value?.shot
  const rect = focusRect.value
  if (!shot || !rect) return false
  const box = visibleBox(item, shot)
  return !!box && box.top - rect.y >= TAG_OUT_SPACE
}

// ---- 候选证件照：把同一张截图当放大镜用 ----// 不走 background-size 是因为元素宽高差太多（图标 16、容器 400），
// 直接摆一张按比例缩放、按元素中心对齐的 img 更稳，还能顺手在里面画个圈。
const THUMB_W = 64
const THUMB_H = 40
const THUMB_FILL = 0.92       // 行图最多占缩略图多宽，剩下的留作上下文
const LOC_TAGS = 'ABCDEFGHIJ' // 只列前 10 个，字母够用

function locTag(index) {
  return LOC_TAGS[index] || String((index || 0) + 1)
}

// 缩略图只取行的左侧一截（姓名/手机）：整行 1400px 缩到 64px 什么都看不清，
// 但取 260px 至少能看出「不是同一行」；可读的文字由卡片本身承担，不靠这张小图。
// 取「行高 × 缩略图比例」这么宽：整行缩进去只有一条细线，按高度裁一段
// 至少能把姓名放到 ~10px，扫一眼能看出不是同一行。
function thumbBox(item) {
  const box = rowBox(item)
  const ratio = THUMB_W / THUMB_H
  const h = box.h || item.h || THUMB_H
  const w = Math.min(box.w || h * ratio, h * ratio)
  return { x: box.x, y: box.y, w, h }
}

function thumbable(item) {
  const shot = locConfirm.value?.shot
  const box = thumbBox(item)
  if (!shot?.w || !shot?.h || !box.w || !box.h) return false
  return box.x < shot.w && box.y < shot.h && box.x + box.w > 0 && box.y + box.h > 0
}

// 最多 1:1：放大只会把本来就几十像素的区域插值成一团糊，不如按原尺寸给个窗口。
function thumbScale(item) {
  return Math.min(1, (THUMB_W * THUMB_FILL) / Math.max(thumbBox(item).w || 1, 1))
}

function thumbImgStyle(item) {
  const shot = locConfirm.value?.shot
  if (!shot) return { display: 'none' }
  const box = thumbBox(item)
  const scale = thumbScale(item)
  const cx = box.x + box.w / 2
  const cy = box.y + box.h / 2
  return {
    width: shot.w * scale + 'px',
    height: shot.h * scale + 'px',
    left: Math.round((THUMB_W / 2 - cx * scale) * 10) / 10 + 'px',
    top: Math.round((THUMB_H / 2 - cy * scale) * 10) / 10 + 'px'
  }
}

// 「允许降级」：不看这个，生成时按最窄候选 + 录制时的序号写。落库之后这条不再追问。
async function degradeLocConfirm() {
  const current = locConfirm.value
  if (!current || locDegrading.value) return
  locDegrading.value = true
  try {
    const { data } = await api.degradeRecordingTarget(current.no)
    applySession(data)
    closeLocConfirm()
  } catch (error) {
    if (!canAnswerLoc() || /录制已结束|没有录制/.test(errorText(error))) {
      dropLocConfirm('录制已结束，这一步的定位已留到步骤列表')
    } else {
      ElMessage.warning(errorText(error))
    }
  } finally {
    locDegrading.value = false
  }
}

async function pickLocConfirm(index) {
  const current = locConfirm.value
  if (!current || current.loading || locPicking.value || !current.desc) return
  locPicking.value = true
  try {
    // 先落库再重画，和行内准星同一个顺序，否则会框回原来那个。
    const { data } = await api.chooseRecordingTarget(current.no, current.desc, index)
    applySession(data)
    if (!locConfirm.value || locConfirm.value.no !== current.no) return
    locConfirm.value = {
      ...locConfirm.value,
      picked: index,
      note: `已记下：生成时用 ${locTag(index)}`
    }
    // 页面上把红框挪到选中的那个，「就是它」这件事用眼睛再确认一次。
    await api.highlightRecordingStep(current.no, index, config.framework)
  } catch (error) {
    if (!canAnswerLoc() || /录制已结束|没有录制/.test(errorText(error))) {
      dropLocConfirm('录制已结束，这一步的定位已留到步骤列表')
    } else {
      ElMessage.warning(errorText(error))
    }
  } finally {
    locPicking.value = false
  }
}

function acceptLocConfirm() {
  if (!locConfirm.value || locConfirm.value.picked == null) return
  closeLocConfirm()
}

function deferLocConfirm() {
  closeLocConfirm()
}

async function closeLocConfirm() {
  const current = locConfirm.value
  locConfirm.value = null
  // 关卡片时人还站在「回去看」的那一页：先把浏览器送回离开的地方再开下一条，
  // 否则下一条会在跳转途中去框选，一个都框不到。
  if (current && current.returnUrl) {
    try {
      await api.gotoRecordingBack()
    } catch {
      // 回不去不影响确认，别把这条卡住
    }
  }
  if (locQueue.value.length) {
    // 上一条的「就这个」可能刚点完，留一拍再切下一条，避免卡片内容闪一下。
    const auto = locAuto
    window.setTimeout(() => openNextLocConfirm(auto), 220)
    return
  }
  // 队列空了才算真的选完：把窗口摆回原来的宽度和位置。
  // 还有下一条的话上面已经 return，窗口保持放大，下一条不用再跳一次。
  restoreLocPanel()
  // 没有排队时把页面上的框清掉；行内准星还开着的话，框归它管。
  if (!peek.value.no) api.clearRecordingHighlight().catch(() => {})
}

// 步骤被删掉时卡片要跟着消失，否则会对着不存在的步骤选序号。
watch(steps, (list) => {
  const current = locConfirm.value
  if (!current) return
  if (!list.some(step => step.no === current.no)) closeLocConfirm()
})

async function loadCurrent() {
  try {
    const { data } = await api.getRecordingCurrent()
    // 内容没变就什么都不做。这里不能图省事把 data 直接塞进去：整棵列表会重渲染
    // 一遍（220ms），而暂停 / 空转时快照连一个字节都不会变。
    if (sessionSignatureOf(data) !== sessionSignature) applySession(data)
  } catch (error) {
    if (error.response && error.response.status === 404) {
      session.value = null
      // 会话没了，弹窗也就没有回答的对象了；留着就是一块关不掉的遮罩。
      dropLocConfirm('录制已结束，这一步的定位已留到步骤列表')
    }
  }
  // 会话状态决定轮询频率：停录后仍要看生成进度（两个窗口共用这份状态），
  // 所以不能像以前那样一停就彻底不轮了，只是把频率降下来。
  syncPolling()
}

function startPolling(ms = 1000) {
  if (pollTimer && pollMs === ms) return
  if (pollTimer) clearInterval(pollTimer)
  pollMs = ms
  pollTimer = setInterval(loadCurrent, ms)
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = null
  pollMs = 0
}

function syncPolling() {
  if (!pollEnabled) return
  const status = session.value?.status
  if (!status) {
    stopPolling()
    stopEventStream()
    return
  }
  // 回放时把轮询提到 300ms：每步只隔几十毫秒，1 秒一拉会「一步没亮就跳了三步」，
  // 用户根本看不出停在哪。回放一停，下一次 syncPolling 会自动回到正常频率。
  if (replayRunning.value) {
    stopEventStream()
    startPolling(300)
    return
  }
  // starting 也要轮询：并排面板窗口是在录制启动过程中打开的，抓不到主页面那次状态跳变。
  const live = status === 'recording' || status === 'starting'
  // 录制中换成事件流：只拉几十字节的增量游标，有新事件才去取完整快照。
  // 原来是 1 秒拉一次完整快照，弹窗要等最多 1 秒才出现——那时页面早跳走了。
  // 完整轮询留着兜底（状态跳变、另一个窗口的操作），但不指望它赶时间。
  if (live) startEventStream()
  // 停止后浏览器还开着：拾取、暂停照样能在页面里就地切换（拾取模式下按 Esc 退出）。
  // 事件流降速到 1 秒继续跟着，不然面板要等 2 秒的完整轮询才发现状态变了。
  else if (isStopped.value && browserOpen.value) startEventStream(1000)
  else stopEventStream()
  // 生成中回到 1 秒：阶段要跟得上进度条的推进，2 秒一跳会显得卡顿。
  startPolling(live || emitRunning.value ? 1000 : 2000)
}

// ---- 事件流：让「新步骤」尽快到达界面 ----
// 后端一直有这个游标接口（/recording/events），只是前端从来没用过。
let eventCursor = -1
let eventSessionId = null
let eventTimer = null
let eventMs = 0
let eventBusy = false

function startEventStream(ms = 200) {
  if (eventTimer && eventMs === ms) return
  stopEventStream()
  eventMs = ms
  eventTimer = setInterval(pollRecordingEvents, ms)
}

function stopEventStream() {
  if (eventTimer) clearInterval(eventTimer)
  eventTimer = null
  eventMs = 0
}

async function pollRecordingEvents() {
  // 上一跳还没回来就跳过这一拍，别在慢请求上堆队列。
  if (!pollEnabled || eventBusy) return
  eventBusy = true
  try {
    const { data } = await api.getRecordingEvents(eventCursor)
    const cursor = typeof data.cursor === 'number' ? data.cursor : eventCursor
    let reload = false
    if (cursor !== eventCursor) {
      eventCursor = cursor
      reload = true
    }
    // 拾取 / 暂停可以在页面里就地切换（拾取模式下按 Esc 退出），游标不会动。
    // 只比「有没有新步骤」的话，界面会一直停在旧状态：按钮还写着「退出拾取」，人却发现没反应。
    if (typeof data.pick === 'boolean' && data.pick !== session.value?.pick) reload = true
    if (typeof data.paused === 'boolean' && data.paused !== session.value?.paused) reload = true
    if (reload) await loadCurrent()
  } catch {
    // 会话没了或接口挂了：退回普通轮询，别每秒五次打 404。
    stopEventStream()
  } finally {
    eventBusy = false
  }
}

watch(() => session.value?.status, () => syncPolling())

// 抽屉里的「开始录制」：开成功才收抽屉。失败了继续留在配置上，
// 缺哪项当场看得到，不用再点开一次找错误。
async function startFromConfig() {
  await startRecording()
  if (session.value) configOpen.value = false
}

// 工具栏那颗「开始」：配置没填全就别先报错，直接把配置送到眼前。
// 面板模式下配置是内联卡，展开它而不是打开抽屉。
function onStartClick() {
  if (actionEditBlocked()) return
  if (!configReady.value) {
    if (compactMode.value) configExpanded.value = true
    else configOpen.value = true
    return
  }
  // 已经有步骤：点「开始」现在会清空它们，所以先问一句。
  // 没有步骤（系统刚打开）就直接开面板，不打扰。
  if (steps.value.length) {
    startChoice.visible = true
    return
  }
  startRecording(false)
}

// 继续录制：保留步骤，重开浏览器接着录。走的是后端的续录机制
// （start_new 的 restore_steps），步骤从服务端完整 IR 取，不经过前端。
function startContinue() {
  startChoice.visible = false
  startRecording(true)
}

function startFresh() {
  startChoice.visible = false
  startRecording(false)
}

async function startRecording(keepSteps = false) {
  const url = (config.baseUrl || '').trim()
  if (!/^https?:\/\//.test(url)) {
    ElMessage.warning('请先填写以 http:// 或 https:// 开头的录制起始地址')
    return
  }
  starting.value = true
  genResult.value = null
  genError.value = null
  localPending.value = false
  // 新录制 = 新步骤：上一份任务书不能再用了，留着只会让人误点执行。
  planState.value = null
  planNotes.value = []
  planError.value = null
  planPending.value = false
  closePlanSheet()
  try {
    const { data } = await api.startRecording(url, {
      model: config.model,
      workspace: config.workspace.trim(),
      framework: config.framework,
      // 录制窗口是新的浏览器 profile，模型/工作区/框架这三项不随请求带过去就会丢。
      // target_path 可以留空：停止录制后由任务书按项目约定定位置。
      target_path: config.targetPath.trim(),
      title: config.title.trim(),
      python: (config.python || '').trim(),
      // 并排窗口的宽度跟嵌入模式那块面板取同一个值（localStorage 记忆）。
      // 这里带的是「当前实际宽度」：收起行时就是 420，展开时是记忆值。
      panel_width: panelWidth.value,
      // 录制窗口是独立浏览器 profile：深浅模式和配色都要带过去，否则面板会掉回默认。
      theme: appTheme.value,
      palette: appPalette.value,
      // 继续录制：让后端把当前会话的步骤带进新会话（保留编号、别名和定位）。
      keep_steps: keepSteps
    })
    draft.value = null
    rememberRecentUrl(url)
    applySession(data)
    // 被测系统拒绝被 iframe 嵌入时后端会自动换成独立窗口，不说明白用户会以为弹错了窗。
    if (data.notice) {
      ElMessage({ message: data.notice, type: 'warning', duration: 10000, showClose: true })
    }
  } catch (error) {
    ElMessage.error(errorText(error))
    await loadCurrent()
  } finally {
    starting.value = false
  }
}

// ---- 录制存档：录不完先存下来，下次从「录制记录」里续录 ----
const savingDraft = ref(false)
const draftSaved = ref(null)
// 保存弹窗：名字是列表里唯一的辨认依据，落库前必须先有。
const saveDialog = ref({ open: false, name: '', steps: 0, host: '', updating: false })
const saveNameInput = ref(null)

function draftTime(value) {
  if (!value) return ''
  const d = new Date(value)
  const pad = n => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function hostOf(value) {
  try {
    return new URL(String(value || '')).host || ''
  } catch {
    return ''
  }
}

// 图标按钮没有文字，说明全在 title 里：没存过说清存到哪、存过说清这是更新。
const draftTip = computed(() => {
  if (savingDraft.value) return '正在保存…'
  if (!session.value || !session.value.draft_id) {
    return '保存这次录制：起个名字，存到「录制记录」，下次可以接着录'
  }
  const when = draftSaved.value ? draftTime(draftSaved.value.updated_at) : ''
  const count = draftSaved.value ? draftSaved.value.step_count : steps.value.length
  const name = draftSaved.value && draftSaved.value.title ? `「${draftSaved.value.title}」` : '存档'
  return `更新${name}${count ? ` · ${count} 步` : ''}${when ? ` · ${when}` : ''}`
})

// ---- 未保存检测：停止录制 / 去生成任务书之前先问一句 -------------------------
// 步骤只活在当前会话里：没存成存档，停完关窗、或者开始下一次录制就找不回来了。
// 后端比的是「语义指纹」（剔掉复核会变的 count / status 那一类字段），这里只负责
// 问一句、存一次。存档本身仍是一次快照，浏览器和录制状态都不动。
let draftWaiter = null
// 用户点过「不保存，继续」的那一版内容：停止之后马上又点「生成任务书」时，
// 内容没变就不再问第二遍；真改了内容才会重新问。存过一次就清空。
let draftSkipped = ''
let draftChecking = false

function draftConfig() {
  return {
    title: (config.title || '').trim(),
    workspace: (config.workspace || '').trim(),
    framework: config.framework,
    target_path: (config.targetPath || '').trim(),
    model: config.model,
    python: (config.python || '').trim()
  }
}

function draftChangeText(info) {
  if (info.never_saved) {
    return '这次录制还没有存档，停止后这些步骤只在本次有效（关窗或重新开录就找不回来了）。'
  }
  const when = info.saved_at ? `上次存档 ${draftTime(info.saved_at)}` : '上次存档之后'
  const bits = []
  if (info.saved_steps !== info.current_steps) {
    bits.push(`步骤从 ${info.saved_steps} 变成 ${info.current_steps}`)
  }
  if (info.changed && info.changed.length) bits.push(info.changed.join('、'))
  return `${when}又有改动：${bits.join('；') || '内容变了'}。`
}

// 三选一：保存并继续 / 不保存继续 / 取消（右上叉或 Esc）。
// 用 distinguishCancelAndClose 才分得清「按钮取消」和「关掉弹窗」——
// 前者是「不保存，继续」，后者是「算了，别停」。
async function askUnsavedDraft(info) {
  const message = [
    draftChangeText(info),
    '现在存一下？停止之后浏览器会关，没存的部分就只剩内存里那一份。'
  ].join('\n')
  try {
    await ElMessageBox.confirm(message, '还有改动没保存', {
      confirmButtonText: '保存并继续',
      cancelButtonText: '不保存，继续',
      distinguishCancelAndClose: true,
      closeOnClickModal: false,
      type: 'warning',
      customClass: 'unsaved-draft-box'
    })
    return 'save'
  } catch (action) {
    return action === 'cancel' ? 'skip' : 'cancel'
  }
}

async function persistDraft(name) {
  savingDraft.value = true
  try {
    const { data } = await api.saveRecordingDraft({ ...draftConfig(), title: name })
    draftSaved.value = data.draft
    // 录制名称和用例名称是同一个字段：保存后回填，生成时用的就是它。
    config.title = name
    if (session.value) session.value = { ...session.value, draft_id: data.draft.id }
    draftSkipped = ''
    ElMessage.success(`已存档「${name}」· ${data.draft.step_count} 步`)
    return true
  } catch (error) {
    // 存不下来就别继续：继续下去这些改动就真丢了。
    ElMessage.error('存档失败，已停在原地：' + errorText(error))
    return false
  } finally {
    savingDraft.value = false
  }
}

// 没名字时借现有命名弹窗：存档必须有名字（列表里唯一的辨认依据），
// 存完由 commitSaveDraft 回调 resolve，接着做原来的动作。
function openSaveDraftAndWait() {
  if (actionEditBlocked()) return Promise.resolve(false)
  if (savingDraft.value || !steps.value.length) return Promise.resolve(false)
  return new Promise((resolve) => {
    draftWaiter = resolve
    openSaveDraft()
  })
}

function finishDraftWaiter(ok) {
  const resolve = draftWaiter
  draftWaiter = null
  if (resolve) resolve(ok)
}

function onSaveDialogClosed() {
  finishDraftWaiter(false)
}

async function saveDraftInline(info) {
  const name = (config.title || '').trim() || String((info && info.title) || '').trim()
  if (!name) return openSaveDraftAndWait()
  if (!config.title) config.title = name
  return persistDraft(name)
}

// 任何「会丢步骤」的收尾都先过这里。返回 false 表示用户选择取消，调用方必须停手。
async function ensureDraftSaved() {
  // 一步没录就没什么可丢的；否则每次点停止都弹一次，反而让人学会闭眼确认。
  if (!steps.value.length) return true
  // 连点两个出口时别叠出两个确认框：后一个直接当作取消。
  if (draftChecking) return false
  draftChecking = true
  let info
  try {
    const { data } = await api.checkRecordingDraft(draftConfig())
    info = data
  } catch (error) {
    // 状态查不出来不该拦着收尾：说一声放行，别让人卡在一个网络错误上。
    ElMessage.warning('没能确认存档状态：' + errorText(error))
    return true
  } finally {
    draftChecking = false
  }
  if (!info || !info.dirty) return true
  // 同一版内容刚被「不保存，继续」过一次：别追着再问。
  if (info.digest && info.digest === draftSkipped) return true
  const action = await askUnsavedDraft(info)
  if (action === 'cancel') return false
  if (action === 'skip') {
    draftSkipped = info.digest || ''
    return true
  }
  return saveDraftInline(info)
}

async function startPlan() {
  if (!(await ensureDraftSaved())) return
  runPlan(false)
}

function openSaveDraft() {
  if (actionEditBlocked()) return
  if (savingDraft.value || !steps.value.length) return
  saveDialog.value = {
    open: true,
    // 默认带出用例名称：两者本来就是同一个名字，用户只改需要改的部分。
    // 默认带出名字：本窗口的用例名称 → 会话记着的存档名（面板保存过、这里是另一个窗口）。
    name: (config.title || '').trim() || ((session.value && session.value.draft_title) || ''),
    steps: steps.value.length,
    host: hostOf(session.value && session.value.base_url ? session.value.base_url : config.baseUrl),
    updating: !!(session.value && session.value.draft_id)
  }
  nextTick(() => {
    if (saveNameInput.value && saveNameInput.value.focus) saveNameInput.value.focus()
  })
}

// 保存只是一次快照：浏览器、暂停状态、录制状态都不动，用户可以接着录。
// 同一条会话再存一次是更新，不会在记录里堆副本（draft_id 由后端记在会话上）。
async function commitSaveDraft() {
  const name = (saveDialog.value.name || '').trim()
  if (!name) {
    ElMessage.warning('给这次录制起个名字')
    return
  }
  // 草稿只存步骤和定位（drafts._lean_target 会剥掉 shot / matches）。
  // 还有未确认的步骤时，续录后它们既没有当时的图、也没有候选行文本，
  // 只能按录制时的定位生成或重新框选——这件事必须现在说清楚，不能等续录才发现。
  if (reviewCount.value > 0) {
    try {
      await ElMessageBox.confirm(
        `还有 ${reviewCount.value} 步定位未确认。存档不会保存这些步骤的截图和候选行，` +
        '续录后只能按录制时的定位生成，或者重新框选。',
        '先存档，还是先处理完？',
        { confirmButtonText: '仍然保存', cancelButtonText: '先处理', type: 'warning' }
      )
    } catch (error) {
      return
    }
  }
  savingDraft.value = true
  try {
    const { data } = await api.saveRecordingDraft({ ...draftConfig(), title: name })
    draftSaved.value = data.draft
    // 录制名称和用例名称是同一个字段：保存后回填，生成时用的就是它。
    config.title = name
    if (session.value) session.value = { ...session.value, draft_id: data.draft.id }
    saveDialog.value = { ...saveDialog.value, open: false }
    // 从「保存并继续」进来的：存完接着做原来的事（停止 / 去生成）。
    finishDraftWaiter(true)
    draftSkipped = ''
    ElMessage.success(`已存档「${name}」· ${data.draft.step_count} 步 · 在「记录 → 录制记录」里查看`)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    savingDraft.value = false
  }
}

// 停止是一次不可逆的收尾：面板会关、录制浏览器会关。先问一句，免得手滑点掉
// 一个正在录的会话。文案按当前形态区分——嵌入模式那个浏览器就是操作界面，不能关。
function stopConfirmText() {
  const total = steps.value.length
  const kept = total ? `已录制的 ${total} 个步骤会保留。` : ''
  // 面板关掉时动作编辑草稿也一起没了；确认框里要说清，别让人以为还能回来接着改。
  const draft = actionEdit.open ? '动作编辑里未保存的改动会一起丢弃。' : ''
  if (panelMode.value) {
    return {
      title: '停止录制并关闭面板',
      message: `${kept}${draft}停止后面板窗口与录制浏览器一并关闭，回到 AutoCase 主窗口即可继续生成任务书。`,
      confirm: '停止并关闭'
    }
  }
  if (embedMode.value) {
    return {
      title: '停止录制',
      message: `${kept}浏览器保持打开，可以继续拾取元素或验证断言。`,
      confirm: '停止录制'
    }
  }
  return {
    title: '停止录制',
    message: `${kept}停止后录制浏览器与录制面板会关闭，本页可以继续生成任务书。`,
    confirm: '停止录制'
  }
}

async function stopRecording() {
  if (stopping.value || stopDialog.visible) return
  // 停止是不可逆的收尾：先确认存档，别让人点完才发现步骤只在内存里。
  if (!(await ensureDraftSaved())) return
  // 回放中还开着浏览器，直接停录制会和回放抢同一个页面（后端那条 stop 也会先收掉回放，
  // 这里先发一次让 UI 立刻有反应，不用等确认弹窗走完）。
  if (replayRunning.value) stopReplay()
  const ask = stopConfirmText()
  stopDialog.title = ask.title
  stopDialog.message = ask.message
  stopDialog.confirm = ask.confirm
  stopDialog.planNext = false
  stopDialog.closing = false
  stopDialog.timedOut = false
  stopDialog.visible = true
}

// 面板里的「去生成任务书」：任务书正文要铺开读，面板这扇窄窗口放不下，所以这里
// 先按停止的方式把录制收掉（面板与录制浏览器一起关），人回到 AutoCase 主配置页
// 再点「生成任务书」。多一次点击，换来的是不会在关窗时把正在跑的规划一起打断。
async function goGenerateInConfig() {
  if (stopping.value || stopDialog.visible) return
  // 这一步会先停掉录制再关面板：同样先确认存档。
  if (!(await ensureDraftSaved())) return
  const total = steps.value.length
  const kept = total ? `已录制的 ${total} 个步骤会保留。` : ''
  const draft = actionEdit.open ? '动作编辑里未保存的改动会一起丢弃。' : ''
  stopDialog.title = '去配置页生成任务书'
  stopDialog.message = `${kept}${draft}这里会先停止录制并关闭面板与录制浏览器，回到 AutoCase 主窗口点「生成任务书」继续。`
  stopDialog.confirm = '停止并关闭'
  stopDialog.planNext = true
  stopDialog.closing = false
  stopDialog.timedOut = false
  stopDialog.visible = true
}

async function confirmStop() {
  if (stopDialog.closing) return
  stopDialog.closing = true
  stopDialog.timedOut = false
  stopping.value = true
  // 面板窗口要等收尾真正结束才由后端关掉；20 秒还没消失才提示手动关。
  clearTimeout(stopDialogTimer)
  if (panelMode.value) {
    stopDialogTimer = setTimeout(() => { stopDialog.timedOut = true }, 20000)
  }
  try {
    const { data } = await api.stopRecording()
    if (draft.value && draft.value.picking) draft.value.picking = false
    applySession(data)
    if (data.browser_open) {
      // 兜底：正常并排不会走到这里，但嵌入模式仍然需要把弹窗收掉。
      stopDialog.visible = false
      ElMessage.success(stopDialog.planNext
        ? '已停止录制 · 浏览器仍在，回到主窗口点「生成任务书」'
        : '已停止录制 · 浏览器保持打开，可继续拾取或验证断言')
      return
    }
    if (panelMode.value) {
      // 当前窗口就是面板：转圈转到后端把它关掉为止，不主动收弹窗。
      // 例外是会话早就停过（录制线程已退，stop 直接返回快照）：后端不会再关这扇窗，
      // 自己关一次，别让人对着转圈干等 20 秒。
      if (data.close_done) {
        try { window.close() } catch (e) { /* 浏览器不允许脚本关窗时留给用户手动关 */ }
      }
      return
    }
    const done = await waitRecordingClosed()
    if (done) {
      // 轮询用的是独立请求，这里要把 close_done 写回页面状态：
      // 否则弹窗收掉后，整页遮罩还会以为「正在关闭」而留下来。
      if (session.value) {
        session.value = { ...session.value, closing: true, close_done: true, browser_open: false }
      }
      stopDialog.visible = false
      ElMessage.success('已停止录制 · 录制窗口已关闭，可以继续生成')
    } else {
      stopDialog.timedOut = true
    }
  } catch (error) {
    // 面板正在被关：请求被窗口销毁打断，界面马上就没了，不当失败处理。
    if (panelMode.value && (error?.code === 'ERR_NETWORK' || error?.response?.status === 404)) return
    clearTimeout(stopDialogTimer)
    stopDialog.closing = false
    ElMessage.error(errorText(error))
  } finally {
    stopping.value = false
  }
}

// 主窗口发起的停止：轮询到后端把浏览器真的关完（close_done）再收弹窗。
async function waitRecordingClosed(timeout = 20000) {
  const started = Date.now()
  while (Date.now() - started < timeout && stopDialog.visible) {
    await new Promise(resolve => setTimeout(resolve, 300))
    try {
      const { data } = await api.getRecordingCurrent()
      if (data.close_done) return true
    } catch (error) {
      // 会话被清掉 / 面板已销毁，都说明这次录制结束得差不多了。
      if (error?.response?.status === 404) return true
    }
  }
  return false
}

async function togglePick(on, quiet = false) {
  try {
    const { data } = await api.setRecordingPick(on)
    if (session.value) session.value = { ...session.value, pick: data.pick }
    // 停止后的轮询只为接拾取结果，退出拾取就停。
    if (!on && !isRecording.value) stopPolling()
  } catch (error) {
    if (!quiet) ElMessage.error(errorText(error))
  }
}

async function togglePause() {
  if (pausing.value) return
  // 继续录制会让草稿和实时步骤打架：先把动作编辑收掉（有改动会问一句）。
  if (!paused.value && actionEdit.open && !(await requestCloseActionEditor())) return
  pausing.value = true
  try {
    const { data } = await api.setRecordingPause(!paused.value)
    if (session.value) session.value = { ...session.value, paused: data.paused }
    ElMessage.success(data.paused ? '已暂停：在浏览器里的操作不会被记录' : '已继续录制')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    pausing.value = false
  }
}

// ---- 封装 / 动作库 ----
// 多选只认连续区间：中间跳过一步再合体，展开后的顺序就不是用户看到的那个顺序了。
const selectMode = ref(false)
// 面板只有 420 宽，五个全称按钮（取消/设为后置/AI 分组/包成一段/封装为动作）
// 一定顶出去。窄屏用短名并把按钮挪到第二行，宽屏维持原样——文案被截断比按钮
// 塞进「更多」里更难发现，所以优先缩字，不藏功能。
const selectLabels = computed(() => (compactMode.value
  ? { teardown: teardown.value ? '改后置' : '后置', mark: '成段', pack: '封装' }
  : { teardown: teardown.value ? '已有后置' : '设为后置', mark: '包成一段', pack: '封装为动作' }))
const pickedNos = ref([])
const groupDialog = reactive({ visible: false, busy: false, name: '', desc: '', params: [], steps: [], noWorkspace: false, mode: 'action', intoLibrary: false, naming: false })

// AI 自动分组：选中的一段（或整条流程）交给模型切分 + 命名，出的是方案，
// 用户勾选、改名之后才落到流程里。token 用来作废「关掉弹窗后才回来的结果」。
const aiGroup = reactive({ visible: false, loading: false, busy: false, groups: [],
  total: 0, skipped: 0, error: '', token: 0 })

// ---- 分组（只折叠，不封装）----
// collapsed：哪些段现在是收起的。只在内存里，不进 localStorage——
// gid 是 g1/g2 这种按会话重排的编号，存下来会把「上一份录制里 g1 是收起的」
// 带到下一份录制上，看起来像随机展开。新会话进来默认全收（见 applySession）。
const collapsedGroups = ref(new Set())

// 段外步骤紧邻某个段时，给它一个「并入这一段」的入口。
// 为什么需要这个：拖拽只在「左右邻居同属一段」时才认归属（见 move_step_to），
// 所以段中间能拖进去，段首/段尾拖进去会被当成拖出；1 步的段更是没有中间可落。
// 端点这条路由按钮补：范围取「段范围 + 这一步」，名字沿用原段名，后端 mark_group 已经支持。
const groupNeighbors = computed(() => {
  const map = {}
  const list = steps.value
  for (let i = 0; i < list.length; i += 1) {
    const step = list[i]
    // 已经属于某段的、以及标签页切换（必须跟着前一步）不提供
    if (step.group || step.type === 'new_page') continue
    const found = []
    for (const j of [i - 1, i + 1]) {
      const gid = list[j] && list[j].group
      const g = gid ? groupById.value[gid] : null
      if (g && !found.some((x) => x.id === g.id)) found.push(g)
    }
    if (found.length) map[step.no] = found
  }
  return map
})

function neighborsOf(step) {
  return groupNeighbors.value[step.no] || []
}

// 并入：把「段范围」和「这一步」合成一段，名字/说明沿用原来的。
// 后端会重新分配一个 gid（不是原地改），所以并完这一段会重新展开——刚加进来的那步要看得见。
async function absorbIntoGroup(step, group) {
  if (!canEdit.value || !group) return
  const from = Math.min(group.from, step.no)
  const to = Math.max(group.to, step.no)
  const nos = []
  for (let no = from; no <= to; no += 1) nos.push(no)
  try {
    const { data } = await api.markRecordingGroup(nos, group.name, group.desc || '')
    applySession(data)
    ElMessage.success(`第 ${step.no} 步已并入「${group.name}」`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 已经挂过「+」下拉的步骤号。一次只点得开一个，没必要首屏全建。
const warmMenus = ref(new Set())

function warmStepMenu(no) {
  if (warmMenus.value.has(no)) return
  const next = new Set(warmMenus.value)
  next.add(no)
  warmMenus.value = next
}

function stepMenuReady(no) {
  return warmMenus.value.has(no)
}

// 行内「+」与工具栏「插入」共用一份菜单组件，同一时刻只开一个。
// 用了 trigger="manual"：菜单里要挂二级悬浮，不能被它自己的 click 逻辑抢走焦点，
// 所以「点空白关闭」交给下面 closeInsertMenus 统一处理。
const plusStep = ref(null)
const toolbarInsert = ref(false)

function togglePlus(no) {
  toolbarInsert.value = false
  plusStep.value = plusStep.value === no ? null : no
}

function closePlus(no) {
  if (no === undefined || plusStep.value === no) plusStep.value = null
}

function closeInsertMenus(target) {
  if (plusStep.value === null && !toolbarInsert.value) return
  const el = target instanceof Element ? target : null
  // 触发器自己的 click 负责「再点一下收起」，这里放行，否则会先关再开、永远关不掉。
  if (el && (el.closest('.step-insert-popper')
    || el.closest('.step-plus-trigger')
    || el.closest('.toolbar-insert-trigger'))) return
  plusStep.value = null
  toolbarInsert.value = false
}

const groupById = computed(() => {
  const map = {}
  for (const g of (session.value?.groups || [])) map[g.id] = g
  return map
})

// 段头挂在「这一段的第一步」前面：后端保证同 id 的步骤连续，所以只需要认起点。
const groupStartNos = computed(() => {
  const set = new Set()
  for (const g of (session.value?.groups || [])) set.add(g.from)
  return set
})

function isGroupStart(step) {
  return !!(step.group && groupStartNos.value.has(step.no))
}

function groupOf(step) {
  return step.group ? groupById.value[step.group] || null : null
}

function isGroupCollapsed(step) {
  return !!(step.group && collapsedGroups.value.has(step.group))
}

function toggleGroup(gid) {
  const next = new Set(collapsedGroups.value)
  if (next.has(gid)) next.delete(gid)
  else next.add(gid)
  collapsedGroups.value = next
}

// AI 分完自动折起来：用户点这一下的目的就是「让列表短」，再展开等于白分。
function collapseAllGroups(list) {
  const next = new Set(collapsedGroups.value)
  for (const g of (list || [])) next.add(g.id)
  collapsedGroups.value = next
}

async function renameGroup(group) {
  if (!canEdit.value) return
  let value = ''
  try {
    const result = await ElMessageBox.prompt('这一段在脚本里会写成这个名字', '重命名分组', {
      inputValue: group.name,
      inputValidator: (text) => (!!(text || '').trim() || '名字不能为空'),
      confirmButtonText: '保存',
      cancelButtonText: '取消'
    })
    value = (result.value || '').trim()
  } catch {
    return
  }
  if (!value || value === group.name) return
  try {
    const { data } = await api.renameRecordingGroup(group.id, { name: value })
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function dissolveGroup(group) {
  if (!canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `拆开「${group.name}」只是去掉这个框，${group.count} 步都留在原位。继续？`,
      '拆开分组', { type: 'warning', confirmButtonText: '拆开' })
  } catch {
    return
  }
  try {
    const { data } = await api.clearRecordingGroup(group.id)
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 手动成组：选几步包成一段。名字要现问——段名会写进脚本当函数名，不能让它是
// 「未命名分组」，否则生成出来的关键字互相撞名。
async function markGroupFromPicked() {
  const nos = pickedSorted.value
  if (!nos.length) return
  if (!pickContiguous.value) {
    ElMessage.warning('只能把连续的一整段包成一个分组')
    return
  }
  let name = ''
  try {
    const result = await ElMessageBox.prompt(`把第 ${nos[0]}~${nos[nos.length - 1]} 步包成一段`, '新建分组', {
      inputPlaceholder: '如：登录网管',
      inputValidator: (text) => (!!(text || '').trim() || '给这一段起个名字'),
      confirmButtonText: '创建',
      cancelButtonText: '取消'
    })
    name = (result.value || '').trim()
  } catch {
    return
  }
  if (!name) return
  try {
    const { data } = await api.markRecordingGroup(nos, name)
    applySession(data)
    selectMode.value = false
    pickedNos.value = []
    ElMessage.success(`已把 ${nos.length} 步包成「${name}」`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

const aiGroupPickedCount = computed(() => aiGroup.groups.filter((g) => g.on).length)
const aiGroupNamesOk = computed(() => aiGroup.groups.every((g) => !g.on || (g.name || '').trim()))
// 重名不是错，但生成出来会是两个同名函数，得让人一眼看见。
const aiGroupDupNames = computed(() => {
  const count = new Map()
  for (const g of aiGroup.groups) {
    const name = (g.name || '').trim()
    if (name) count.set(name, (count.get(name) || 0) + 1)
  }
  return new Set([...count].filter(([, n]) => n > 1).map(([name]) => name))
})

async function startAiGroup() {
  if (actionEditBlocked()) return
  // 选了就只处理那一段（必须连续）；没选就是整条流程。
  const picked = selectMode.value && pickedNos.value.length ? pickedSorted.value : null
  if (picked && !pickContiguous.value) {
    ElMessage.warning('选中的步骤中间断开了，AI 分组只处理连续的一段')
    return
  }
  const scope = picked
    ? picked.map((no) => steps.value.find((s) => s.no === no)).filter(Boolean)
    : steps.value
  if (scope.length < 2) {
    ElMessage.warning('至少要两步才能分组')
    return
  }
  // 已经分过组的步骤不动：只把未分组的步骤交给 AI。
  const todo = scope.filter((s) => !s.group)
  if (todo.length < 2) {
    ElMessage.warning(todo.length === 0
      ? '选中的步骤都已经分过组了，AI 只会处理未分组的步骤'
      : '未分组的步骤不足两步，AI 分组至少需要连续 2 步')
    return
  }
  const token = ++aiGroup.token
  aiGroup.visible = true
  aiGroup.loading = true
  aiGroup.busy = false
  aiGroup.groups = []
  aiGroup.error = ''
  aiGroup.total = todo.length
  aiGroup.skipped = scope.length - todo.length
  try {
    const { data } = await api.planRecordingGroups(picked)
    if (token !== aiGroup.token) return
    aiGroup.groups = (data.groups || []).map((g) => ({ ...g, on: true }))
    if (typeof data.steps === 'number') aiGroup.total = data.steps
    if (typeof data.skipped === 'number') aiGroup.skipped = data.skipped
  } catch (error) {
    if (token !== aiGroup.token) return
    aiGroup.error = errorText(error) || 'AI 分组失败了'
  } finally {
    if (token === aiGroup.token) aiGroup.loading = false
  }
}

async function applyAiGroup() {
  const groups = aiGroup.groups
    .filter((g) => g.on)
    .map((g) => ({ from: g.from, to: g.to, name: (g.name || '').trim(), desc: g.desc }))
  if (!groups.length) return
  aiGroup.busy = true
  try {
    const { data } = await api.applyRecordingGroups(groups)
    applySession(data)
    collapseAllGroups((data.groups || []).filter(
      (g) => groups.some((x) => x.from === g.from && x.to === g.to)))
    aiGroup.visible = false
    selectMode.value = false
    pickedNos.value = []
    ElMessage.success(`已按 AI 的划分折成 ${groups.length} 段`)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    aiGroup.busy = false
  }
}

function onAiGroupClosed() {
  // 关掉弹窗就把还在路上的结果作废，免得它回来之后把弹窗又填满。
  aiGroup.token += 1
  aiGroup.groups = []
  aiGroup.loading = false
  aiGroup.skipped = 0
  aiGroup.error = ''
}
const argsDialog = reactive({ visible: false, busy: false, kind: 'call', no: 0, name: '', rows: [] })
const actionLib = reactive({ open: false })

// ---- 动作展开编辑 ----
// 展开后看到的是动作定义的「草稿」：拖进/拖出/删除都只改这份草稿，点保存才提交。
// 取消、收起、以及继续录制都直接丢草稿，流程本身没动过。
const actionEdit = reactive({
  open: false,
  busy: false,
  saving: false,
  dirty: false,
  callNo: 0,
  actionId: '',
  name: '',
  calls: 0,
  items: [],   // 动作子步骤：{sid, src:'action'|'flow', no, step, paramKeys}
  flow: [],    // 流程草稿：{sid, kind:'step'|'out', no, srcNo, step, paramKeys}
  dropped: []  // 从流程拖进动作后又删掉的流程步骤号（整步删除）
})
const actionListEl = ref(null)
let actionSortable = null
let draftOutSeq = 0
// 主列表的 Sortable 在编辑态要带上跨列表 group；记住上次的模式，换模式时重建。
let sortableDraft = false

// 录制中也能展开/编辑动作，不再要求先暂停。
// 保留的三条拦截都是在拦「真的会改错」的情况，不是拦「现在在录」：
// 1) 就地续录锚点：新步骤会插到列表中间，编号一漂移，草稿里的步骤号就指到别的步；
// 2) 回放进行中：页面在动、步骤在自增，拖拽落点不可信；
// 3) 多选态 / 正在生成 / 正在保存：各自有互斥的界面状态。
// 至于「编辑期间新录到的步骤」——它们只会追加在末尾（锚点那条已经挡掉了），
// 保存时由 saveActionEdit 补进流程，不会丢。
const actionEditBlockReason = computed(() => {
  if (actionEdit.saving) return ''
  if (replayRunning.value) return '回放进行中，先停下回放再编辑动作'
  if (isRecording.value && insertAfterNo.value !== null) {
    return '正在「从某一步之后继续录制」，先在列表里点「回到末尾」再编辑动作'
  }
  return ''
})
const canEditAction = computed(() =>
  !selectMode.value && !generating.value && !actionEdit.saving && !actionEditBlockReason.value
)
// 编辑态下列表按草稿渲染；未编辑时还是原来的 steps，模板里的逻辑不用分叉。
const shownFlowSteps = computed(() => (actionEdit.open
  ? actionEdit.flow.map((entry) => entry.step)
  : steps.value))
// 表单卡片贴在哪个步骤下面：编辑贴这一步，插入贴锚点那一步。
// 目标不在当前列表里（动作编辑的子列表、被折叠的步骤）就退回末尾——
// 落点找不到时卡片会直接从界面上消失，那比位置不准更糟。
const draftSlotNo = computed(() => {
  const current = draft.value
  if (!current) return 0
  const no = current.editNo || current.afterNo
  if (!no) return 0
  return shownFlowSteps.value.some((step) => step.no === no) ? no : 0
})
// 标签页切换和它的前一步是绑定的：整对不能单独拖动、删除。
const tiedFlowNos = computed(() => {
  const set = new Set()
  if (!actionEdit.open) return set
  const list = actionEdit.flow
  for (let i = 0; i < list.length; i += 1) {
    if (list[i].step.type === 'new_page') {
      set.add(list[i].step.no)
      if (i > 0) set.add(list[i - 1].step.no)
    }
  }
  return set
})
const tiedActionSids = computed(() => {
  const set = new Set()
  const items = actionEdit.items
  for (let i = 0; i < items.length; i += 1) {
    if (items[i].step.type === 'new_page') {
      set.add(items[i].sid)
      if (i > 0) set.add(items[i - 1].sid)
    }
  }
  return set
})

const actions = computed(() => session.value?.actions || [])
// 后置处理：null 表示没设。它不在 steps 里，单独渲染在列表末尾。
const teardown = computed(() => session.value?.teardown || null)
const pickedSorted = computed(() => [...pickedNos.value].sort((a, b) => a - b))
const allPicked = computed(() => steps.value.length > 0
  && pickedNos.value.length === steps.value.length)

function pickAllSteps() {
  pickedNos.value = allPicked.value ? [] : steps.value.map((step) => step.no)
}

// 工具提示要跟着作用范围变：常驻之后用户分不清它到底会分哪一段。
const aiGroupScopeHint = computed(() => {
  const picked = selectMode.value && pickedNos.value.length ? pickedSorted.value.length : 0
  if (picked) return `让 AI 把选中的 ${picked} 步里未分组的步骤按业务逻辑切成几段并命名；已分组的段保持不动`
  return '让 AI 把整条流程里未分组的步骤按业务逻辑切成几段并命名；已分组的段保持不动'
})

const pickContiguous = computed(() => {
  const nos = pickedSorted.value
  return nos.length < 2 || nos[nos.length - 1] - nos[0] + 1 === nos.length
})
const canGroup = computed(() => pickedSorted.value.length >= 2 && pickContiguous.value)
// 后置可以只选一步：「退出登录」这种收尾常常就一个点击。
// 已经有后置时按钮置灰，要换就解除后重设——两段后置在生成侧没有表达方式。
const canTeardown = computed(() => pickedSorted.value.length >= 1 && pickContiguous.value && !teardown.value)
const pickHint = computed(() => {
  if (!pickedNos.value.length) return '点步骤行选中，至少两步'
  if (!pickContiguous.value) return '选中的步骤中间断开了，只能封装连续的一段'
  return '再点一次取消选中'
})
const pickHintBad = computed(() => pickedNos.value.length > 0 && !pickContiguous.value)

function toggleSelectMode() {
  if (actionEditBlocked()) return
  selectMode.value = !selectMode.value
  if (!selectMode.value) pickedNos.value = []
  // 多选态关掉拖拽，开着的话拖一下就和勾选打架。
  nextTick(initSortable)
}

function isPicked(no) {
  return pickedNos.value.includes(no)
}

function toggleStepPick(no) {
  const index = pickedNos.value.indexOf(no)
  if (index >= 0) pickedNos.value.splice(index, 1)
  else pickedNos.value.push(no)
}

function onRowClick(step) {
  if (selectMode.value) toggleStepPick(step.no)
}

// 暂停 / 继续：Ctrl+`（Backquote）。
//
// recorder.js 里那份只管被测页面——焦点落在面板或主窗口时，按键根本到不了那边
// （键盘事件只发给当前聚焦的文档），和 Esc 退出拾取是同一个道理，所以这里必须也有一条。
// 两边不会互相抵消：同一次按键只会被一个文档收到；真撞上了还有后端 250ms 去重兜住。
function onPauseHotkey(event) {
  if (!event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return
  if (event.code !== 'Backquote' && event.key !== '`') return
  if (!isRecording.value || pausing.value) return
  // 弹窗开着时不抢：封装动作、改参数时按到它，停下来反而挡路。
  if (groupDialog.visible || argsDialog.visible || emitModal.open) return
  event.preventDefault()
  togglePause()
}

function onSelectKeydown(event) {
  // 插入菜单是最上面那层浮层：Esc 先收它，别顺手把下面的封装选择也退掉。
  if (event.key === 'Escape' && (plusStep.value !== null || toolbarInsert.value)) {
    plusStep.value = null
    toolbarInsert.value = false
    return
  }
  if (event.key === 'Escape' && emitModal.open) {
    dismissEmitModal()
    return
  }
  if (event.key === 'Escape' && picking.value) {
    // 拾取是模态：先退拾取，再轮到抽屉 / 封装选择。
    // 被测页面里也有一份同样的监听（recorder.js），但那只在焦点落在浏览器窗口时生效；
    // 用户点完工具栏那颗按钮，焦点还在面板/主窗口上，所以这里必须也有一条。
    // 两边都只是把同一个后端开关关掉，不各自维护状态。
    if (groupDialog.visible || argsDialog.visible) return
    togglePick(false)
    return
  }
  if (event.key === 'Escape' && configOpen.value) {
    // 抽屉是最外那层浮层，Esc 先收它；弹窗开着时让弹窗自己处理。
    if (groupDialog.visible || argsDialog.visible) return
    configOpen.value = false
    return
  }
  if (event.key === 'Escape' && actionEdit.open) {
    // 任务书浮层在最上面，它有自己的 Esc；别把下面的动作编辑一起收了。
    if (planSheetOpen.value || groupDialog.visible || argsDialog.visible) return
    requestCloseActionEditor()
    return
  }
  if (event.key === 'Escape' && selectMode.value) {
    // 弹窗开着时先让弹窗自己收（它的 Esc 比这里更近），这里只处理列表态。
    if (groupDialog.visible || argsDialog.visible) return
    toggleSelectMode()
  }
}

// 与后端 actions.suggest_key 同一套规则：ASCII 别名直接用，中文退回 arg / arg2。
// 两边不一致的话，弹窗里显示的名字和实际写进动作定义的名字会对不上。
function asciiKey(value) {
  return String(value || '').replace(/[^A-Za-z0-9_]+/g, '_').replace(/^_+|_+$/g, '')
}

// 元素别名多半是中文（「用户名」），但快照里还有 name / placeholder，
// 往往就是代码里那个英文标识符。按「越像标识符越靠前」的顺序挑一个。
function keyHint(step) {
  const target = step.target || {}
  const snap = target.snap || {}
  for (const value of [snap.name, snap.placeholder, snap.id, target.alias]) {
    const raw = asciiKey(value)
    if (raw.length > 1) return raw
  }
  return ''
}

function suggestKey(hint, used) {
  let raw = asciiKey(hint).slice(0, 32) || 'arg'
  if (/^[0-9]/.test(raw)) raw = `arg_${raw}`
  let key = raw
  let n = 2
  while (used.has(key)) {
    const suffix = String(n)
    key = raw.slice(0, 32 - suffix.length) + suffix
    n += 1
  }
  used.add(key)
  return key
}

// 动作名默认取第一个「点击」的目标：「点登录按钮」这一段动作，人叫它「登录」。
// 没有点击就留空，让用户自己起——拿第一步的输入框别名当动作名只会误导。
function defaultActionName(picked) {
  // 老版本只取第一个点击的别名，遇到「输入 + 查询」这种就只剩「输入文本」甚至空。
  // 现在按「首步 + 末步」拼：输入终端名称 + 查询 → 输入终端名称并查询。
  const withObj = picked
    .map((step) => ({ verb: STEP_VERBS[step.type] || '', obj: stepObject(step) }))
    .filter((item) => item.obj)
  if (!withObj.length) return ''
  const head = withObj[0]
  const headText = head.verb ? head.verb + head.obj : head.obj
  if (withObj.length === 1) return headText
  const tail = withObj[withObj.length - 1]
  if (tail.obj === head.obj) return headText
  // 尾部别名本身就是动作词（查询 / 保存 / 确定…）就不再叠一个「点击」，
  // 否则会拼出「输入终端名称并点击查询」这种读起来别扭的名字。
  const tailText = (ACTION_WORDS.test(tail.obj) || tail.verb === head.verb)
    ? tail.obj
    : (tail.verb ? tail.verb + tail.obj : tail.obj)
  const name = `${headText}并${tailText}`
  return name.length > 18 ? headText : name
}

const STEP_VERBS = {
  click: '点击', fill: '输入', select: '选择', upload: '上传', download: '下载', wait: '等待',
}
// 这些别名本身就是「做什么」，拼名字时直接当动词用。
const ACTION_WORDS = /^(查询|搜索|检索|筛选|保存|提交|确定|确认|取消|关闭|新增|添加|删除|修改|编辑|导入|导出|登录|退出|返回|刷新|重置|上传|下载|执行|开始|停止|展开|收起|下一页|上一页|全选|打印|发送)$/

function stepObject(step) {
  const alias = ((step.target && step.target.alias) || '').trim()
  return alias.replace(/(按钮|按键|链接|输入框|下拉框|button|btn|link|input)$/i, '').trim()
}

function openGroupDialog(mode = 'action') {
  if (actionEditBlocked()) return
  const ready = mode === 'teardown' ? canTeardown.value : canGroup.value
  if (!ready) return
  const picked = steps.value.filter((step) => pickedSorted.value.includes(step.no))
  if (picked.some((step) => step.type === 'call')) {
    ElMessage.warning('这段里有动作调用，不能把调用再封装一次；先解封它')
    return
  }
  const used = new Set()
  const params = []
  for (const step of picked) {
    if (!['fill', 'select'].includes(step.type) || !step.value) continue
    const alias = (step.target && step.target.alias) || ''
    params.push({
      on: true,
      step: step.no,
      field: 'value',
      key: suggestKey(keyHint(step), used),
      label: alias || '输入值',
      value: step.value
    })
  }
  groupDialog.mode = mode
  groupDialog.name = defaultActionName(picked) || (mode === 'teardown' ? '收尾' : '')
  groupDialog.desc = ''
  groupDialog.params = params
  groupDialog.steps = picked.map((step) => ({ no: step.no, type: step.type }))
  groupDialog.noWorkspace = !(session.value && session.value.actions_saved)
  // 默认不入库：多数封装只是为了把这一屏步骤收起来，动作库留给「确实要复用」的。
  groupDialog.intoLibrary = false
  groupDialog.naming = false
  groupDialog.visible = true
}

// 让模型按这段步骤起名。失败就保留原来的规则名，绝不让它挡住封装。
async function suggestGroupName() {  if (groupDialog.naming || !groupDialog.steps.length) return
  groupDialog.naming = true
  try {
    const { data } = await api.suggestRecordingActionName(groupDialog.steps.map((step) => step.no))
    if (data && data.name) {
      groupDialog.name = data.name
      // 说明只在用户没自己写过的时候填，免得覆盖掉已经输入的内容。
      if (data.desc && !groupDialog.desc.trim()) groupDialog.desc = data.desc
    }
  } catch (error) {
    ElMessage.warning(errorText(error) || 'AI 起名没成功，保留原来的名字')
  } finally {
    groupDialog.naming = false
  }
}

async function submitGroup() {
  const params = groupDialog.params
    .filter((param) => param.on)
    .map((param) => ({ step: param.step, key: param.key.trim(), label: param.label, field: param.field }))
  if (params.some((param) => !param.key)) {
    ElMessage.warning('参数名不能为空')
    return
  }
  groupDialog.busy = true
  try {
    const nos = groupDialog.steps.map((step) => step.no)
    const { data } = groupDialog.mode === 'teardown'
      ? await api.setRecordingTeardown(nos, groupDialog.name.trim(), groupDialog.desc.trim(), params)
      : await api.groupRecordingAction(nos, groupDialog.name.trim(), groupDialog.desc.trim(),
        params, groupDialog.intoLibrary)
    applySession(data)
    groupDialog.visible = false
    selectMode.value = false
    pickedNos.value = []
    ElMessage.success(groupDialog.mode === 'teardown'
      ? `已设为后置处理「${groupDialog.name.trim()}」`
      : (groupDialog.intoLibrary
        ? `已封装为「${groupDialog.name.trim()}」并存入动作库`
        : `已收拢为「${groupDialog.name.trim()}」，未进动作库`))
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    groupDialog.busy = false
  }
}

// 动作被删掉（或换了一次录制、库里没有）时，调用点只有 id，名字靠 step.label 兜着。
function callAction(step) {
  return actions.value.find((action) => action.id === step.action) || null
}

function callMissing(step) {
  return !!step.action && !callAction(step)
}

// 参数按动作定义的顺序展示；定义丢了就退回调用点自己带的键。
function callArgs(step) {
  const action = callAction(step)
  const keys = action ? action.params.map((param) => param.key) : Object.keys(step.args || {})
  return keys.map((key) => ({ key, value: (step.args || {})[key] }))
}

// ---- 实参就地编辑 ----
// 调用卡上的参数以前只能点右侧那支铅笔、在弹窗里改。改一个「（空）」要开一层
// 对话框、点保存、再等列表刷新，录制的节奏就断了。现在点 chip 直接变成输入框。
const argEdit = reactive({ no: 0, key: '', value: '', committing: false })
// 用函数式 ref 存，不用 `ref="argInputRef"`：这个输入框在 v-for 里，
// 字符串 ref 会被 Vue 收集成数组，Array.prototype.focus 不存在，聚焦会直接抛错。
let argInputEl = null
function setArgInput(el) { argInputEl = el }

function isArgEditing(step, arg) {
  return argEdit.no === step.no && argEdit.key === arg.key
}

function startArgEdit(step, arg) {
  // 动作编辑展开着也允许填实参：实参是调用点自己的数据，不是动作定义的草稿，
  // 不会和「未保存」的改动打架。以前这里拦了一道，用户就只能在两个弹窗之间来回切。
  if (!canEdit.value) return
  // 已经在这一格上：再点一次就是聚焦，不要把刚敲的字清掉。
  if (isArgEditing(step, arg)) return
  argEdit.no = step.no
  argEdit.key = arg.key
  argEdit.value = arg.value == null ? '' : String(arg.value)
  nextTick(() => argInputEl?.focus())
}

function cancelArgEdit() {
  argEdit.no = 0
  argEdit.key = ''
  argEdit.value = ''
}

/**
 * 实参改了，动作编辑里那份「按旧实参填好的预览」也要跟着变。
 *
 * 展开动作内容时，子步骤的 value 是按当时的实参照抄过来的（空实参就是空串），
 * 不刷新这一份的话，用户刚填的值在展开区里仍然显示为空，看起来像没生效。
 */
function syncArgPreview(no, key, value) {
  if (!actionEdit.open || actionEdit.callNo !== no) return
  const entry = (actionEdit.flow || []).find((item) => item.no === no && item.kind === 'step')
  if (entry) entry.step = { ...entry.step, args: { ...(entry.step.args || {}), [key]: value } }
  for (const item of actionEdit.items) {
    if (!(item.paramKeys || []).includes(key)) continue
    if (item.step.value) continue // 已经有字面值的字段不是这一参数填进去的
    item.step = { ...item.step, value }
  }
}

async function commitArgEdit() {
  // blur 和 Enter 会连着来：Enter 提交后输入框已消失，第二次进来时 no 已经是 0。
  const no = argEdit.no
  const key = argEdit.key
  if (!no || !key || argEdit.committing) return
  const step = steps.value.find((item) => item.no === no)
  if (!step) return cancelArgEdit()
  const before = (step.args || {})[key]
  const next = String(argEdit.value == null ? '' : argEdit.value)
  if (next === String(before == null ? '' : before)) return cancelArgEdit()
  argEdit.committing = true
  try {
    // 后端支持只传一个键（其余保持原样），不用把整份实参回传，免得覆盖别人刚改的值。
    const { data } = await api.updateRecordingCallArgs(no, { [key]: next })
    applySession(data)
    syncArgPreview(no, key, next)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    argEdit.committing = false
    // 提交期间用户可能已经点开了另一格：只清掉自己这一格的编辑态。
    if (argEdit.no === no && argEdit.key === key) cancelArgEdit()
  }
}

async function insertAction(action) {
  if (actionEditBlocked()) return
  try {
    const { data } = await api.insertRecordingCall(action.id)
    applySession(data)
    actionLib.open = false
    ElMessage.success(`已在末尾插入「${action.name}」`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 动作名是封装时随手填的，事后发现不贴切很常见。改名字会同步所有调用卡的显示，
// 但不动子步骤——要改内容只能解封。
async function renameAction(action) {
  if (actionEditBlocked()) return
  let name
  try {
    const answer = await ElMessageBox.prompt('给这个动作起个新名字', '重命名动作', {
      inputValue: action.name,
      confirmButtonText: '保存',
      inputValidator: (value) => (String(value || '').trim() ? true : '名字不能为空')
    })
    name = String(answer.value || '').trim()
  } catch {
    return
  }
  try {
    const { data } = await api.renameRecordingAction(action.id, { name })
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function removeAction(action) {
  if (actionEditBlocked()) return
  try {
    await ElMessageBox.confirm(
      action.local
        ? `删除「${action.name}」？它没进动作库，删掉就没了（步骤可先解封）。`
        : `从动作库删除「${action.name}」？已经解封出来的步骤不受影响。`,
      '删除动作',
      { type: 'warning', confirmButtonText: '删除' }
    )
  } catch {
    return
  }
  try {
    const { data } = await api.deleteRecordingAction(action.id)
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 局部动作的后悔药：先收拢、后来发现值得复用，不用解封重来。
async function promoteAction(action) {
  if (actionEditBlocked()) return
  try {
    const { data } = await api.promoteRecordingAction(action.id)
    applySession(data)
    ElMessage.success(`「${action.name}」已存入动作库`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function ungroupStep(step) {
  if (actionEditBlocked()) return
  const action = callAction(step)
  const count = action ? action.steps : ''
  try {
    await ElMessageBox.confirm(
      `把「${step.label || '动作'}」还原成封装前的 ${count} 步？动作本身仍留在动作库里。`,
      '解封',
      { type: 'info', confirmButtonText: '解封' }
    )
  } catch {
    return
  }
  try {
    const { data } = await api.ungroupRecordingStep(step.no)
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

function openArgsDialog(step) {
  if (actionEditBlocked()) return
  const action = callAction(step)
  if (!action) return
  argsDialog.kind = 'call'
  argsDialog.no = step.no
  argsDialog.name = action.name
  argsDialog.rows = action.params.map((param) => ({
    key: param.key,
    value: (step.args || {})[param.key] ?? ''
  }))
  argsDialog.visible = true
}

// 后置处理只有一个（不像动作调用有多个调用点），所以不需要 no。
function openTeardownArgs() {
  if (!teardown.value) return
  argsDialog.kind = 'teardown'
  argsDialog.no = 0
  argsDialog.name = teardown.value.name
  argsDialog.rows = (teardown.value.params || []).map((param) => ({
    key: param.key,
    value: (teardown.value.args || {})[param.key] ?? ''
  }))
  argsDialog.visible = true
}

async function submitArgs() {
  const args = {}
  for (const row of argsDialog.rows) args[row.key] = row.value
  argsDialog.busy = true
  try {
    const { data } = argsDialog.kind === 'teardown'
      ? await api.updateRecordingTeardownArgs(args)
      : await api.updateRecordingCallArgs(argsDialog.no, args)
    applySession(data)
    argsDialog.visible = false
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    argsDialog.busy = false
  }
}

// ---- 动作内单步编辑：只改参数 ----
// 动作里的行是草稿（不是流程步骤），所以没有 PATCH /steps 那条路。这里能改的
// 只有「参数级」字段：值、超时、重试、模型。换元素要重新拾取、断言内容要重新读
// 页面，都走另一条路——在这里半改会让动作定义处在改了一半的状态。
const ACTION_POLL_FIELDS = [
  { key: 'timeout', label: '最长等待（秒，留空=框架默认）', kind: 'number', allowEmpty: true },
  { key: 'interval', label: '刷新间隔（秒）', kind: 'number', allowEmpty: true },
  { key: 'reload', label: '每次重试前刷新页面', kind: 'switch' }
]
const ACTION_STEP_FIELDS = {
  fill: [{ key: 'value', label: '输入值' }],
  select: [{ key: 'value', label: '选项值' }, { key: 'label', label: '选项文本（可选）' }],
  press: [{ key: 'value', label: '键名' }],
  dialog: [{ key: 'value', label: '处理方式', kind: 'select', options: ['accept', 'dismiss'],
    optionLabels: { accept: '确定', dismiss: '取消' } }],
  goto: [{ key: 'url', label: '地址' }],
  sleep: [{ key: 'seconds', label: '秒数', kind: 'number' }],
  click: [{ key: 'settle_timeout', label: '执行前等待（秒）', kind: 'number',
    hint: '0 = 关掉：不先等元素出现再点' }],
  assert: ACTION_POLL_FIELDS,
  wait: ACTION_POLL_FIELDS,
  slider: [
    { key: 'attempts', label: '失败重试次数', kind: 'number', min: 0, max: 5 },
    { key: 'timeout', label: '整步超时（秒）', kind: 'number', min: 5, max: 90 },
    { key: 'model', label: '识别模型', kind: 'model' }
  ],
  captcha: [
    { key: 'charset', label: '字符集', kind: 'select', options: ['digits', 'alnum', 'any'],
      optionLabels: { digits: '纯数字', alnum: '数字+字母', any: '任意字符' } },
    { key: 'length', label: '位数（0 = 不校验）', kind: 'number', min: 0, max: 12 },
    { key: 'attempts', label: '失败重试次数', kind: 'number', min: 0, max: 5 },
    { key: 'timeout', label: '整步超时（秒）', kind: 'number', min: 5, max: 90 },
    { key: 'model', label: '识别模型', kind: 'model' }
  ]
}
const actionStepEdit = reactive({
  visible: false, index: -1, fields: [], values: {}, hints: {}, title: ''
})

// 动作里的数字字段是普通输入框（没有 max）。失焦时自己夹一次并提示，
// 否则填 180 会先存进动作定义，再被后端静默改成 90——用户以为设成了 180。
function clampActionNumber(field) {
  if (field.max == null) return
  const raw = actionStepEdit.values[field.key]
  if (raw === '' || raw == null) return
  const num = Number(raw)
  if (!Number.isFinite(num)) return
  const min = field.min ?? 0
  const fixed = Math.min(Math.max(num, min), field.max)
  if (fixed === num) return
  actionStepEdit.values[field.key] = fixed
  ElMessage.info(`${field.label.replace(/（.*?）/g, '')} 的范围是 ${min}~${field.max}，已调整为 ${fixed}`)
}

function actionStepFields(step) {
  return ACTION_STEP_FIELDS[(step && step.type) || ''] || []
}

// 动作步骤的字段存得散：click 的等待在 settle、sleep 的秒数在 intent、
// 断言的两个轮询参数也在 intent、滑块验证码在自己的 cfg 里。
function actionStepValue(step, key) {
  const type = step && step.type
  if (type === 'click' && key === 'settle_timeout') {
    return step.settle && step.settle.timeout != null ? step.settle.timeout : 0
  }
  if (type === 'sleep' && key === 'seconds') {
    return step.intent && step.intent.seconds != null ? step.intent.seconds : 1
  }
  if ((type === 'assert' || type === 'wait') && key !== 'value') {
    const value = (step.intent || {})[key]
    return value == null ? '' : value
  }
  if (type === 'slider' || type === 'captcha') {
    const value = (step[type] || {})[key]
    return value == null ? '' : value
  }
  const value = step[key]
  return value == null ? '' : value
}

function openActionStepEdit(index) {
  const item = actionEdit.items[index]
  if (!item) return
  const fields = actionStepFields(item.step)
  if (!fields.length) return
  if (fields.some((field) => field.kind === 'model') && !visionModels.value.length) loadVisionModels()
  const values = {}
  const hints = {}
  // 判断「这一步是不是参数化的」只能看 item.paramKeys（后端给的参数归属表），
  // 不能看值里有没有 `{{...}}`：动作内容打开时已经按本次调用的实参填过一遍，
  // 实参为空时值就是空串，用值判断会漏掉——用户于是能改、点保存、再被后端拒，
  // 连着弹三条红 toast 却不知道错在哪。
  const paramKeys = item.paramKeys || []
  for (const field of fields) {
    const value = actionStepValue(item.step, field.key)
    values[field.key] = field.kind === 'switch' ? !!value : value
    // 参数化的值只读：`{{input_v_1}}` 被改成常量后，动作的对外参数表就和步骤对不上，
    // 其它调用点会拿到一个没人用的参数。后端也会拒，这里先拦住并说清楚该去哪改。
    if (['value', 'label'].includes(field.key) && paramKeys.length) {
      hints[field.key] = `这一步的值来自动作参数 ${paramKeys.join('、')}，不能在这里改成常量；`
        + '要改这次填什么，点上面调用卡上的参数标签；要写死常量，请先把这一步移出动作。'
    }
  }
  Object.assign(actionStepEdit, {
    visible: true, index, fields, values, hints, title: stepDescription(item.step)
  })
}

function submitActionStepEdit() {
  const item = actionEdit.items[actionStepEdit.index]
  if (!item) {
    actionStepEdit.visible = false
    return
  }
  const changes = {}
  for (const field of actionStepEdit.fields) {
    if (actionStepEdit.hints[field.key]) continue
    const now = actionStepValue(item.step, field.key)
    const next = actionStepEdit.values[field.key]
    if (field.kind === 'switch') {
      if (!!next !== !!now) changes[field.key] = !!next
      continue
    }
    if (field.kind === 'number') {
      const raw = String(next == null ? '' : next).trim()
      if (!raw) {
        // 留空有两种意思：轮询超时留空 = 用框架默认（传 null）；其它数字字段留空 = 0
        if (field.allowEmpty) {
          if (now !== '' && now != null) changes[field.key] = null
        } else if (Number(now) !== 0) {
          changes[field.key] = 0
        }
        continue
      }
      const num = Number(raw)
      if (!Number.isFinite(num)) {
        ElMessage.warning(field.label + ' 必须是数字')
        return
      }
      // 兜底：blur 没触发时（比如程序化关闭弹窗）也要夹住，别把超限值交给后端
      const low = field.min ?? 0
      const fixed = field.max == null ? num : Math.min(Math.max(num, low), field.max)
      if (fixed !== num) {
        ElMessage.info(`${field.label.replace(/（.*?）/g, '')} 的范围是 ${low}~${field.max}，已调整为 ${fixed}`)
      }
      if (fixed !== Number(now)) changes[field.key] = fixed
      continue
    }
    const text = String(next == null ? '' : next).trim()
    if (text !== String(now == null ? '' : now).trim()) changes[field.key] = text
  }
  actionStepEdit.visible = false
  if (!Object.keys(changes).length) return
  // 攒在草稿上：点「取消」就一起丢，点「保存」才写回动作定义。
  item.changes = { ...(item.changes || {}), ...changes }
  actionEdit.dirty = true
}

// ---- 动作展开编辑：草稿 / 拖拽 / 保存 ----

function actionEditBlocked() {
  if (!actionEdit.open) return false
  ElMessage.warning('先保存或取消动作编辑')
  return true
}

function nextDraftOutNo() {
  draftOutSeq += 1
  return -draftOutSeq
}

function setActionListEl(el) {
  if (!el) {
    actionListEl.value = null
    return
  }
  if (actionListEl.value === el) return
  actionListEl.value = el
  nextTick(initActionSorter)
}

// 读一次动作内容。快照里只有步数，子步骤（含定位）留在服务端；
// 这里按这次调用的实参填好再给界面，用户看到的就是「这个调用点实际会做的几步」。
async function openActionEditor(step) {
  const action = callAction(step)
  if (!action) return
  actionEdit.busy = true
  actionEdit.saving = false
  actionEdit.dirty = false
  actionEdit.open = true
  actionEdit.callNo = step.no
  actionEdit.actionId = action.id
  actionEdit.name = action.name
  actionEdit.calls = action.calls || 0
  actionEdit.items = []
  actionEdit.dropped = []
  // 流程草稿先按当前列表铺好：动作内容还在路上，列表不能先空一帧。
  actionEdit.flow = steps.value.map((s) => ({
    sid: 's' + s.no,
    kind: 'step',
    no: s.no,
    step: s
  }))
  draftOutSeq = 0
  editing.value = null
  closePeek()
  await nextTick()
  initSortable(true)
  try {
    const { data } = await api.getRecordingAction(action.id, step.no)
    // 等请求回来时用户可能已经收起/换了另一张卡。
    if (!actionEdit.open || actionEdit.callNo !== step.no) return
    actionEdit.name = data.name
    actionEdit.calls = (data.calls || []).length
    const params = data.params || []
    actionEdit.items = (data.items || []).map((sub) => ({
      sid: 'a' + sub.no,
      src: 'action',
      no: sub.no,
      step: sub,
      paramKeys: params.filter((p) => p.step === sub.no).map((p) => p.key)
    }))
    // 先落 busy：<ol> 要等 busy=false 那一帧才渲染出来，早一步 initActionSorter 只会拿到 null。
    actionEdit.busy = false
    await nextTick()
    initActionSorter()
  } catch (error) {
    ElMessage.error(errorText(error))
    closeActionEditor(true)
  } finally {
    actionEdit.busy = false
  }
}

async function toggleActionEditor(step) {
  if (actionEdit.open && actionEdit.callNo === step.no) {
    await requestCloseActionEditor()
    return
  }
  if (!canEditAction.value) {
    ElMessage.info(actionEditBlockReason.value || '当前不能编辑动作')
    return
  }
  if (actionEdit.open && !(await requestCloseActionEditor())) return
  await openActionEditor(step)
}

// 普通态点调用卡的标题也能展开/收起，不逼着用户去点那个小箭头；多选态让给勾选。
function onStepMainClick(step) {
  if (selectMode.value) return
  if (step.type === 'call' && callAction(step)) toggleActionEditor(step)
}

async function requestCloseActionEditor() {
  if (actionEdit.dirty) {
    try {
      await ElMessageBox.confirm(
        '动作编辑里还有未保存的改动，收起会丢弃这些改动。继续？',
        '放弃动作改动',
        { type: 'warning', confirmButtonText: '放弃改动', cancelButtonText: '继续编辑' }
      )
    } catch {
      return false
    }
  }
  closeActionEditor(true)
  return true
}

async function cancelActionEdit() {
  if (actionEdit.saving) return
  await requestCloseActionEditor()
}

function closeActionEditor(force = false) {
  if (!actionEdit.open) return
  if (!force && actionEdit.dirty) return
  actionEdit.open = false
  actionEdit.busy = false
  actionEdit.saving = false
  actionEdit.dirty = false
  actionEdit.callNo = 0
  actionEdit.actionId = ''
  actionEdit.name = ''
  actionEdit.calls = 0
  actionEdit.items = []
  actionEdit.flow = []
  actionEdit.dropped = []
  actionListEl.value = null
  nextTick(() => {
    destroyActionSorter()
    initSortable(true)
  })
}

async function saveActionEdit() {
  if (!actionEdit.open || actionEdit.saving) return
  if (!actionEdit.items.length) {
    ElMessage.warning('动作至少要保留一步')
    return
  }
  if (!actionEdit.dirty) return
  if (actionEdit.calls > 1) {
    try {
      await ElMessageBox.confirm(
        `这个动作在流程里被调用了 ${actionEdit.calls} 次，保存后所有调用点一起变。继续？`,
        '更新动作',
        { type: 'warning', confirmButtonText: '保存' }
      )
    } catch {
      return
    }
  }
  actionEdit.saving = true
  try {
    // changes：这一步在弹窗里改过的参数。不带上的话后端只看到顺序，改动就默默丢了。
    const items = actionEdit.items.map((it) => ({
      src: it.src,
      no: it.no,
      ...(it.changes && Object.keys(it.changes).length ? { changes: it.changes } : {})
    }))
    // 录制中编辑：编辑器打开期间新录到的步骤不在草稿里（列表按草稿渲染，看不见）。
    // 直接提交会被后端判成「流程步骤对不上（第 N 步既没保留也没移进动作）」。
    // 它们只可能追加在末尾——锚点场景在 canEditAction 里已经挡掉了——所以按录制
    // 顺序接到草稿末尾，顺序和真录的一致；拖进动作的那几步不算，它们本来就要离开流程。
    const inFlow = new Set(actionEdit.flow.filter((entry) => entry.kind === 'step').map((entry) => entry.no))
    const inItems = new Set(actionEdit.items.filter((it) => it.src === 'flow').map((it) => it.no))
    const late = steps.value.filter((item) => !inFlow.has(item.no) && !inItems.has(item.no))
    const flow = actionEdit.flow.map((entry) => {
      const row = entry.kind === 'out'
        ? { kind: 'out', no: entry.srcNo }
        : { kind: 'step', no: entry.no }
      if (entry.changes && Object.keys(entry.changes).length) row.changes = entry.changes
      return row
    }).concat(late.map((item) => ({ kind: 'step', no: item.no })))
    const { data } = await api.editRecordingAction(actionEdit.actionId, {
      call_no: actionEdit.callNo,
      items,
      flow,
      // 拖进动作又删掉的流程步骤：动作里没有、流程里也没有，后端据此整步删除。
      dropped: [...actionEdit.dropped]
    })
    const name = actionEdit.name
    applySession(data)
    // 动作定义变了，之前那份任务书里的「复用/参数」描述可能已经不对；保留正文但标过期，
    // 让人重新规划后再执行。流动步骤变没变都这么做，宁可多一次规划。
    if (planState.value) planState.value = { ...planState.value, stale: true }
    closeActionEditor(true)
    ElMessage.success(`动作「${name}」已更新`)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    actionEdit.saving = false
  }
}

async function removeActionItem(index) {
  const item = actionEdit.items[index]
  if (!item) return
  if (tiedActionSids.value.has(item.sid)) {
    ElMessage.warning('标签页切换和它的前一步绑定，不能单独删除')
    return
  }
  if (item.src === 'flow' || item.paramKeys.length) {
    const why = item.src === 'flow'
      ? '这一步是从流程拖进来的，删除后流程里也会没有它。'
      : `这一步带着参数 ${item.paramKeys.join('、')}，删除后参数也一起删。`
    try {
      await ElMessageBox.confirm(`${why}保存后生效。继续？`, '删除动作步骤',
        { type: 'warning', confirmButtonText: '删除' })
    } catch {
      return
    }
  }
  actionEdit.items.splice(index, 1)
  if (item.src === 'flow') actionEdit.dropped.push(item.no)
  actionEdit.dirty = true
  await nextTick()
  initActionSorter()
}

function initActionSorter() {
  destroyActionSorter()
  if (!actionListEl.value) return
  actionSortable = Sortable.create(actionListEl.value, {
    animation: 150,
    handle: '.action-step-no',
    // 和主列表共用一个 group：流程步骤能拖进来，动作步骤能拖出去。
    group: { name: 'rec-steps', pull: true, put: true },
    draggable: '.action-step',
    filter: '.is-tied',
    ghostClass: 'action-step-ghost',
    chosenClass: 'action-step-chosen',
    ...dragFallbackOptions,
    fallbackClass: 'action-step-fallback',
    onStart: () => startDragScroll(actionListEl.value),
    onEnd: (evt) => {
      stopDragScroll()
      onDraftActionEnd(evt)
    }
  })
}

function destroyActionSorter() {
  if (actionSortable) {
    actionSortable.destroy()
    actionSortable = null
  }
}

// Sortable 已经把 DOM 挪过去了；顺序以草稿数组为准，先把它放回原位再改数据，
// 否则 Vue 的 keyed diff 会和它打架。
// 列表里的「表单落点」（.draft-slot）不是步骤：拖拽还原时按 children 取位置，
// 有它在就会整体错一位。所有「按 DOM 下标还原」的地方都得把它剔掉。
function stepSiblings(root, except) {
  return Array.from(root.children)
    .filter((el) => el !== except
      && (el.classList.contains('step') || el.classList.contains('action-step')))
}

function restoreSortableDom(evt) {
  const { from, to, item, oldDraggableIndex } = evt
  if (!from || !item) return
  const siblings = stepSiblings(from, item)
  from.insertBefore(item, siblings[oldDraggableIndex] || null)
  for (const root of [from, to]) {
    if (!root || !root.querySelectorAll) continue
    root.querySelectorAll('.step-chosen, .step-ghost, .step-drag, .action-step-chosen, .action-step-ghost')
      .forEach((el) => el.classList.remove('step-chosen', 'step-ghost', 'step-drag',
        'action-step-chosen', 'action-step-ghost'))
  }
}

function onDraftActionEnd(evt) {
  const { from, to, oldDraggableIndex: oldIndex, newDraggableIndex: newIndex } = evt
  restoreSortableDom(evt)
  if (oldIndex == null || newIndex == null) return
  if (from === to) {
    if (oldIndex === newIndex) return
    const [moved] = actionEdit.items.splice(oldIndex, 1)
    actionEdit.items.splice(newIndex, 0, moved)
    actionEdit.dirty = true
    return
  }
  if (to !== timelineEl.value) return
  const moved = actionEdit.items[oldIndex]
  if (!moved) return
  if (tiedActionSids.value.has(moved.sid)) {
    ElMessage.warning('标签页切换和它的前一步绑定，不能单独移出')
    return
  }
  actionEdit.items.splice(oldIndex, 1)
  if (moved.src === 'flow') {
    actionEdit.dropped = actionEdit.dropped.filter((no) => no !== moved.no)
  }
  const outNo = nextDraftOutNo()
  // 弹窗里改过的参数要跟着这一步走：不管它是拖出动作（out）还是拖回流程（flow 来的），
  // 不带上的话「改了再挪位置」会静默丢掉改动。
  const carried = moved.changes && Object.keys(moved.changes).length ? { changes: moved.changes } : {}
  const entry = moved.src === 'flow'
    ? { sid: 's' + moved.no, kind: 'step', no: moved.no, step: moved.step, ...carried }
    : {
        sid: 'o' + (-outNo),
        kind: 'out',
        no: outNo,
        srcNo: moved.no,
        step: { ...moved.step, no: outNo },
        paramKeys: moved.paramKeys,
        ...carried
      }
  actionEdit.flow.splice(newIndex, 0, entry)
  actionEdit.dirty = true
}

function onDraftFlowEnd(evt) {
  const { from, to, oldDraggableIndex: oldIndex, newDraggableIndex: newIndex } = evt
  restoreSortableDom(evt)
  if (oldIndex == null || newIndex == null) return
  if (to === from) {
    // 编辑动作时也能调主流程顺序：主列表这时渲染的是草稿（actionEdit.flow），
    // 换位只动这份草稿，保存时跟着 items 一起提交。
    // 以前这里是直接 return + 提示「流程顺序保存后再调」，用户想把手边这一步挪到
    // 动作前/后就卡死——而「展开看看动作里有什么」和「要改流程顺序」根本是两件事。
    if (oldIndex === newIndex) return
    const [moved] = actionEdit.flow.splice(oldIndex, 1)
    if (!moved) return
    actionEdit.flow.splice(newIndex, 0, moved)
    actionEdit.dirty = true
    return
  }
  if (to !== actionListEl.value) return
  const entry = actionEdit.flow[oldIndex]
  if (!entry) return
  if (tiedFlowNos.value.has(entry.step.no)) {
    ElMessage.warning('标签页切换和它的前一步绑定，不能单独拖进动作')
    return
  }
  if (entry.step.type === 'call') {
    ElMessage.warning('动作调用不能拖进动作里（暂不支持嵌套）')
    return
  }
  actionEdit.flow.splice(oldIndex, 1)
  actionEdit.dropped = actionEdit.dropped.filter((no) => no !== entry.no)
  const item = entry.kind === 'step'
    ? { sid: 'f' + entry.no, src: 'flow', no: entry.no, step: entry.step, paramKeys: [] }
    : {
        sid: 'a' + entry.srcNo,
        src: 'action',
        no: entry.srcNo,
        step: { ...entry.step, no: entry.srcNo },
        paramKeys: entry.paramKeys || []
      }
  actionEdit.items.splice(newIndex, 0, item)
  actionEdit.dirty = true
}


async function clearTeardown() {
  if (!teardown.value) return
  try {
    const { data } = await api.clearRecordingTeardown()
    applySession(data)
    // 子步骤被还原到列表末尾，滚过去让用户看到它去哪了。
    const last = steps.value.length ? steps.value[steps.value.length - 1].no : null
    if (last) revealStep(last)
    ElMessage.success('已解除后置处理，步骤已还原到流程末尾')
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function removeStep(no) {
  if (actionEditBlocked()) return
  const step = steps.value.find((item) => item.no === no)
  // 「切换到新标签页」本来要求跟打开它的那一步一起删。前一步是动作调用时没法成对删
  // （删了整套登录就没了），只能这里给一次明确警告，让用户自己决定——
  // 一律拒绝的结果是这条永远删不掉，用户被卡在原地。
  let force = false
  if (step && step.type === 'new_page' && bindsPrevStep(no)) {
    try {
      await ElMessageBox.confirm(
        '删掉这条切换后，后面的步骤仍按原来的标签页生成，回放很可能从这里开始失败。仍然删除？',
        '这一步和上一步是绑定的',
        { type: 'warning', confirmButtonText: '仍然删除', cancelButtonText: '保留' }
      )
    } catch {
      return
    }
    force = true
  }
  try {
    const { data } = await api.deleteRecordingStep(no, force)
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 这条 new_page 是否绑在「上一步打开了它」上。后端按同一套规则判断，
// 前端提前问一句，用户就不用先点一次、再被拒一次。
const OPENS_PAGE_TYPES = ['click', 'press', 'call']
function bindsPrevStep(no) {
  const idx = steps.value.findIndex((item) => item.no === no)
  if (idx <= 0) return false
  return OPENS_PAGE_TYPES.includes(steps.value[idx - 1].type)
}

// 点击的「执行前等待」：空值表示关掉，数字表示先等这么多秒再点。
// 存进 IR 的 settle 字段，生成脚本时翻译成 Wait Until Element Is Visible（等这一步自己的元素）。
// 时钟：没有等待时先开启（默认 5 秒）并展开输入；已有等待时只展开 / 收回，不改数值。
// 收回后再点一次时钟就能改；要取消等待，展开后点旁边的 ×。
async function toggleSettle(step) {
  if (!step.settle) {
    await setStepSettle(step, 5)
    settleEditNo.value = step.no
    return
  }
  settleEditNo.value = settleEditNo.value === step.no ? null : step.no
}

async function clearSettle(step) {
  await setStepSettle(step, null)
  settleEditNo.value = null
}

async function setStepSettle(step, timeout) {
  const settle = timeout ? { timeout: Number(timeout) } : null
  try {
    const { data } = await api.updateRecordingStep(step.no, { settle })
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 点击的「允许重试」：勾上是「最多 2 次、间隔 500ms」，可以就地改。
// 生成脚本时翻成 Wait Until Keyword Succeeds 2x 500ms Click Element ${...}——
// 次数是**总尝试次数**（2 = 首点 1 次 + 重试 1 次），和关键字参数是一套语义。
const retryEditNo = ref(null)

async function toggleRetry(step) {
  if (!step.retry) {
    await setStepRetry(step, { times: 2, gap_ms: 500 })
    retryEditNo.value = step.no
    return
  }
  retryEditNo.value = retryEditNo.value === step.no ? null : step.no
}

async function clearRetry(step) {
  await setStepRetry(step, null)
  retryEditNo.value = null
}

async function setStepRetry(step, patch) {
  const base = step.retry || { times: 2, gap_ms: 500 }
  const retry = patch === null ? null : { ...base, ...patch }
  try {
    const { data } = await api.updateRecordingStep(step.no, { retry })
    applySession(data)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// ---- 就地编辑（只改值，不动定位）----
const editing = ref(null)
const EDITABLE = {
  fill: ['value'], select: ['value', 'label'], goto: ['url'], sleep: ['seconds'],
  press: ['value'], dialog: ['value'],
  // 点击没有「值」可改，能改的是「点哪个元素」「点之前等多久」「点失败要不要重试」。
  click: ['settle', 'retry', 'target_alias']
}
// 复杂配置走「步骤表单」：字段多、要拾取、要选文件或读表，行内一行放不下。
// 简单值（秒数 / 地址 / 键名）仍然就地改，不逼用户开表单。
// 断言也算复杂：它要改的是「期望什么」，不是一行值能表达的。
// 提取变量同样走表单：改名和重新拾取都得在完整表单里做，行内没有这两样。
// 输入也走表单：它和「插入 → 输入」共用一套字段（目标 + 拾取 + 输入内容）。
// 行内只给一个值输入框的话，输入框拾错了、定位失效了，就没地方改——只能重录。
const FORM_EDIT_TYPES = new Set(['assert', 'wait', 'slider', 'captcha', 'upload', 'download',
                                 'capture', 'fill'])

// 不能复制的步骤：收尾唯一（复制出两条后面的步骤永远跑不到），
// new_page 是「点击打开了新标签页」的内部记录，多一条会把后续步骤绑到错的页上。
// 与后端 session.COPY_BLOCKED 保持一致——这里只负责把菜单项变灰并说明原因。
const COPY_BLOCKED = new Set(['close', 'new_page'])

function canDuplicate(step) {
  return !!step && !COPY_BLOCKED.has(step.type)
}

function editableFields(step) {
  if (!canEdit.value) return []
  // 接口步骤的三个字段都能改，但入口是弹窗（见 startEdit），不是就地编辑。
  if (step.type === 'request') return ['request', 'checks', 'captures']
  if (FORM_EDIT_TYPES.has(step.type)) return ['config']
  return EDITABLE[step.type] || []
}

function startEdit(step) {
  if (actionEditBlocked()) return
  // 接口步骤的字段是嵌套的（请求 / 校验 / 取值三块），就地编辑塞不下，交给弹窗。
  if (step.type === 'request') {
    openApiStep(step)
    return
  }
  if (FORM_EDIT_TYPES.has(step.type)) {
    openDraftForStep(step)
    return
  }
  const intent = step.intent || {}
  editing.value = {
    no: step.no,
    type: step.type,
    saving: false,
    value: step.value ?? '',
    label: step.label ?? '',
    url: step.url ?? '',
    seconds: intent.seconds != null ? Number(intent.seconds) : 1,
    // 点击：执行前等待（0 = 不等待），以及「重新拾取定位」的进行态。
    settle: step.settle && step.settle.timeout != null ? Number(step.settle.timeout) : 0,
    targetLabel: stepTargetLabel(step),
    picking: false,
    pickBaseline: 0,
    repickBusy: false
  }
}

// 目标元素在界面上叫什么：别名优先（「全部#2」），没有就退回元素文本。
function stepTargetLabel(step) {
  const target = (step && step.target) || {}
  return target.alias || target.text || '元素'
}

function cancelEdit() {
  // 取消编辑时如果正等着拾取，必须把浏览器里的拾取模式一起关掉：
  // 留着的话用户之后每点一下页面都会冒出一个拾取结果。
  if (editing.value && editing.value.picking) togglePick(false, true)
  editing.value = null
}

async function startRepick() {
  const current = editing.value
  if (!current || current.picking || current.repickBusy) return
  if (!canInspect.value) {
    ElMessage.warning('浏览器已关闭，无法拾取')
    return
  }
  // 记下拾取前的条数：轮询只看「有没有新增」，避免把上一轮留下的拾取当成这次的结果。
  current.pickBaseline = (session.value?.picks || []).length
  current.picking = true
  // 停止录制后浏览器还开着时，拾取结果只能靠轮询拿回来。
  startPolling()
  await togglePick(true)
  if (!session.value?.pick && editing.value === current) current.picking = false
}

function stopRepick() {
  const current = editing.value
  if (!current) return
  current.picking = false
  togglePick(false, true)
}

// 拾取到的元素直接落到这一步：换定位是「我现在就要它生效」的动作，
// 再要求点一次保存只会让人以为没成功。
async function applyRepick(alias) {
  const current = editing.value
  if (!current || !alias) return
  current.repickBusy = true
  try {
    const { data } = await api.updateRecordingStep(current.no, { target_alias: alias })
    applySession(data)
    const step = (data.steps || []).find((s) => s.no === current.no)
    if (editing.value && editing.value.no === current.no) {
      if (step) editing.value.targetLabel = stepTargetLabel(step)
      editing.value.repickBusy = false
    }
    ElMessage.success('已换成新定位')
  } catch (error) {
    current.repickBusy = false
    ElMessage.error(errorText(error))
  }
}

async function saveEdit() {
  const current = editing.value
  if (!current || current.saving) return
  const payload = {}
  if (current.type === 'fill') payload.value = current.value
  else if (current.type === 'select') {
    payload.value = current.value
    payload.label = current.label
  } else if (current.type === 'goto') payload.url = (current.url || '').trim()
  else if (current.type === 'sleep') payload.seconds = current.seconds
  else if (current.type === 'press' || current.type === 'dialog') payload.value = current.value
  else if (current.type === 'click') {
    // 0 是「关掉」而不是「等 0 秒」：后者在回放里等于没有保护，语义容易误会。
    const seconds = Number(current.settle)
    payload.settle = Number.isFinite(seconds) && seconds > 0 ? { timeout: seconds } : null
  }
  else {
    editing.value = null
    return
  }
  current.saving = true
  try {
    const { data } = await api.updateRecordingStep(current.no, payload)
    editing.value = null
    applySession(data)
  } catch (error) {
    current.saving = false
    ElMessage.error(errorText(error))
  }
}

// ---- 拖拽排序（sortablejs）：拖动步骤编号 ----
const timelineEl = ref(null)
let sortable = null

// ---- 拖拽期间的自定义边缘滚动 ----
// 不用 Sortable 内置 autoscroll 的原因（实测）：指针一离开滚动容器就彻底停滚——
// 把末尾步骤往上拖时越过卡片顶边是常态；敏感带固定 30px、速度 10px/帧，长列表太慢。
// 列表统一走 forceFallback（Sortable 自模拟拖拽，不进原生拖放会话）后，浏览器不再
// 屏蔽滚轮，滚动全部交给这里的 rAF 循环：容器内边缘 70px 渐速，越出容器仍按方向滚；
// 插入预览由 Sortable 每 50ms 的 elementFromPoint 轮询自动跟上，无需额外同步。
const dragScrollState = { raf: 0, container: null, x: -1, y: -1 }
const DRAG_SCROLL_BAND = 70

function findScrollContainer(fromEl) {
  for (let el = fromEl && fromEl.parentElement; el; el = el.parentElement) {
    const style = getComputedStyle(el)
    if ((style.overflowY === 'auto' || style.overflowY === 'scroll') &&
        el.scrollHeight > el.clientHeight + 1) return el
  }
  return null
}

// dist：指针超出敏感带内边界的距离（0~70）。起步慢一点，越贴近边缘越快。
function dragScrollSpeed(dist) {
  return Math.min(30, 6 + dist * 0.28)
}

function dragScrollTick() {
  const c = dragScrollState.container
  if (!c) {
    dragScrollState.raf = 0
    return
  }
  if (dragScrollState.x >= 0) {
    const rect = c.getBoundingClientRect()
    let delta = 0
    if (dragScrollState.y < rect.top + DRAG_SCROLL_BAND) {
      delta = -dragScrollSpeed(rect.top + DRAG_SCROLL_BAND - dragScrollState.y)
    } else if (dragScrollState.y > rect.bottom - DRAG_SCROLL_BAND) {
      delta = dragScrollSpeed(dragScrollState.y - (rect.bottom - DRAG_SCROLL_BAND))
    }
    // 指针在容器横向范围外（比如拖到了左侧配置卡上）不滚，避免误触发。
    if (dragScrollState.x < rect.left - 48 || dragScrollState.x > rect.right + 48) delta = 0
    if (delta) {
      const max = c.scrollHeight - c.clientHeight
      c.scrollTop = Math.max(0, Math.min(max, c.scrollTop + delta))
      // 列表自己滚了，落点线要跟着重算：指针可能没动，但行已经换了。
      if (dragStepNo != null && dragScrollState.y >= 0) updateDropAt(dragScrollState.y)
    }
  }
  dragScrollState.raf = requestAnimationFrame(dragScrollTick)
}

function onDragPointerMove(event) {
  dragScrollState.x = event.clientX
  dragScrollState.y = event.clientY
}

function startDragScroll(rootEl) {
  stopDragScroll()
  dragScrollState.container = findScrollContainer(rootEl)
  dragScrollState.x = dragScrollState.y = -1
  document.addEventListener('mousemove', onDragPointerMove, true)
  if (dragScrollState.container) dragScrollTick()
}

function stopDragScroll() {
  dragScrollState.container = null
  document.removeEventListener('mousemove', onDragPointerMove, true)
  if (dragScrollState.raf) {
    cancelAnimationFrame(dragScrollState.raf)
    dragScrollState.raf = 0
  }
}

// forceFallback 下两份拖拽配置是共用的：跟手克隆挂在 body 上（否则会被容器裁掉），
// 内置 autoscroll 关掉（scroll:false），滚动统一交给上面的边缘滚动器。
const dragFallbackOptions = {
  forceFallback: true,
  fallbackOnBody: true,
  scroll: false
}

// 拖动落点：所有行都不动，只有这条线在列表里移动。坐标用 offsetTop（相对 .timeline），
// 列表自己滚动时线跟着内容走，不用每帧重算。
const dropLine = ref({ show: false, top: 0, left: 0, width: 0 })
let dragStepNo = null
let dragOldIndex = -1
let dragDropPos = null
let dragCancelled = false

function stepRows() {
  if (!timelineEl.value) return []
  return Array.from(timelineEl.value.children).filter(el => el.classList.contains('step'))
}

function resetFlowDrag() {
  dropLine.value = { show: false, top: 0, left: 0, width: 0 }
  dragStepNo = null
  dragOldIndex = -1
  dragDropPos = null
}

function updateDropAt(y) {
  if (dragStepNo == null || !timelineEl.value) return
  const rows = stepRows()
  if (!rows.length) return
  const olRect = timelineEl.value.getBoundingClientRect()
  // 默认落在末尾：指针在所有可见行下方时，线画在最后一行的底边。
  let raw = steps.value.length
  let lineTop = olRect.top
  for (const el of rows) {
    const rect = el.getBoundingClientRect()
    // 折叠段里的步骤 display:none，没有高度，不参与落点。
    if (rect.height <= 0) continue
    lineTop = rect.bottom
    if (y < rect.top + rect.height / 2) {
      const idx = steps.value.findIndex(step => String(step.no) === el.dataset.stepNo)
      if (idx >= 0) raw = idx
      lineTop = rect.top
      break
    }
  }
  dragDropPos = raw > dragOldIndex ? raw - 1 : raw
  // 用视口坐标画 fixed 线：它要压在跟手克隆上面，否则克隆一挡就看不见落点了。
  const next = { show: true, top: lineTop - 2, left: olRect.left, width: olRect.width }
  const cur = dropLine.value
  // 边缘自动滚动时每帧都会调到这里：位置没变就别触发重渲染。
  if (!cur.show || cur.top !== next.top || cur.left !== next.left || cur.width !== next.width) {
    dropLine.value = next
  }
}

// 返回 false 是给 Sortable 的：别动 DOM。落点按指针越过哪一行的中线来算，
// 再换算成「移除自己之后的下标」（和后端 move_step_to 的 position 一致）。
function onFlowDragMove(evt) {
  if (dragStepNo == null) return false
  const oe = evt.originalEvent || {}
  const point = oe.touches && oe.touches[0] ? oe.touches[0] : oe
  if (point && typeof point.clientY === 'number') updateDropAt(point.clientY)
  return false
}

// Sortable 自己不处理 Esc：不补这一下，按 Esc 后线还挂着，松手时还会真的排序。
function onFlowDragKeydown(e) {
  if (e.key !== 'Escape' || dragStepNo == null) return
  e.preventDefault()
  dragCancelled = true
  resetFlowDrag()
  // 直接走 Sortable 自己的收尾：它把 mouseup 监听挂在 document 上，合成事件
  // 不一定能命中，所以这里调它内部的 _onDrop —— 只为移除 ghost / 跟手克隆。
  const evt = new MouseEvent('mouseup', { bubbles: true })
  if (sortable && typeof sortable._onDrop === 'function') sortable._onDrop(evt)
  else document.dispatchEvent(evt)
}

function initSortable(force = false) {
  if (!timelineEl.value) return
  // `.timeline` 是 v-if 渲染的，元素变化时重建实例；进/出动作编辑态也要重建，
  // 因为只有编辑态才挂跨列表 group 和草稿版的 onEnd。
  if (sortable && sortable.el === timelineEl.value && !force && sortableDraft === actionEdit.open) {
    sortable.option('disabled', !canEdit.value || selectMode.value)
    return
  }
  if (sortable) {
    sortable.destroy()
    sortable = null
  }
  sortableDraft = actionEdit.open
  sortable = Sortable.create(timelineEl.value, {
    animation: 150,
    // 整行都能按住拖：只认编号那一小圈时，从标题那一片拖完全没反应，
    // 而失败卡片会把行撑得很高，用户本能是抓标题。
    handle: '.step-no, .step-main',
    draggable: '.step',
    // 编辑动作时主列表和动作子列表共用一个 group：双向拖拽靠它。
    group: actionEdit.open ? { name: 'rec-steps', pull: true, put: true } : undefined,
    // 行内的按钮是操作，不该成为拖拽起点；preventOnFilter 让它们照常点击。
    // 注意**不能**把 .step-editor 放进来：Sortable 在 mousedown 时 preventDefault，
    // 输入框就拿不到焦点——表现是「编辑器能打开、能看见光标框，但一个字也打不进去」。
    // 编辑器不在 handle（.step-no / .step-main）范围内，本来就不可能从这里启动拖拽。
    filter: [
      actionEdit.open ? '.is-tied-step' : '',
      '.step-main button, .step-main .el-button, .step-main input, .step-main textarea',
      '.step-main a, .step-main .el-select, .step-main .el-input'
    ].filter(Boolean).join(','),
    preventOnFilter: true,
    ghostClass: 'step-ghost',
    chosenClass: 'step-chosen',
    ...dragFallbackOptions,
    fallbackClass: 'step-fallback',
    disabled: !canEdit.value || selectMode.value,
    // 正常态不让 Sortable 现场挪 DOM：一挪，被拖那一行的高度就腾出来了，下面的卡片
    // 会塌上来，长列表里根本记不住原来插到哪。落点改用一条绝对定位的线自己算，
    // 松手才调接口。编辑动作时才需要真实的跨列表移动，保留 Sortable 的原生行为。
    onMove: (evt) => (actionEdit.open ? true : onFlowDragMove(evt)),
    onStart: (evt) => {
      // 拖动期间给列表挂个标记：鼠标扫过的行不再逐个亮起来，视线只跟落点线走。
      timelineEl.value?.classList.add('is-dragging')
      if (actionEdit.open) {
        resetFlowDrag()
      } else {
        const no = evt.item && evt.item.dataset ? Number(evt.item.dataset.stepNo) : NaN
        dragStepNo = Number.isFinite(no) ? no : null
        dragOldIndex = dragStepNo == null
          ? -1
          : steps.value.findIndex(step => step.no === dragStepNo)
        dragDropPos = null
        dragCancelled = false
        dropLine.value = { show: false, top: 0, left: 0, width: 0 }
        document.addEventListener('keydown', onFlowDragKeydown, true)
      }
      startDragScroll(timelineEl.value)
    },
    onEnd: (evt) => {
      timelineEl.value?.classList.remove('is-dragging')
      // onMove 一直返回 false，Sortable 内部的 moved 永远是 false，收尾时它不会替我们
      // 摘 ghostClass——不手动清掉，被拖的那一行会一直停在 .3 透明度上。
      timelineEl.value?.querySelectorAll('.step-ghost, .step-chosen, .step-drag')
        .forEach(el => el.classList.remove('step-ghost', 'step-chosen', 'step-drag'))
      document.removeEventListener('keydown', onFlowDragKeydown, true)
      stopDragScroll()
      if (actionEdit.open) {
        resetFlowDrag()
        onDraftFlowEnd(evt)
      } else {
        onFlowSortEnd(evt)
      }
    }
  })
}

// 正常态拖拽：列表一帧都不动，只算「松手会插到第几个位置」并画一条线。
async function onFlowSortEnd(evt) {
  const cancelled = dragCancelled
    || (evt && evt.originalEvent && evt.originalEvent.type === 'keydown')
  const pos = dragDropPos
  const no = dragStepNo
  const old = dragOldIndex
  dragCancelled = false
  resetFlowDrag()
  if (cancelled || no == null || pos == null || pos === old) return
  try {
    const { data } = await api.reorderRecordingStep(no, pos)
    applySession(data)
  } catch (error) {
    ElMessage.warning(errorText(error))
  }
}

// ---- 断言 / 等待 模板 ----
// 断言与等待共用一个入口：draft.kind 只剩 assert / sleep，等待变成 assert 上的一个开关。
function draftKindTypes(kind) {
  if (kind === 'sleep') return SLEEP_TYPES
  if (kind === 'ready') return ['page_ready']
  // 滑块没有「意图类型」可选：它就是一段固定流程，只有三个参数。
  if (kind === 'slider') return ['slider']
  if (kind === 'captcha') return ['captcha']
  // 文件类同理：不是断言，只有自己的几个参数。
  if (kind === 'upload') return ['upload']
  if (kind === 'download') return ['download']
  if (kind === 'capture') return ['capture']
  // 手动补的点击 / 输入没有「断言类型」这个概念，和 capture 一样是自有形状。
  if (kind === 'click') return ['click']
  if (kind === 'fill') return ['fill']
  return ASSERT_TYPES
}

const draftTypes = computed(() => draft.value ? draftKindTypes(draft.value.kind) : [])
// 表头清单只用于展示（「10 行 · 表头：操作 / 操作对象 / …」），条件里的列是 col.header。
const tableHeaderNames = computed(() => (draft.value?.table?.headers || []).map((h) => h.name).join(' / '))
// 表里每一列都已经有条件下就没有「加一列」的余地了：再点只会插一条重复列，
// 用户还得自己改回来。按「每个表头都出现过」判断，而不是数列数——
// 同一列填两个包含条件是合法写法，那种情况下不该把按钮锁死。
const rowColumnsFull = computed(() => {
  const current = draft.value
  const headers = (current?.table?.headers || []).map((h) => h.name)
  if (!headers.length) return false
  const used = new Set((current.columns || []).map((col) => col.header))
  return headers.every((name) => used.has(name))
})
const DRAFT_TITLES = { assert: '添加断言', sleep: '固定等待', ready: '添加等待加载',
  slider: '添加滑块验证', captcha: '添加验证码识别',
  upload: '文件操作', download: '文件操作', capture: '提取变量',
  click: '插入点击', fill: '插入输入' }
// 编辑态标题只有一处，方向必须带上：清单里两种步骤都叫「文件操作」，
// 不写方向就分不出正在改的是导入还是下载。
const DRAFT_KIND_NAMES = { assert: '断言 / 等待', sleep: '固定等待', ready: '等待加载',
  slider: '滑块验证', captcha: '验证码识别',
  upload: '文件操作（导入）', download: '文件操作（校验下载）', capture: '提取变量',
  click: '点击', fill: '输入' }
const draftTitle = computed(() => {
  const current = draft.value
  if (!current) return '添加断言'
  // 编辑态标题必须带步骤号：浮层盖住半个列表，不写清楚在改哪一步等于没交代。
  if (current.editNo) return `编辑第 ${current.editNo} 步 · ${DRAFT_KIND_NAMES[current.kind] || ''}`
  return DRAFT_TITLES[current.kind] || '添加断言'
})
const insertLabel = computed(() => {
  if (draft.value?.editNo) return '保存修改'
  return ({ sleep: '插入固定等待', ready: '插入等待',
    slider: '插入滑块步骤', captcha: '插入验证码步骤',
    upload: '插入文件步骤', download: '插入文件步骤',
    capture: '插入提取步骤',
    click: '插入点击步骤', fill: '插入输入步骤' })[draft.value?.kind] || '插入断言'
})

// 三档的差别只在一句话里，选哪档要能立刻看懂在等什么。
const readyNote = computed(() => {
  const state = READY_STATES.find(item => item.value === draft.value?.state) || READY_STATES[0]
  // 已经到这个状态的文档会立刻返回（Playwright 的语义），说清楚免得以为它一定会等满。
  return state.note + '；已经加载完的页面会立刻通过'
})

// 收起时也要一眼看出这条会不会等，否则得展开才知道。
const pollSummary = computed(() => {
  const current = draft.value
  if (!current || !current.allowWait) return '立即判定'
  const tail = `最多 ${current.timeout} 秒`
  return current.reload ? `${tail} · 每 ${current.interval} 秒刷新` : tail
})

// 表单当前签名：解析结果会填进表单，之后用户改没改过，靠这个签名对比。
const formSig = computed(() => {
  const current = draft.value
  if (!current) return ''
  return [current.intentType, current.target || '', current.value || '', current.seconds ?? '',
    current.allowWait ? 1 : 0, current.timeout ?? '', current.interval ?? '', current.reload ? 1 : 0,
    // 表格条件也要进签名：改了列 / 值 / 行范围，上一次「验证当前页面」的结论就该作废。
    current.tableTarget || '', current.rowScope || '', current.rowScopeRows || '',
    // 两值比较的四样：任一侧换来源 / 换元素 / 换第几个数字，旧结论都不再成立。
    current.matchLeftMode || '', current.matchLeft || '', current.matchLeftTarget || '',
    current.matchRightMode || '', current.matchRight || '', current.matchRightConst || '',
    JSON.stringify([current.matchLeftPick, current.matchRightPick]),
    current.matchOp || '',
    JSON.stringify((current.columns || []).map((c) => [c.header, c.index, c.value, c.op || 'text', c.time || null]))].join('\u0001')
})
const formDirty = computed(() => !!draft.value?.parsed && formSig.value !== (draft.value?.parsedSig || ''))

// 轮询等待的「此刻」几乎必然不成立，用红色会给错误信号，单独一档中性色。
const verifyTone = computed(() => {
  const result = draft.value?.verify
  if (!result) return ''
  if (result.poll) return 'neutral'
  return result.ok ? 'ok' : 'bad'
})
const verifyTitle = computed(() => {
  const result = draft.value?.verify
  if (!result) return ''
  if (result.poll) {
    return result.ok ? '此刻已满足：这一步会立刻通过，不会真的等' : '此刻未满足：插入后由它自己等到满足或超时'
  }
  return `当前页面状态：${result.ok ? '成立' : '不成立'}`
})

// 结论口径由后端给：两值比较要说明「预演按提取规则重跑了一次」，和普通断言的
// 「只反映此刻」不是一回事，写死一句话在这里会误导。
const verifyNote = computed(() => {
  const result = draft.value?.verify
  if (!result) return ''
  if (result.note) return result.note
  if (result.poll) {
    return '轮询等待在插入时通常还没到那一步，现在不成立是正常的；它会在回放时按「最长等待」自己等到满足或超时。'
  }
  return '只反映点「验证」这一刻的页面，不是回放结论；断言写在操作之后时，现在不成立是正常的。'
})

// 表单一动，上一次「验证当前页面」的结论就过期了，留着会比没有更误导。
watch(formSig, () => {
  if (draft.value && draft.value.verify) draft.value.verify = null
})

// 编辑态有没有改过：只算「会影响保存结果」的字段。
// 不用深度 watch 判脏——拾取中、保存中这些瞬时状态也会触发它，
// 结果就是刚打开表单就被当成有未保存改动。
function draftSignature(d) {
  if (!d) return ''
  return JSON.stringify([
    d.kind, d.editNo, d.intentType, d.target, d.value, d.seconds, d.state, d.readyTimeout,
    d.sliderSelector, d.sliderAttempts, d.sliderTimeout, d.sliderModel,
    d.captchaSelector, d.captchaInputSelector, d.captchaCharset, d.captchaLength,
    d.captchaAttempts, d.captchaTimeout, d.captchaModel,
    d.uploadAsset && d.uploadAsset.path,
    d.downloadName, d.downloadMinKb, d.downloadParse, d.downloadRows, d.downloadTimeout,
    d.downloadRowsUseVar, d.downloadRowsVar, d.downloadHeaderRows,
    // 提取变量的三样：改名、换取值方式、换取第几个，都算「改过」。
    d.captureMode, d.captureNth, d.captureVar,
    d.actionValue,
    d.matchLeft, d.matchOp, d.matchCompare, d.matchRight, d.matchRightMode, d.matchRightConst,
    d.matchLeftMode, d.matchLeftTarget, d.matchLeftPick, d.matchRightPick,
    d.allowWait, d.timeout, d.interval, d.reload,
    d.tableTarget, d.table, d.columns, d.rowScope, d.rowScopeRows, d.text
  ])
}

// 「文件操作」是一个入口、两个方向：导入（往上传控件塞文件）和下载（等文件落地再校验）。
// 两者共用「拾取一个按钮 + 配一份文件期望」这套形状，分成两个按钮摆只是把同一件事拆开。
// 记住上次用的方向：连着加几条下载校验时，不用每次都先切一下。
let lastFileKind = 'upload'

function openFileDraft(afterNo = null) {
  openDraft(lastFileKind, afterNo)
}

// 已插入的步骤不能换方向：后端按步骤类型校验字段（upload 只收 file、download 只收 expect），
// 换方向等于换一种步骤，得删了重加。
function switchFileDraft(kind) {
  const current = draft.value
  if (!current || current.editNo || current.kind === kind) return
  current.kind = kind
  lastFileKind = kind
}

// 滑块 / 验证码共用一个草稿对象，切 tab 不需要重建表单，也不会丢掉已经拾取的位置。
function switchVerifyKind(kind) {
  const d = draft.value
  if (!d || d.kind === kind) return
  d.kind = kind
  d.intentType = draftKindTypes(kind)[0]
}

// 滑块 / 验证码表单里的模型下拉：只列能看图的模型。
// 懒加载一次就够——这列表平时不会变，每次开表单都打一遍接口没必要。
const visionModels = ref([])
let visionLoaded = false

async function loadVisionModels() {
  if (visionLoaded) return
  visionLoaded = true
  try {
    const { data } = await api.getModels()
    visionModels.value = (data.models || [])
      .filter((m) => m.vision)
      .map((m) => ({ id: m.id, label: `${m.label || m.model} · ${m.provider}` }))
  } catch (error) {
    // 拉不到就让下拉空着：不选也能插入，回放会用设置里的那个
    visionLoaded = false
    visionModels.value = []
  }
}

// 新建步骤的默认落点：工具栏那几个按钮不带锚点，但「刚失败的那一步前面」
// 和「点了从这一步继续录制」都是明确的意图，不该傻乎乎地跑到列表末尾。
// 返回 0 表示插到第 1 步之前（回放第 1 步就挂了时会用到）。
function defaultInsertAfter() {
  // 用户显式选的续录点优先：回放失败只是「跑到了哪儿」，不能盖过他刚点的位置。
  if (insertAfterNo.value) return insertAfterNo.value
  if (replayFailed.value && replayFailedNo.value) return Math.max(0, replayFailedNo.value - 1)
  return null
}

function openDraft(kind, afterNo = null, editNo = null) {
  if (actionEditBlocked()) return
  if (kind === 'slider' || kind === 'captcha') loadVisionModels()
  const first = draftKindTypes(kind)[0]
  const anchor = (afterNo === null || afterNo === undefined) && !editNo
    ? defaultInsertAfter()
    : afterNo
  draft.value = {
    kind,
    // 从某一步的「+」进来时记住锚点；工具栏那几个按钮按上面的默认落点算。
    afterNo: anchor === null || anchor === undefined ? null : anchor,
    // 非空 = 编辑已有步骤：提交走 PATCH，表单浮在右下角，标题和按钮文案都跟着变。
    editNo: editNo || null,
    // 打开那一刻的表单快照，关之前拿来比「有没有改过」。
    baseline: '',
    text: '',
    intentType: first,
    target: null,
    value: '',
    // 表格行断言：table 是探测回来的表结构（行定位 + 表头），columns 每项
    // {key, header, index, value}——key 只给 v-for 用，index 是行内列序号。
    table: null,
    tableTarget: '',
    tableLoading: false,
    tableError: '',
    columns: [],
    rowScope: 'any',
    // 「自定义」行范围：第几行 / 第几到第几行（'2' 或 '2-5'），后端会做规范化与校验。
    rowScopeRows: '',
    seconds: 1,
    // 「等待加载」：默认就是用户嘴里说的「页面加载完」（load），超时 15 秒。
    state: 'load',
    readyTimeout: READY_TIMEOUT_DEFAULT,
    // 滑块验证：留空 = 运行时按 canvas 尺寸自动识别；拾取后填的是「验证码在哪」。
    // 重试 2 次、模型超时 60 秒是实测够用的组合（模型一般 5~10 秒答完）。
    sliderSelector: '',
    sliderAttempts: 2,
    sliderTimeout: 60,
    // 空 = 跟设置里的滑块模型；非空是这一步专用的（解决「那个模型今天不响应」）
    sliderModel: '',
    sliderPicked: '',
    // 验证码：两个位置都靠拾取，输入框留空时回放会从验证码附近往上找。
    // 位数默认 0（不校验），因为字母码和算术题的位数不固定，写死会误判成识别失败。
    captchaSelector: '',
    captchaInputSelector: '',
    captchaCharset: 'digits',
    captchaLength: 0,
    captchaAttempts: 2,
    captchaTimeout: 60,
    // 空 = 跟设置里的滑块模型（验证码和滑块共用同一个视觉模型配置）
    captchaModel: '',
    captchaPicked: '',
    // 导入文件：uploadAsset 是后端存好之后返回的资产描述（相对路径 + 体积 + 哈希）。
    // 没选文件就插入会被拒绝，所以前端也先拦一道。
    uploadAsset: null,
    uploadName: '',
    uploading: false,
    // 校验下载：体积用 KB 填（字节数对人没意义），提交时再换算。
    downloadName: '',
    downloadMinKb: 1,
    downloadParse: 'none',
    downloadRows: 2,
    // 导出文件里的表头行数。页面上的「共 N 条」是数据条数，文件里还有一行表头；
    // 只在变量模式下加到校验值上（固定数字模式填的就是文件行数，不额外加）。
    downloadHeaderRows: 1,
    // 行数也可以引用一个已提取的变量：导出条数本身是页面上的数时，写死只会在数据变多时误报。
    // 只引用、不在这儿拾取——变量统一在工具栏「提取变量」里建，两种入口各建一套会变成两个来源。
    downloadRowsUseVar: false,
    downloadRowsVar: '',
    downloadTimeout: 30,
    // 提取变量：把一处文字读进变量。mode 为 number 时按出现顺序取第 nth 个数字，
    // 存的是「第几个」这条规则而不是具体的值——数据变了回放照样对。
    captureMode: 'number',
    captureNth: 1,
    captureVar: '',
    // 提取前的固定等待：页面刚刷新完，元素还在、内容却是上一轮的，读得太早会存到旧值。
    // 默认 2 秒，够大多数列表把接口回来的数据渲染出来；填 0 表示不等。
    captureWait: 2,
    // 手动补的点击 / 输入：动作类型和输入内容。target 复用上面那个字段，
    // 拾取和 capture 走同一条路，不必再开一套拾取状态。
    actionValue: '',
    // 两值比较：两侧都可以是变量或「页面元素 + 取第几个数字」。
    // 没有变量时两边都默认「页面元素」——那是刚录完、还没提取过任何值的常见状态，
    // 默认成变量会让表单一打开就是两个空下拉。
    // pick 用对象而不是两个平铺字段：mode/nth 是「这条规则」的两半，拆开容易只改一半。
    matchLeft: '',
    matchLeftMode: captureVars.value.length ? 'var' : 'element',
    matchLeftTarget: '',
    matchLeftPick: { mode: 'number', nth: 1 },
    matchOp: 'equal',
    // 比较口径。默认「自动」和以前一致；纯数字编码（0012 vs 12）必须切「按文本」，
    // 否则会被当成数字比，前导零和小数尾零都被吃掉，明明不一致却判相等。
    matchCompare: 'auto',
    matchRight: '',
    matchRightMode: captureVars.value.length > 1 ? 'var' : 'element',
    matchRightPick: { mode: 'number', nth: 1 },
    // 右值写常量时用。空串是「还没填」，不是「要和空串比」——提交时会拦住。
    matchRightConst: '',
    // 两个拾取按钮共用一个 picking 状态，用它区分这次点的是哪个。
    pickField: '',
    // 表格行断言里正在拾取的是哪一列条件（col.key）；其他拾取为 null。
    rowPickKey: null,
    // 默认勾上「等到成立」10 秒。理由：断言失败最常见的原因是页面/查询还没回来，
    // 而不是真的不成立；10 秒正好等于脚本里 SeleniumLibrary 的 timeout，不会让任何
    // 现在能过的断言变严（填 5 秒反而更严）。条件一成立就立刻通过，不会白等满。
    // 高级区仍然收起，但摘要会写「最多 10 秒」，不展开也看得见。
    allowWait: true,
    pollOpen: false,
    timeout: 10,
    interval: 5,
    reload: false,
    parsed: null,
    parsedSig: '',
    verify: null,
    verifying: false,
    parsing: false,
    inserting: false,
    picking: false,
    pickBaseline: 0
  }
  // 卡片现在贴在对应步骤下面，所以滚的是「那一步」而不是列表底部：
  // 把锚点步骤对齐到工具栏下缘，卡片紧接在它下面展开——只滚卡片的话，卡片一高
  // 就把「在改哪一步」滚出视野，用户看不到自己点的是哪一行。
  // 不能用 scrollIntoView：面板模式下工具栏是 sticky 的，它会把锚点顶到工具栏背后。
  const settleScroll = () => {
    if (!draft.value) return
    const slot = document.getElementById('draft-slot')
    const anchor = (slot && slot.previousElementSibling) || slot
    const box = document.querySelector('.steps-card .el-card__body')
    if (!anchor || !anchor.isConnected) return
    if (!box) {
      anchor.scrollIntoView({ block: 'start' })
      return
    }
    const toolbar = document.querySelector('.toolbar')
    const sticky = toolbar && getComputedStyle(toolbar).position === 'sticky'
    const offset = sticky ? toolbar.offsetHeight + 10 : 0
    const top = anchor.getBoundingClientRect().top
      - box.getBoundingClientRect().top + box.scrollTop - offset
    box.scrollTop = Math.max(0, top)
  }
  nextTick(() => {
    settleScroll()
    // 表单里的控件是渲染后才把高度撑开的，第一滚往往被 clamp 在旧的最大滚动量上，
    // 卡片底边仍会露在视口外。两帧和一次短延时各补一滚，覆盖 Element Plus 的渲染节奏。
    requestAnimationFrame(() => requestAnimationFrame(settleScroll))
    setTimeout(settleScroll, 120)
  })
}

// 编辑已有步骤：用同一张表单预填，字段和插入时一模一样——用户不用学第二套界面。
// 参数搬回表单后，保存只是把表单值写回那一步（见 buildDraftEditPayload）。
function openDraftForStep(step) {
  if (!canEdit.value) return
  // 再点一次同一行 = 收起（和动作卡展开箭头一致）
  if (draft.value && draft.value.editNo === step.no) {
    requestCloseDraft()
    return
  }
  const intent = step.intent || {}
  let kind = step.type === 'wait' ? 'assert' : step.type
  if (intent.type === 'page_ready') kind = 'ready'
  openDraft(kind, null, step.no)
  const d = draft.value
  // openDraft 可能因为「动作编辑开着」直接返回，这时手里的草稿还是旧的/null，不能往上写。
  if (!d || d.editNo !== step.no) return
  if (kind === 'slider') {
    const cfg = step.slider || {}
    d.sliderSelector = cfg.selector || ''
    d.sliderAttempts = cfg.attempts == null ? 2 : Number(cfg.attempts)
    d.sliderTimeout = cfg.timeout == null ? 60 : Number(cfg.timeout)
    d.sliderModel = cfg.model || ''
  } else if (kind === 'captcha') {
    const cfg = step.captcha || {}
    d.captchaSelector = cfg.selector || ''
    d.captchaInputSelector = cfg.input_selector || ''
    d.captchaCharset = cfg.charset || 'digits'
    d.captchaLength = cfg.length == null ? 0 : Number(cfg.length)
    d.captchaAttempts = cfg.attempts == null ? 2 : Number(cfg.attempts)
    d.captchaTimeout = cfg.timeout == null ? 60 : Number(cfg.timeout)
    d.captchaModel = cfg.model || ''
  } else if (kind === 'upload') {
    const file = step.file || {}
    d.target = (step.target && step.target.alias) || ''
    if (file.path) {
      d.uploadAsset = { path: file.path, name: file.name || '', size: file.size || 0,
        sha256: file.sha256 || '' }
      d.uploadName = `${file.name || '文件'}${file.size ? ' · ' + formatBytes(file.size) : ''}`
    }
  } else if (kind === 'download') {
    const expect = step.expect || {}
    d.target = (step.target && step.target.alias) || ''
    d.downloadName = expect.name || ''
    d.downloadMinKb = (Number(expect.min_bytes) || 0) / 1024
    d.downloadParse = expect.parse || 'none'
    d.downloadRows = expect.min_rows == null ? 2 : Number(expect.min_rows)
    d.downloadRowsVar = expect.min_rows_var || ''
    d.downloadRowsUseVar = !!d.downloadRowsVar
    // 老断言没有这个字段。变量模式下按 1 回填：打开就能看到「表头 1 行」并直接保存，
    // 不用先去猜这个 0 是什么意思。固定数字模式一律 0（填的就是文件行数）。
    d.downloadHeaderRows = expect.header_rows == null
      ? (d.downloadRowsUseVar ? 1 : 0)
      : Number(expect.header_rows)
    d.downloadTimeout = expect.timeout == null ? 30 : Number(expect.timeout)
  } else if (kind === 'capture') {
    const cfg = step.capture || {}
    d.target = (step.target && step.target.alias) || ''
    d.captureMode = cfg.mode || 'number'
    d.captureNth = Number(cfg.nth) || 1
    d.captureVar = cfg.var || ''
    d.captureWait = cfg.wait == null ? 2 : Number(cfg.wait)
  } else if (kind === 'ready') {
    d.state = intent.state || 'load'
    d.readyTimeout = intent.timeout == null ? READY_TIMEOUT_DEFAULT : Number(intent.timeout)
  } else if (kind === 'fill') {
    // 和「插入 → 输入」同一套字段：目标（可重新拾取）+ 输入内容。
    d.target = (step.target && step.target.alias) || ''
    d.actionValue = step.value == null ? '' : String(step.value)
  } else {
    // 断言 / 等待：老数据里的 wait_visible 拆成 visible + 「允许等待」，
    // 和解析结果落到表单时同一套映射（LEGACY_WAIT）。
    const legacy = LEGACY_WAIT[intent.type]
    d.intentType = legacy || intent.type || 'visible'
    d.target = intent.target || ''
    d.value = intent.value || ''
    d.allowWait = !!legacy || intent.timeout != null
    d.pollOpen = !!d.allowWait
    if (intent.timeout != null) d.timeout = Number(intent.timeout)
    if (intent.interval != null) d.interval = Number(intent.interval)
    d.reload = !!intent.reload
    if (intent.type === 'values_match') {
      // 两侧各自的来源。老数据没有 *_element，只有 right_var 或 target：
      // target 那一路读的是整段文字，标成 text，别让表单把它悄悄改成「第 1 个数字」。
      d.matchLeft = intent.left_var || ''
      d.matchLeftMode = intent.left_element ? 'element' : 'var'
      d.matchLeftTarget = (intent.left_element && intent.left_element.target) || ''
      d.matchLeftPick = pickRuleOf(intent.left_element)
      d.matchOp = intent.op || 'equal'
      d.matchCompare = intent.compare || 'auto'
      d.matchRight = intent.right_var || ''
      // 常量用 != null 判：空串是合法的常量（比「这段文字是空的」），和「没有这个字段」要分开。
      d.matchRightConst = intent.right_const != null ? String(intent.right_const) : ''
      d.matchRightMode = intent.right_var ? 'var'
        : (intent.right_const != null ? 'const' : 'element')
      d.matchRightPick = intent.right_element
        ? pickRuleOf(intent.right_element)
        : { mode: 'text', nth: 1 }
    }
    if (intent.type === 'row_match') {
      const table = intent.table || {}
      const headers = table.headers || []
      d.tableTarget = table.alias || (step.target && step.target.alias) || ''
      d.table = {
        rows_selector: table.rows_selector || '',
        header_selector: table.header_selector || '',
        // 表单里表头是 {name, index}；步骤里存的是名字数组，按顺序补回位置。
        headers: headers.map((name, i) => ({ name, index: i })),
        route: table.route || '',
        page_index: table.page_index || 0,
        row_count: null,
        has_header: headers.length > 0
      }
      d.columns = (intent.columns || []).map((col, i) => ({
        key: 'c' + i, header: col.header || '', index: Number(col.index) || 0,
        value: col.value || '',
        op: col.op === 'time' ? 'time' : 'text',
        time: normalizeTimeRule(col.time)
      }))
      d.rowScope = intent.scope || 'any'
      d.rowScopeRows = intent.scope_rows || ''
    }
  }
  // 预填完再记快照：这条之后的所有改动才算「用户改过」。
  d.baseline = draftSignature(d)
  // 认人用：删一步、拖一下都会重编号，同编号上可能已经是另一步了。
  d.editType = step.type
  d.editAlias = (step.target && step.target.alias) || ''
}

// 编辑中的那一步还在不在原位。
function editedStepAlive() {
  const d = draft.value
  if (!d || !d.editNo) return false
  const step = steps.value.find((item) => item.no === d.editNo)
  return !!step && step.type === d.editType &&
    ((step.target && step.target.alias) || '') === d.editAlias
}

// 编辑态的提交：字段映射和插入一一对应，只是换成 PATCH 那一步。
function buildDraftEditPayload(current) {
  if (current.kind === 'slider') {
    return { selector: (current.sliderSelector || '').trim(),
      attempts: current.sliderAttempts, timeout: current.sliderTimeout,
      model: (current.sliderModel || '').trim() }
  }
  if (current.kind === 'captcha') {
    const selector = (current.captchaSelector || '').trim()
    if (!selector) throw new Error('验证码位置不能为空：点「拾取」重新选一次')
    return { selector,
      input_selector: (current.captchaInputSelector || '').trim(),
      charset: current.captchaCharset, length: current.captchaLength,
      attempts: current.captchaAttempts, timeout: current.captchaTimeout,
      model: (current.captchaModel || '').trim() }
  }
  if (current.kind === 'upload') {
    if (!current.target) throw new Error('请先拾取「选择文件」按钮所在的区域')
    if (!current.uploadAsset) throw new Error('请先选择要导入的文件')
    return { target_alias: current.target,
      file: { path: current.uploadAsset.path, name: current.uploadAsset.name,
        size: current.uploadAsset.size, sha256: current.uploadAsset.sha256 } }
  }
  if (current.kind === 'download') {
    if (!current.target) throw new Error('请先拾取触发下载的按钮')
    return { target_alias: current.target, expect: downloadExpect(current) }
  }
  if (current.kind === 'capture') {
    if (!current.target) throw new Error('请先拾取要提取的元素')
    const name = (current.captureVar || '').trim()
    if (!name) throw new Error('变量名不能为空')
    return { target_alias: current.target, var: name,
      mode: current.captureMode, nth: current.captureNth, wait: current.captureWait }
  }
  if (current.kind === 'fill') {
    return { target_alias: current.target, value: current.actionValue ?? '' }
  }
  // 断言 / 等待：整条意图替换。换类型、改期望值、行断言改列都在里面。
  return { intent: buildFormIntent(current) }
}

async function saveDraftEdit() {
  const current = draft.value
  if (!current || !current.editNo || current.inserting) return
  let payload
  try {
    payload = buildDraftEditPayload(current)
  } catch (error) {
    ElMessage.warning(error.message)
    return
  }
  const no = current.editNo
  current.inserting = true
  try {
    const { data } = await api.updateRecordingStep(no, payload)
    // 先收表单再套快照：保存可能改变类型（断言↔等待），
    // 让 applySession 里的「这一步还在不在」判断看到的是旧状态，只会白弹一句提示。
    closeDraft()
    applySession(data)
    revealStep(no)
    ElMessage.success(`已保存第 ${no} 步的修改`)
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

// 关表单前问一句：编辑态丢了要重新点一遍拾取、重新选文件，比插入草稿贵得多。
async function requestCloseDraft() {
  const current = draft.value
  if (current && current.editNo && draftSignature(current) !== current.baseline) {
    try {
      await ElMessageBox.confirm('这一步的改动还没保存，关掉就丢了。继续？', '放弃修改',
        { type: 'warning', confirmButtonText: '放弃修改', cancelButtonText: '继续编辑' })
    } catch {
      return
    }
  }
  closeDraft()
}

function closeDraft() {
  if (draft.value && draft.value.picking) togglePick(false, true)
  draft.value = null
  // 停止后才开的轮询（为了接拾取结果）用完就收。
  if (!isRecording.value) stopPolling()
}

// 新插入的步骤：滚进视野 + 高亮 1.2 秒，否则插在中间那一下没有任何反馈
function revealStep(no) {
  flashingNo.value = no
  nextTick(() => {
    const el = document.querySelector(`.timeline .step[data-step-no="${no}"]`)
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  })
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => { flashingNo.value = 0 }, 1200)
}

function needsTarget(type) { return NEEDS_TARGET.has(type) }
function needsValue(type) { return NEEDS_VALUE.has(type) }
// 同一个输入框在不同类型下要的是不同的东西：文字、值、地址。
// 写上具体名字，用户不用回头看上面选的是哪种断言。
const VALUE_LABELS = { text_contains: '文字', text_equals: '文字', value_equals: '值',
  url_contains: '地址', page_text_contains: '文字', page_text_not_contains: '文字（整页都不该出现）' }
function valueLabel(type) { return VALUE_LABELS[type] || '值' }

async function parseDraft() {
  const current = draft.value
  if (!current || current.parsing) return
  current.parsing = true
  current.parsed = null
  current.verify = null
  try {
    const { data } = await api.parseRecordingIntent(current.text.trim(), config.model)
    // 解析要等模型几秒，期间用户可能已经关掉草稿或换了一个。
    if (draft.value === current) applyParsed(current, data.intent)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    if (draft.value === current) current.parsing = false
  }
}

// 老类型归一：模型或历史数据里可能还是 wait_visible / wait_hidden，
// 它们等价于 visible / hidden 加一个「允许等待」，落到表单上就拆成这两个字段。
const LEGACY_WAIT = { wait_visible: 'visible', wait_hidden: 'hidden' }

function kindForIntent(type) {
  return type === 'sleep' ? 'sleep' : 'assert'
}

// 解析结果直接落到表单字段上：用户能改，插入只认表单。
// 之前预览和表单是两套数据，点了「确认插入」提交的是预览，改表单完全没用。
function applyParsed(current, intent) {
  const legacy = LEGACY_WAIT[intent.type]
  // 模型可能给出别的语义（在「添加断言」里写了「等到遮罩消失」），卡片种类跟着结果走。
  current.kind = kindForIntent(intent.type)
  current.intentType = legacy || intent.type
  current.target = intent.target || null
  current.value = intent.value || ''
  if (intent.seconds != null) current.seconds = Number(intent.seconds)
  // 解析结果也走「默认等到成立」：模型没给 timeout 时（它只在描述里明确说了秒数才给），
  // 不能把默认值清成 false——那会让用户刚看到的 10 秒悄悄退回隐式等待。
  current.allowWait = true
  if (intent.timeout != null) current.timeout = Number(intent.timeout)
  if (intent.interval != null) current.interval = Number(intent.interval)
  if (intent.reload != null) current.reload = !!intent.reload
  // 解析出等待就展开高级区，否则用户看不到「这条会等 360 秒」。
  if (current.allowWait) current.pollOpen = true
  current.parsed = intent
  // 等 DOM 更新后再记签名，否则 computed 立即求值会被当成「用户改过了」。
  nextTick(() => {
    if (draft.value === current) current.parsedSig = formSig.value
  })
}

async function verifyDraft() {
  const current = draft.value
  if (!current || current.verifying) return
  let intent
  try {
    intent = buildFormIntent(current)
  } catch (error) {
    ElMessage.warning(error.message)
    return
  }
  current.verifying = true
  try {
    const { data } = await api.verifyRecordingIntent(intent)
    if (draft.value === current) {
      current.verify = data
      // 窄栏里结果块会出现在可视区之外，验证完要把它带进视野，否则以为没反应。
      // 等一帧再滚：块刚插进 DOM 时高度还没算出来，nearest 会滚不到位。
      setTimeout(() => {
        const box = document.querySelector('.draft-card .verify-box')
        if (box && box.scrollIntoView) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
      }, 80)
    }
  } catch (error) {
    if (draft.value === current) current.verify = null
    ElMessage.error(errorText(error))
  } finally {
    if (draft.value === current) current.verifying = false
  }
}

async function closeBrowser() {
  try {
    await ElMessageBox.confirm(
      '关闭后就无法再在当前页面拾取元素或验证断言了。已录步骤、生成与回放校验都不受影响。',
      '关闭浏览器',
      { confirmButtonText: '关闭', cancelButtonText: '先留着', type: 'warning' }
    )
  } catch {
    return
  }
  closingBrowser.value = true
  try {
    // 后端在真正关窗口之前就把「关掉之后」的快照回过来了（browser_open=false）。
    // 直接用它，别再拉一次 /current：那一次会和 _shutdown 赛跑，拿回的还是 true，
    // 按钮要多停留 1~2 秒，看起来就像「点一次没反应」。
    const { data } = await api.closeRecordingBrowser()
    applySession(data)
    ElMessage.success('已关闭浏览器')
  } catch (error) {
    ElMessage.error(errorText(error))
    // 出错才回头校准一次真实状态。
    loadCurrent()
  } finally {
    closingBrowser.value = false
  }
}

// 顶部「更多」：拾取 / 配置 / 关浏览器。都是低频动作，占着标题条只会把状态挤到换行。
function onPanelMenu(command) {
  if (command === 'pick') return togglePick(!picking.value)
  if (command === 'config') {
    configExpanded.value = !configExpanded.value
    return
  }
  if (command === 'close') return closeBrowser()
}

// 工具行「更多」：封装 / 动作库 / 关浏览器。动作库复用同一个 popover，不另起一套 UI。
function onPanelTool(command) {
  if (command === 'pack') return toggleSelectMode()
  if (command === 'ai-group') return startAiGroup()
  if (command === 'library') {
    actionLib.open = true
    return
  }
  // 「插入关闭浏览器步骤」和「关闭浏览器」是两件事：前者只加一条步骤声明。
  if (command === 'close-step') return insertClose(null)
  if (command === 'close') return closeBrowser()
}

// 收起 / 展开：后端负责把整扇面板窗口挪出屏幕右缘或摆回并排，前端只跟结果。
// 收起后屏幕上只剩最右边一条 36 CSS 的把手（见 .panel-handle），点它走 expandPanel。
async function collapsePanel() {
  try {
    const { data } = await api.setRecordingPanelMode('hidden')
    panelHidden.value = !!(data && data.panel_hidden)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function expandPanel() {
  try {
    const { data } = await api.setRecordingPanelMode('expanded')
    panelHidden.value = !!(data && data.panel_hidden)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 行内「+」的入口：刷新/关闭走独立通道，就地续录直接改锚点，其余打开草稿卡。
function onInsertCommand(kind, afterNo) {
  if (actionEditBlocked()) return
  if (kind === 'anchor') return setInsertAnchor(afterNo)
  if (kind === 'anchorOff') return setInsertAnchor(null)
  if (kind === 'replayFrom') return confirmReplayFrom(afterNo)
  if (kind === 'duplicate') return duplicateStep(afterNo)
  if (kind === 'goto') return insertGoto(afterNo)
  if (kind === 'reload') return insertReload(afterNo)
  if (kind === 'close') return insertClose(afterNo)
  // 接口步骤走弹窗，不进 openDraft：它的字段是嵌套的（请求/校验/取值），
  // 表单卡片那套一层平铺的字段放不下。
  if (kind === 'api') return openApiStep(null, afterNo)
  openDraft(kind, afterNo)
}

// 从任意一步起步。确认只占一行，不预判变量和页面状态——起点太靠后会缺变量
// （前面的「提取变量」不执行），第 52 步的断言会报一个只有变量名的错，
// 看到那个就往后退几步，别当成定位失效。
async function confirmReplayFrom(no) {
  const tail = steps.value.filter((s) => s.no >= no).length
  const hint = no > 1
    ? `需要它已经是第 ${no - 1} 步跑完的样子——不对就先用页面自己调。`
    : '会先清成空白页，再按第 1 步重新打开起始地址。'
  try {
    await ElMessageBox.confirm(
      `从这里往后跑 ${tail} 步，浏览器保持当前页面。${hint}`,
      `从第 ${no} 步开始回放？`,
      { confirmButtonText: '开始', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  if (!canReplayHere.value) {
    ElMessage.warning('浏览器已关闭，没法在这个窗口里回放')
    return
  }
  return replayFrom(no)
}


// 就地续录：让接下来录到的步骤落在这一步之后。停止后再录不到东西，
// 所以只在录制中开放——停着的时候要在中间补一步，用同一菜单里的「插入点击 / 输入」。
async function setInsertAnchor(no) {
  try {
    const { data } = await api.setRecordingInsertAfter(no)
    applySession(data)
    if (no) ElMessage.success(`后续录制和手动插入都会落在第 ${no} 步之后`)
    else ElMessage.success('已回到末尾：后续录制和插入都追加在最后')
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 工具栏两个下拉：插入类走 onInsertCommand（和行内「+」同一条路径），
// 特殊能力走 openDraft。afterNo 传空表示追加到末尾。
function onInsertTool(kind) {
  if (!canEdit.value) return
  onInsertCommand(kind, null)
}

function onMoreTool(kind) {
  if (!canEdit.value) return
  if (kind === 'file') {
    openFileDraft()
    return
  }
  if (kind === 'verify') {
    openDraft('slider')
    return
  }
  openDraft(kind)
}

async function insertReload(afterNo = null) {
  if (addingReload.value) return
  addingReload.value = true
  // 工具栏不带落点：跟着「就地续录」锚点（或回放失败的那一步）走，和草稿卡一致。
  // 显式传过去还有一个用处——插完能滚到真正落地的那一行，而不是列表末尾。
  const at = afterNo === null || afterNo === undefined ? defaultInsertAfter() : afterNo
  try {
    const { data } = await api.addRecordingReload(at)
    applySession(data)
    revealInserted(at)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    addingReload.value = false
  }
}

// 关闭浏览器步骤：和「关闭浏览器」按钮不是一回事——按钮结束这次录制，这一步只是往
// 流程里加一条「脚本走到这里结束浏览器」的声明，录制中的浏览器不会被关掉。
// 打开页面：录制中后端会真的导航一次（等到 domcontentloaded 才返回），
// 所以按钮要有 loading，接口超时也给得比别的操作宽。
// 地址默认填「最近一步记下的 URL」：用户往往就是想在当前这页之后换个地址继续。
// 接口步骤：新建时 afterNo 是落点，编辑时 step 非空。
function openApiStep(step = null, afterNo = null) {
  if (actionEditBlocked()) return
  apiStep.step = step || null
  apiStep.afterNo = (afterNo === null || afterNo === undefined) ? defaultInsertAfter() : afterNo
  apiStep.baseUrl = (session.value && session.value.base_url) || config.baseUrl || ''
  apiStep.visible = true
}

function onApiStepSaved(snapshot) {
  applySession(snapshot)
  revealInserted(apiStep.step ? apiStep.step.no : apiStep.afterNo)
}

async function insertGoto(afterNo = null) {
  if (addingGoto.value) return
  const at = afterNo === null || afterNo === undefined ? defaultInsertAfter() : afterNo
  let url = ''
  try {
    const res = await ElMessageBox.prompt('要重定向到的地址（http / https）', '插入「页面重定向」', {
      confirmButtonText: isRecording ? '打开并插入' : '插入',
      cancelButtonText: '取消',
      inputValue: recentPageUrl(),
      inputPlaceholder: 'https://...',
      inputValidator: (value) => {
        const text = String(value || '').trim()
        if (!/^https?:\/\/[^\s/]+/i.test(text)) return '地址必须以 http:// 或 https:// 开头'
        return true
      }
    })
    url = String(res.value || '').trim()
  } catch {
    return
  }
  addingGoto.value = true
  try {
    const { data } = await api.addRecordingGoto(url, at)
    applySession(data)
    revealInserted(at)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    addingGoto.value = false
  }
}

// 默认地址：最后一条带 URL 的步骤（录制时它就是浏览器当前所在页），
// 没有就去用录制配置里的起始地址。
function recentPageUrl() {
  for (let i = steps.value.length - 1; i >= 0; i -= 1) {
    const step = steps.value[i]
    if (step && step.url) return step.url
  }
  return String(config.baseUrl || '').trim()
}

async function insertClose(afterNo = null) {
  if (addingClose.value) return
  addingClose.value = true
  const at = afterNo === null || afterNo === undefined ? defaultInsertAfter() : afterNo
  try {
    const { data } = await api.addRecordingClose(at)
    applySession(data)
    revealInserted(at)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    addingClose.value = false
  }
}

// 复制一条已有步骤。断言、下载校验、提取变量的配置字段多，重填要重新拾取元素、
// 重新填条件；复制一份再改两个字段是最快的复用方式。
// 定位状态一并沿用（同一页面同一时刻数出来的结论），所以不弹确认，插完直接滚过去。
async function duplicateStep(no) {
  if (!no || duplicatingStep.value) return
  duplicatingStep.value = no
  try {
    const { data } = await api.duplicateRecordingStep(no)
    applySession(data)
    revealInserted(no)
    // 副本落在原步骤后面；点击开新标签页时后端会跳过那条内部步骤，所以号可能是 +2。
    const list = data.steps || []
    const idx = list.findIndex((s) => s.no === no)
    const landed = list[idx + 1] && list[idx + 1].type === 'new_page' ? list[idx + 2] : list[idx + 1]
    ElMessage.success(landed ? `已复制到第 ${landed.no} 步` : '已复制一步')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    duplicatingStep.value = 0
  }
}

async function insertIntent(intent, text) {
  draft.value.inserting = true
  try {
    const afterNo = draft.value.afterNo
    const payload = { intent, text: (text || '').trim() || null }
    // 0 是「插到第 1 步之前」，不能被真假值判断吞掉
    if (afterNo !== null && afterNo !== undefined) payload.after_no = afterNo
    const { data } = await api.addRecordingStep(payload)
    draft.value = null
    applySession(data)
    // 卡片一收起，那一块就空出来了：把新步骤滚进视野并闪一下，明确「加在哪了」。
    // 卡片本来就长在锚点下面时，这一下等于「原地替换成新步骤」，不至于让人以为没反应。
    revealInserted(afterNo)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    if (draft.value) draft.value.inserting = false
  }
}

// 插入位置推算：after_no 为空就是末尾；否则落在锚点后面，
// 但后端不会插进「点击 → 新标签页」这一对里，遇到就再往后挪一位（与 session.add_intent_step 一致）。
function revealInserted(afterNo) {
  const list = steps.value
  if (!list.length) return
  let pos = list.length - 1
  if (afterNo === 0) {
    // 插到最前面：新步骤就是第 1 条
    pos = 0
  } else if (afterNo !== null && afterNo !== undefined) {
    const idx = list.findIndex(s => s.no === afterNo)
    if (idx >= 0) pos = list[idx + 1] && list[idx + 1].type === 'new_page' ? idx + 2 : idx + 1
  }
  const step = list[pos] || list[list.length - 1]
  if (step) revealStep(step.no)
}

// ---- 表格行断言（row_match） ----

// 拾取表格里任意一格后，后端会在当前页面上把这张表读出来：行定位、表头、每列在行内的
// 位置。这里只负责展示和编辑条件——判定口径在后端，生成出去的回放用的是同一段逻辑。
async function loadTable(alias) {
  const current = draft.value
  if (!current || !alias) return
  current.tableLoading = true
  current.tableError = ''
  try {
    const { data } = await api.describeRecordingTable(alias)
    // 等接口这段时间用户可能换了类型或关了草稿，结果不能盖到新草稿上。
    if (draft.value !== current) return
    current.table = data
    current.rowScope = 'any'
    const first = (data.headers || [])[0]
    current.columns = first ? [makeRowColumn(first)] : []
  } catch (error) {
    if (draft.value === current) {
      current.table = null
      current.columns = []
      current.tableError = errorText(error) || '这张表读不出来；换个单元格再拾取一次'
    }
  } finally {
    if (draft.value === current) current.tableLoading = false
  }
}

function defaultTimeRule() {
  return { mode: 'recent', format: TIME_FORMATS[0], minutes: '1', tolerance: '60', timezone: 'local' }
}

// 老草稿/老步骤里的时间列可能只存了 mode + format，回填时把缺的默认值补齐，
// 表单里的分钟数和容差保持字符串，空着也能被输入框正常编辑。
function normalizeTimeRule(rule) {
  const src = rule || {}
  return {
    mode: TIME_MODES.some((item) => item.value === src.mode) ? src.mode : 'recent',
    format: src.format || TIME_FORMATS[0],
    minutes: src.minutes != null ? String(src.minutes) : '1',
    tolerance: src.tolerance != null ? String(src.tolerance) : '60',
    timezone: src.timezone ? src.timezone : 'local'
  }
}

function makeRowColumn(header) {
  const item = header || { name: '', index: 0 }
  return {
    key: ++rowColumnSeq, header: item.name, index: item.index, value: '',
    op: 'text', time: defaultTimeRule()
  }
}

function onRowColumnOpChange(col) {
  if (col.op === 'time' && !col.time) col.time = defaultTimeRule()
}

// 和后端 table_probe.time_rule_text / 生成库里的说明保持一致，步骤摘要和报错读同一套话。
function timeRuleText(rule) {
  const item = rule || {}
  const mode = item.mode || 'recent'
  const fmt = item.format || TIME_FORMATS[0]
  let text
  if (mode === 'format') text = `符合时间格式 ${fmt}`
  else if (mode === 'today') text = `是今天（格式 ${fmt}）`
  else {
    text = `在最近 ${Number(item.minutes) || 1} 分钟内（格式 ${fmt}，允许误差 ${Number(item.tolerance) || 0} 秒）`
  }
  if (item.timezone) text += `，时区 ${item.timezone}`
  return text
}

function addRowColumn() {
  const current = draft.value
  if (!current || !current.table) return
  const headers = current.table.headers || []
  // 默认挑一个还没用过的表头，省得每次都要手选。
  const used = new Set(current.columns.map((col) => col.header))
  const next = headers.find((h) => !used.has(h.name)) || headers[0]
  current.columns.push(makeRowColumn(next))
}

function removeRowColumn(index) {
  const current = draft.value
  if (!current || current.columns.length <= 1) return
  current.columns.splice(index, 1)
}

// 换了表头就把列序号一起换掉：这个序号是「表头找不到时」的兜底，必须和名字一致。
function syncRowColumnIndex(column) {
  const hit = (draft.value?.table?.headers || []).find((h) => h.name === column.header)
  if (hit) column.index = hit.index
}

function buildFormIntent(current) {
  // 「等待加载」只有两个参数，不参与断言那套目标 / 文字 / 轮询字段。
  if (current.kind === 'ready') {
    const timeout = Number(current.readyTimeout)
    if (!(timeout > 0 && timeout <= MAX_WAIT_SECONDS)) {
      throw new Error(`最多等需在 1 到 ${MAX_WAIT_SECONDS} 秒之间`)
    }
    return { type: 'page_ready', target: null, value: null, seconds: null,
      timeout, interval: null, reload: false, state: current.state || 'load' }
  }
  const type = current.intentType
  const intent = { type, target: null, value: null, seconds: null,
    timeout: null, interval: null, reload: false,
    table: null, columns: null, scope: null }
  if (type === 'values_match') {
    // 两侧各自是「变量」或「页面元素 + 取第几个」。元素侧不写 target：插入时走
    // add_compare_steps，由它先把规则落成变量，落库的断言永远是「变量 vs 变量」。
    const leftMode = current.matchLeftMode || 'var'
    if (leftMode === 'var') {
      const left = (current.matchLeft || '').trim()
      if (!left) throw new Error('左边选一个变量，或把左值切到「页面元素」再拾取一个')
      intent.left_var = left
    } else {
      if (!current.matchLeftTarget) throw new Error('左边还没拾取元素：点「拾取」再点页面上的元素')
      intent.left_element = elementSideOf(current.matchLeftTarget, current.matchLeftPick)
    }
    intent.op = current.matchOp || 'equal'
    intent.compare = current.matchCompare || 'auto'
    intent.right_var = null
    intent.right_const = null
    const rightMode = current.matchRightMode || 'var'
    if (rightMode === 'var') {
      const right = (current.matchRight || '').trim()
      if (!right) throw new Error('右边选一个变量，或把右值切到「常量」「页面元素」')
      if (leftMode === 'var' && right === (current.matchLeft || '').trim()) {
        throw new Error('两边是同一个变量，这条断言永远成立，换一个吧')
      }
      intent.right_var = right
    } else if (rightMode === 'const') {
      // 空输入框按「还没填」处理，不按「要和空字符串比」——后者几乎都是误触，
      // 真要比空值应该去比一个读出来是空的元素或变量。
      const text = String(current.matchRightConst ?? '')
      if (!text.length) throw new Error('右值选了「常量」，但还没填内容')
      intent.right_const = text
    } else {
      if (!current.target) throw new Error('右边还没拾取元素：点「拾取」再点页面上的元素')
      intent.right_element = elementSideOf(current.target, current.matchRightPick)
    }
    // 编辑已有步骤只能改值、不能改形状：回放那侧只认 right_var / target，
    // 「元素 + 取第几个」要多一条提取步骤，属于新插一条比较，不是改这一条。
    if (current.editNo) {
      if (intent.left_element) {
        throw new Error('编辑已有步骤不能把左值换成「页面元素」；要比新的一对，直接插一条新的')
      }
      if (intent.right_element) {
        if ((current.matchRightPick || {}).mode !== 'text') {
          throw new Error('编辑已有步骤时，元素那侧只能按整段文字比；要比数字请插一条新的两值比较')
        }
        delete intent.right_element
        intent.target = current.target
      }
    }
  }
  if (type === 'row_match') {
    if (!current.table) throw new Error('请先拾取表格：点「拾取」，再点表格里任意一格')
    const columns = []
    for (const col of current.columns || []) {
      const header = col.header || ''
      const index = Number(col.index) || 0
      if (col.op === 'time') {
        const rule = col.time || {}
        const mode = rule.mode || 'recent'
        const format = String(rule.format || '').trim()
        if (!format) throw new Error('时间条件请填写时间格式')
        const time = { mode, format }
        if (mode === 'recent') {
          const rawMinutes = String(rule.minutes ?? '').trim()
          const rawTolerance = String(rule.tolerance ?? '').trim()
          const minutes = Number(rawMinutes)
          const tolerance = Number(rawTolerance)
          if (!/^\d+$/.test(rawMinutes) || minutes < 1 || minutes > 1440) {
            throw new Error('「最近 N 分钟」的分钟数需在 1 到 1440 之间')
          }
          if (!/^\d+$/.test(rawTolerance) || tolerance < 0 || tolerance > 3600) {
            throw new Error('时间容差需在 0 到 3600 秒之间')
          }
          time.minutes = minutes
          time.tolerance = tolerance
        }
        const tz = String(rule.timezone || '').trim()
        time.timezone = !tz || tz === 'local' ? '' : tz
        columns.push({ header, index, value: '', op: 'time', time })
        continue
      }
      const value = String(col.value || '').trim()
      if (value) columns.push({ header, index, value })
    }
    if (!columns.length) throw new Error('至少给一列填上期望值或配置时间条件')
    intent.table = {
      rows_selector: current.table.rows_selector,
      header_selector: current.table.header_selector || '',
      headers: (current.table.headers || []).map((h) => h.name),
      // alias 让「验证当前页面」能回到录制那一刻的 frame（表在 iframe 里时尤其重要）。
      alias: current.tableTarget || '',
      route: current.table.route || '',
      page_index: current.table.page_index || 0
    }
    intent.columns = columns
    intent.scope = current.rowScope || 'any'
    if (intent.scope === 'custom') {
      const spec = String(current.rowScopeRows || '').trim()
      // 空着就拦住：交给后端会退化成「任意一行」，用户以为限定了行、其实没限。
      if (!spec) throw new Error('自定义行范围请填「第几行」，例如 2 或 2-5')
      intent.scope_rows = spec
    }
  }
  // 两值比较的元素侧走 *_element（只有预演用），不占 target；唯一会用到 target 的
  // 是「编辑老的变量 vs 元素」那一路，它在上面的分支里已经把 target 填好了。
  const needsTargetHere = needsTarget(type) && type !== 'values_match'
  if (needsTargetHere) {
    if (!current.target) throw new Error('请先拾取目标元素：点「拾取」，再点页面上的那个元素')
    intent.target = current.target
  }
  if (needsValue(type)) {
    const value = String(current.value || '').trim()
    if (!value) throw new Error('请填写文字或值')
    intent.value = value
  }
  if (type === 'sleep') {
    const seconds = Number(current.seconds)
    if (!(seconds > 0 && seconds <= MAX_SLEEP_SECONDS)) {
      throw new Error(`固定等待需在 0 到 ${MAX_SLEEP_SECONDS} 秒之间`)
    }
    intent.seconds = seconds
  }
  // 勾了「允许等待」才带 timeout：不勾就回到框架默认的显式等待
  // （Playwright 5 秒、SeleniumLibrary 10 秒，界面上看不到也改不了）。
  if (type !== 'sleep' && current.allowWait) {
    const timeout = Number(current.timeout)
    if (!(timeout > 0 && timeout <= MAX_WAIT_SECONDS)) {
      throw new Error(`最长等待需在 1 到 ${MAX_WAIT_SECONDS} 秒之间`)
    }
    intent.timeout = timeout
    intent.reload = !!current.reload
    if (current.reload) {
      const interval = Number(current.interval)
      if (!(interval >= 1 && interval <= MAX_POLL_INTERVAL)) {
        throw new Error(`刷新间隔需在 1 到 ${MAX_POLL_INTERVAL} 秒之间`)
      }
      if (interval > timeout) throw new Error('刷新间隔不能大于最长等待')
      intent.interval = interval
    }
  }
  return intent
}

function insertFromForm() {
  // 编辑态：同一张表单，只是提交改成写回那一步，不新增。
  if (draft.value?.editNo) {
    saveDraftEdit()
    return
  }
  // 滑块 / 验证码不是 intent：它们没有目标元素，也不是断言，走自己的接口。
  if (draft.value?.kind === 'slider') {
    insertSliderStep()
    return
  }
  if (draft.value?.kind === 'captcha') {
    insertCaptchaStep()
    return
  }
  if (draft.value?.kind === 'upload') {
    insertUploadStep()
    return
  }
  if (draft.value?.kind === 'download') {
    insertDownloadStep()
    return
  }
  if (draft.value?.kind === 'capture') {
    insertCaptureStep()
    return
  }
  if (draft.value?.kind === 'click' || draft.value?.kind === 'fill') {
    insertActionStep()
    return
  }
  // 两值比较里只要有一侧是「页面元素」，就得先有变量：交给合并插入，一次把
  // 两条提取 + 一条比较插进去。两侧都是变量时照旧走单条断言，产物和以前一样。
  if (draft.value?.kind === 'assert' && draft.value.intentType === 'values_match'
    && (draft.value.matchLeftMode === 'element' || draft.value.matchRightMode === 'element')) {
    insertCompareSteps()
    return
  }
  let intent
  try {
    intent = buildFormIntent(draft.value)
  } catch (error) {
    ElMessage.warning(error.message)
    return
  }
  insertIntent(intent, draft.value.text)
}

async function insertCaptureStep() {
  const current = draft.value
  const alias = (current.target || '').trim()
  if (!alias) {
    ElMessage.warning('先拾取要提取的元素')
    return
  }
  const name = (current.captureVar || '').trim()
  if (!name) {
    ElMessage.warning('给这个值起个变量名：后面的断言要用它引用')
    return
  }
  current.inserting = true
  try {
    const { data } = await api.addRecordingCapture({
      after_no: current.afterNo,
      target_alias: alias,
      var: name,
      mode: current.captureMode,
      nth: current.captureNth,
      wait: current.captureWait,
    })
    applySession(data)
    closeDraft()
    ElMessage.success(`已插入提取变量步骤：${name}`)
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

async function insertActionStep() {
  const current = draft.value
  const alias = (current.target || '').trim()
  if (!alias) {
    ElMessage.warning('先拾取要操作的页面元素')
    return
  }
  current.inserting = true
  try {
    const { data } = await api.addRecordingAction({
      // kind 直接就是步骤类型：click / fill，和录制得到的是同一种步骤。
      type: current.kind,
      after_no: current.afterNo ?? null,
      target_alias: alias,
      // 只有输入需要内容；留空是合法的（回放时把输入框清空）。
      value: current.kind === 'fill' ? (current.actionValue ?? '') : null,
    })
    const afterNo = current.afterNo || null
    applySession(data)
    closeDraft()
    revealInserted(afterNo)
    ElMessage.success(current.kind === 'fill' ? '已插入输入步骤' : '已插入点击步骤')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

async function insertCompareSteps() {
  const current = draft.value
  // 先过一遍和「插入断言」同一套校验：少了拾取、变量名不合法、两边同一个变量，
  // 报错都来自 buildFormIntent，两个入口不会给出两种说法。
  let intent
  try {
    intent = buildFormIntent(current)
  } catch (error) {
    ElMessage.warning(error.message)
    return
  }
  const sideOf = (variable, element) => (element
    ? { target_alias: element.target, mode: element.mode, nth: element.nth }
    : { var: variable })
  const left = sideOf(intent.left_var, intent.left_element)
  const right = sideOf(intent.right_var, intent.right_element)
  current.inserting = true
  try {
    const { data } = await api.addRecordingCompare({
      after_no: current.afterNo ?? null,
      op: intent.op,
      compare: intent.compare,
      left,
      right,
    })
    const added = [left, right].filter((side) => side.target_alias).length
    closeDraft()
    applySession(data)
    revealInserted(current.afterNo)
    ElMessage.success(added ? `已插入 ${added} 条提取变量 + 1 条比较` : '已插入两值比较')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    current.inserting = false
  }
}

async function insertSliderStep() {
  const current = draft.value
  current.inserting = true
  try {
    const afterNo = current.afterNo
    const { data } = await api.addRecordingSlider({
      after_no: afterNo,
      selector: (current.sliderSelector || '').trim(),
      attempts: current.sliderAttempts,
      timeout: current.sliderTimeout,
      model: (current.sliderModel || '').trim(),
    })
    applySession(data)
    closeDraft()
    revealInserted(afterNo)
    ElMessage.success('已插入滑块验证步骤')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

async function insertCaptchaStep() {
  const current = draft.value
  const selector = (current.captchaSelector || '').trim()
  if (!selector) {
    // 没有位置就没法识别。猜一个位置比报错更糟：会截到别的图，认出来的码填进去必错。
    ElMessage.warning('请先点「拾取」在浏览器里点一下验证码图片')
    return
  }
  current.inserting = true
  try {
    const afterNo = current.afterNo
    const { data } = await api.addRecordingCaptcha({
      after_no: afterNo,
      selector,
      input_selector: (current.captchaInputSelector || '').trim(),
      charset: current.captchaCharset,
      length: current.captchaLength,
      attempts: current.captchaAttempts,
      timeout: current.captchaTimeout,
      model: (current.captchaModel || '').trim(),
    })
    applySession(data)
    closeDraft()
    revealInserted(afterNo)
    ElMessage.success('已插入验证码识别步骤')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

function formatBytes(size) {
  const value = Number(size) || 0
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

// 体积在界面上按 KB 填，落库是字节。小文件（十几字节）四舍五入会变成 0，
// 而 0 的语义是「不限体积」——「打开表单什么都没改就保存」会把已有约束悄悄抹掉。
// 所以只要填了非 0，就至少留 1 字节。
function minBytesFromKb(kb) {
  const value = Math.max(0, Number(kb) || 0)
  if (!value) return 0
  return Math.max(1, Math.round(value * 1024))
}

// 文件名后缀直接定解析器：选错方向时报出来的是「只有 1 行，像是空表」，
// 比选对时的报错难查得多——csv 解析器读 xlsx 能「解码成功」，只是数出来一行。
function syncDownloadParse() {
  const current = draft.value
  if (!current) return
  const name = String(current.downloadName || '').toLowerCase()
  if (/\.(xlsx|xlsm|xls)$/.test(name)) current.downloadParse = 'xlsx'
  else if (/\.csv$/.test(name)) current.downloadParse = 'csv'
}

// 下载校验的条件只在这里拼：插入和编辑共用一份，两个入口不会对「数字还是变量」给出两种结论。
function downloadExpect(current) {
  const parse = current.downloadParse || 'none'
  const useVar = parse !== 'none' && !!current.downloadRowsUseVar
  const varName = (current.downloadRowsVar || '').trim()
  if (useVar && !varName) throw new Error('行数选了「变量」，但还没选具体的变量')
  return {
    name: (current.downloadName || '').trim(),
    min_bytes: minBytesFromKb(current.downloadMinKb),
    parse,
    // 不校验内容时行数要归零，否则后端会按「0 行也算要求」记一条没意义的约束。
    // 用变量时固定数字也归零：两个都留着，回放到底读哪个会变成猜。
    min_rows: parse === 'none' || useVar ? 0 : Number(current.downloadRows) || 0,
    min_rows_var: useVar ? varName : '',
    // 表头只加在变量上：变量取的是页面「共 N 条」（数据行），文件里还有表头；
    // 固定数字模式填的就是文件行数，再补表头会把用户的意图翻倍。
    header_rows: useVar ? (Number(current.downloadHeaderRows) || 0) : 0,
    timeout: current.downloadTimeout,
  }
}

// 回放报告里那一行文件摘要。三个字段拼一句，缺哪个就少哪个。
function fileSummary(file) {
  if (!file) return ''
  const bits = []
  if (file.name) bits.push(file.name)
  if (file.size != null) bits.push(formatBytes(file.size))
  if (file.rows != null) bits.push(`${file.rows} 行`)
  return bits.join(' · ')
}

// 唤起系统的选文件对话框。选完不是「记下路径」，而是立刻把字节传进工作区：
// 浏览器不会把本机绝对路径交出来，而且绝对路径换一台机器就断。
function pickUploadFile() {
  if (!uploadInput.value) return
  // 先清空，否则连续选同一个文件时 change 不会触发。
  uploadInput.value.value = ''
  uploadInput.value.click()
}

async function onUploadPicked(event) {
  const file = event.target.files && event.target.files[0]
  if (!file || !draft.value) return
  const current = draft.value
  current.uploading = true
  try {
    const { data } = await api.uploadRecordingAsset(file)
    // 上传期间用户可能已经关掉弹窗或换了类型，回来别再往旧草稿里写。
    if (draft.value !== current) return
    current.uploadAsset = data
    current.uploadName = `${data.name} · ${formatBytes(data.size)}`
    if (data.dedup) ElMessage.info('工作区里已经有这个文件了，直接复用')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.uploading = false
  }
}

async function insertUploadStep() {
  const current = draft.value
  if (!current.target) {
    ElMessage.warning('请先拾取「选择文件」按钮所在的区域')
    return
  }
  if (!current.uploadAsset) {
    ElMessage.warning('请先选择要导入的文件')
    return
  }
  current.inserting = true
  try {
    const afterNo = current.afterNo
    const { data } = await api.addRecordingUpload({
      after_no: afterNo,
      target: current.target,
      file: current.uploadAsset,
    })
    applySession(data)
    closeDraft()
    revealInserted(afterNo)
    ElMessage.success('已插入文件步骤 · 导入')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

async function insertDownloadStep() {
  const current = draft.value
  if (!current.target) {
    ElMessage.warning('请先拾取触发下载的按钮')
    return
  }
  let expect
  try {
    expect = downloadExpect(current)
  } catch (error) {
    ElMessage.warning(error.message)
    return
  }
  current.inserting = true
  try {
    const afterNo = current.afterNo
    const { data } = await api.addRecordingDownload({
      after_no: afterNo,
      target: current.target,
      expect,
    })
    applySession(data)
    closeDraft()
    revealInserted(afterNo)
    ElMessage.success('已插入文件步骤 · 校验下载')
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    current.inserting = false
  }
}

// 滑块拾取：优先用 id（短、稳），没有就退到录制时算好的绝对路径。
// 绝对路径长一点，但不依赖 class 名；失效时只会退回自动识别，不会点错地方。
function sliderSelectorFrom(target) {
  const snap = (target && target.snap) || target || {}
  if (!snap) return ''
  // 录制侧算好的稳定版（id / 唯一 class / 带 class 的祖先 + 相对路径，都在页面里验过唯一）。
  // 比下面的绝对路径耐用得多：滑块那种 canvas 没有 id，退回 css 就是
  // div:nth-of-type(1) > canvas:nth-of-type(2)，页面多包一层就废。
  if (snap.css_stable) return snap.css_stable
  if (snap.id) {
    try {
      return '#' + CSS.escape(snap.id)
    } catch {
      return '#' + snap.id
    }
  }
  return snap.css || ''
}

async function pickForDraft(field = '', rowKey = null) {
  draft.value.pickBaseline = (session.value?.picks || []).length
  draft.value.picking = true
  // 验证码有两个拾取入口，记住这次点的是哪个，结果回来才知道往哪填。
  draft.value.pickField = field
  draft.value.rowPickKey = field === 'row_text' ? rowKey : null
  // 嵌入模式下停止后浏览器仍然开着，拾取结果只能靠轮询拿回来（录制中本来就在轮询）。
  startPolling()
  await togglePick(true)
}

// 整页文字断言拾取：优先用 text_flat（textContent 折叠空白），和 verify.py 里
// 整页文字断言的取值口径一致，避免点到跨块元素时 innerText 多出空格导致匹配不上。
function pageTextFromPick(target, opts = {}) {
  const snap = (target && target.snap) || {}
  // 整页文字断言按 textContent 折叠（verify.py 的口径）；表格单元格按 innerText
  // （table_probe 的 clean(innerText) 口径），所以行断言传 innerFirst。
  const order = opts.innerFirst
    ? [snap.text, snap.text_flat, snap.name, snap.label]
    : [snap.text_flat, snap.text, snap.name, snap.label]
  const raw = order.find((v) => v) || ''
  return String(raw || '').replace(/\s+/g, ' ').trim().slice(0, opts.max || 500)
}

// ---- 步骤展示 ----
function frameworkName(value) {
  return (FRAMEWORKS.find(f => f.value === value) || {}).label || (value ? value : '未识别')
}

// 平台辅助文件的三种状态：新建、覆盖旧版本、内容一致直接复用。
function platformStateName(state) {
  return ({ created: '新建', updated: '已更新', reused: '已存在·复用' })[state] || state || ''
}

// 检测结果里的绝对路径太长（Python 解释器常常三四层），chips 里只留末尾两段，完整路径放 title。
function tailPath(path, depth = 2) {
  if (!path) return ''
  const parts = String(path).split(/[\\/]+/).filter(Boolean)
  return parts.slice(-depth).join('/')
}

function intentLabel(type) { return INTENT_LABELS[type] || type }

function intentDescription(intent, target) {
  if (!intent) return ''
  // 等页面加载没有目标元素，套用下面那套「类型 + 别名」会读成「等待加载 ，最多 15 秒」。
  if (intent.type === 'page_ready') {
    const state = READY_LABELS[intent.state] || intent.state || '整页加载完'
    return `等待加载：${state}${intent.timeout ? `，最多 ${intent.timeout} 秒` : ''}`
  }
  // 行断言不是「某个元素等于某个值」，套下面的单元素模板会读成「表格行包含：」后面空着。
  if (intent.type === 'row_match') {
    const cells = (intent.columns || []).map((col) => {
      const name = col.header || `第 ${Number(col.index) + 1} 列`
      return col.op === 'time' ? `${name}=${timeRuleText(col.time)}` : `${name}=${col.value}`
    })
    let text = `表格行包含：${cells.join('、')}`
    if (intent.scope === 'first') text += '（首行）'
    else if (intent.scope === 'custom') {
      const spec = String(intent.scope_rows || '').replace('-', '~')
      text += spec ? `（第 ${spec} 行）` : '（自定义行）'
    } else text += '（任意一行）'
    if (intent.timeout) text += `，最多 ${intent.timeout} 秒`
    return text
  }
  // 两值比较：左边是变量、右边是变量 / 常量 / 元素，不写右值就等于没说在比什么——
  // 套下面那套「类型 + 别名」只会得到「两值比较 「筛选结果」」，看不出比较的另一半。
  if (intent.type === 'values_match') {
    const left = intent.left_var || '变量'
    const rightAlias = intent.target || (target && target.alias)
    let right
    if (intent.right_var) right = `变量 ${intent.right_var}`
    else if (intent.right_const != null) right = intent.right_const === '' ? '常量（空）' : `常量 ${intent.right_const}`
    else right = `「${rightAlias || '元素'}」`
    let text = `${left} ${intent.op === 'not_equal' ? '≠' : '='} ${right}`
    if (intent.timeout) text += `，最多 ${intent.timeout} 秒`
    return text
  }
  const parts = [intentLabel(intent.type)]
  const alias = intent.target || (target && target.alias)
  if (alias) parts.push(`「${alias}」`)
  if (intent.value !== null && intent.value !== undefined && intent.value !== '') parts.push(`：${intent.value}`)
  if (intent.type === 'sleep') parts.push(`${intent.seconds} 秒`)
  // 带最长等待就把「等多久、靠不靠刷新推进」写清楚，否则列表里和立即断言长得一样。
  // 接在最后一段后面而不是 push 新段：parts 用空格 join，新段会在逗号前多出一个空格。
  if (intent.timeout) {
    let tail = `，最多 ${intent.timeout} 秒`
    if (intent.reload) tail += `，每 ${intent.interval || 5} 秒刷新一次`
    if (parts.length) parts[parts.length - 1] += tail
    else parts.push(tail)
  }
  return parts.join(' ')
}

function stepKindLabel(type) { return STEP_LABELS[type] || type }
function stepTone(type) { return STEP_TONES[type] || 'info' }

// 接口步骤不用「接口」这个词当标签：它只是说「这是个请求」，等于什么都没说。
// 换成 HTTP 方法本身——GET / POST / DELETE 才是这一步最该被一眼看到的信息，
// 而且方法名短，正好填掉原来那两格汉字的位置。正文因此只留路径，不再重复。
const METHOD_TONES = {
  GET: 'get', HEAD: 'get', OPTIONS: 'get',
  POST: 'post',
  PUT: 'put', PATCH: 'put',
  DELETE: 'delete',
}
function requestMethod(step) {
  return String((step && step.request && step.request.method) || 'GET').toUpperCase()
}
function kindTagClass(step) {
  if (step && step.type === 'request') {
    return ['kind-tag', 'kind-method', 'kind-m-' + (METHOD_TONES[requestMethod(step)] || 'other')]
  }
  return ['kind-tag', 'kind-' + stepTone(step ? step.type : '')]
}
function kindTagText(step) {
  if (step && step.type === 'request') return requestMethod(step)
  return stepKindLabel(step ? step.type : '')
}

// 步骤行里只放路径：完整 URL 一半是同一个 origin，挤掉真正有区分度的部分。
function navPath(url) {
  try {
    const parsed = new URL(url)
    return parsed.pathname + parsed.search + parsed.hash
  } catch {
    return url || ''
  }
}

// 面板窄：goto 的地址放到第二行，标题行不再重复一遍「打开 + 地址」。
function panelStepText(step) {
  if (step.type === 'goto' && step.url) return ''
  return stepDescription(step)
}

// 接口步骤行下面的小字：「校验 2 条 · 变量 total / count」。
// 没有校验也要说一句，否则用户会以为这一步什么都没验。
function apiStepDetail(step) {
  const checks = (step.checks || []).length
  const vars = requestVars(step)
  const bits = [checks ? `校验 ${checks} 条` : '无校验']
  if (vars.length) bits.push(`变量 ${vars.join(' / ')}`)
  return bits.join(' · ')
}
function requestCheckText(step) {
  const n = (step.checks || []).length
  return n ? `校验 ${n} 条` : '没设校验'
}
function requestVars(step) {
  return (step.captures || []).map(item => item && item.var).filter(Boolean)
}

function stepDescription(step) {
  switch (step.type) {
    case 'goto': return `打开 ${step.url || ''}`
    case 'reload': return '刷新当前页面'
    case 'click': return `点击「${step.target ? step.target.alias : '元素'}」`
    // 空值不是「没录到」，而是用户把输入框删空了，回放时要真的清空它。
    case 'fill': return `在「${step.target ? step.target.alias : '输入框'}」中${
      step.value === '' || step.value == null ? '清空内容' : `输入 ${step.value}`}`
    case 'select': return `在「${step.target ? step.target.alias : '下拉框'}」中选择 ${step.label || step.value || ''}`
    case 'press': return `在「${step.target ? step.target.alias : '元素'}」上按 ${step.value || ''}`
    case 'dialog': {
      const action = step.value === 'dismiss' ? '取消' : '确定'
      const message = (step.dialog && step.dialog.message) || ''
      return message ? `弹窗「${message}」→ 点${action}` : `弹窗 → 点${action}`
    }
    case 'new_page': return '切换到新打开的标签页'
    // 接口步骤：方法 + 地址就是它的身份。校验和变量放在下面那行小字里，
    // 挤进同一行会把地址截断——地址恰恰是这一步最该看清的。
    case 'request': {
      // 方法已经做了标签，正文只留路径：同源地址那半截（https://host）没有区分度，
      // 挤掉的正是查询参数这种真正要看的东西。
      const conf = step.request || {}
      return navPath(conf.url) || '（未填地址）'
    }
    // 关浏览器只是一条收尾声明：录制里的浏览器不会因为这一步被关掉。
    case 'close': return '关闭浏览器'
    // 名字后面跟「调用」，一眼能和普通步骤区分：这一步本身什么都不做。
    case 'call': return `调用动作「${step.label || '未命名'}」`
    case 'sleep': return `固定等待 ${step.intent ? step.intent.seconds : ''} 秒`
    // 滑块：把「怎么找容器」和「失败重试几次」写成一句，这两项是回放时最可能出问题的。
    case 'slider': {
      const cfg = step.slider || {}
      const selector = String(cfg.selector || '').trim()
      const attempts = cfg.attempts == null ? 2 : cfg.attempts
      const retry = attempts > 0 ? ` · 失败重试 ${attempts} 次` : ' · 不重试'
      return `过滑块验证（${selector || '自动识别容器'}${retry}）`
    }
    // 验证码：把「认什么」「几位」「输入框要不要自己找」写成一句。
    case 'captcha': {
      const cfg = step.captcha || {}
      const kind = cfg.charset === 'alnum' ? '字母数字'
        : (cfg.charset === 'any' ? '任意字符' : '数字')
      const bits = [kind]
      if (cfg.length) bits.push(`${cfg.length} 位`)
      bits.push(String(cfg.input_selector || '').trim() ? '指定输入框' : '自动找输入框')
      const attempts = cfg.attempts == null ? 2 : cfg.attempts
      if (attempts > 0) bits.push(`失败重试 ${attempts} 次`)
      return `识别验证码并填入（${bits.join(' · ')}）`
    }
    case 'upload': {
      const name = (step.file && step.file.name) || '文件'
      const size = step.file && step.file.size ? `（${formatBytes(step.file.size)}）` : ''
      return `导入 ${name}${size} → 「${step.target ? step.target.alias : '上传控件'}」`
    }
    // 下载：把「期望什么文件、要几行」写出来。只写「校验下载」等于没说。
    case 'download': {
      const cfg = step.expect || {}
      const bits = []
      if (cfg.name) bits.push(String(cfg.name))
      if (cfg.parse && cfg.parse !== 'none') {
        const unit = cfg.parse === 'xlsx' ? 'Excel' : 'CSV'
        const head = Number(cfg.header_rows) || 0
        // 变量模式以前只显示 min_rows（恒为 0），看起来像「没设校验」。
        // 写成「至少 total+1 行」：变量名和表头都要露出来。
        if (cfg.min_rows_var) {
          bits.push(`${unit} 至少 ${cfg.min_rows_var}${head ? `+${head}` : ''} 行`)
        } else {
          bits.push(`${unit} 至少 ${cfg.min_rows || 0} 行`)
        }
      }
      if (cfg.min_bytes) bits.push(`≥ ${formatBytes(cfg.min_bytes)}`)
      const tail = bits.length ? ` · ${bits.join(' · ')}` : ' · 有文件即可'
      return `校验下载「${step.target ? step.target.alias : '按钮'}」${tail}`
    }
    // 提取变量：把「取什么」和「存成什么」都写出来——只写「提取变量」等于没说，
    // 而第几个数字恰恰是这一步最该一眼看到的东西（13/67 取 13 还是 67 全在这）。
    case 'capture': {
      const cfg = step.capture || {}
      const name = cfg.var || '变量'
      // 变量名放最前面：面板一行只放得下 13 个字左右，超了会截断，
      // 而「存成什么」比「第几个数字」更该先看到（两者都能在表单里看，变量名还能被后面引用）。
      if ((cfg.mode || 'number') === 'text') return `${name} = 整段文字`
      return `${name} = 第 ${cfg.nth || 1} 个数字`
    }
    case 'assert':
    case 'wait': return intentDescription(step.intent, step.target)
    default: return step.type
  }
}

// 与后端 locators.hits_target 一致：relation 说明这条候选命中的是不是用户点的那个元素。
// 没有 relation 的是改造前录的数据，保持放行——新校验不能把原本能用的步骤判死。
function hitsTarget(candidate) {
  const relation = candidate.relation
  if (!relation) return true
  if (relation === 'other' || relation === 'gone') return false
  return candidate.index == null || candidate.index >= 0
}

// 「已选定」只对当前框架成立：用户可能在 Playwright 下挑的候选，之后又切到 RF。
// 那时这条 desc 属于另一套候选池，生成侧不会采用（emit._pick_locator 只认当前框架的 kind），
// 界面若继续显示它，就变成「弹窗说已选定、脚本写别的」。这里按同一把尺子过滤。
function chosenOf(target) {
  const picked = target && target.chosen
  if (!picked || !picked.desc) return null
  const order = config.framework === 'robot-selenium' ? RF_ORDER : PW_ORDER
  const hit = (target.candidates || []).find(c => c.desc === picked.desc)
  return hit && order.includes(hit.kind) ? picked : null
}

// 与后端 locators.prefer_key 一致：默认按框架的语义强度排，
// 文本里写着会变的数字（volatile）一律沉到结构化候选之后——但不是删除，
// 页面上没有别的可用定位时它仍然是唯一能跑的那条。
function preferenceOf(candidate, framework) {
  const order = framework === 'robot-selenium' ? RF_ORDER : PW_ORDER
  const idx = order.indexOf(candidate.kind)
  const base = idx < 0 ? order.length : idx
  if (!candidate.volatile) return base
  const floor = order.indexOf(VOLATILE_FLOOR[framework] || 'class_part')
  return Math.max(base, floor + 0.5)
}

// 与后端 locators.auto_pool 一致：css / rf_css 不参与自动选取，只要还有任意非结构
// 候选可用（count > 0 且命中目标，哪怕不唯一要配序号），自动挑选就只在非结构候选里进行。
// css 仍展示、可手选，只有所有非结构候选都不可用时才兜底。
function autoPool(framework, candidates = []) {
  const order = framework === 'robot-selenium' ? RF_ORDER : PW_ORDER
  const pool = (candidates || []).filter(c => order.includes(c.kind))
  const semantic = pool.filter(c => !FRAGILE_KINDS.includes(c.kind))
  if (semantic.some(c => (c.count || 0) > 0 && hitsTarget(c))) return semantic
  return pool
}

// 与后端 locators.pick_for 一致：按当前框架挑出第一个唯一、且确实命中目标的候选。
function pickFor(framework, candidates = []) {
  const pool = autoPool(framework, candidates).slice()
    .sort((a, b) => preferenceOf(a, framework) - preferenceOf(b, framework))
  return pool.find(c => c.count === 1 && hitsTarget(c)) || null
}

function effectiveStatus(step) {
  if (!step.target) return null
  // 录制时在登录页，停止时页面已经翻到聊天页：旧元素随旧 document 销毁了，
  // 不能拿新页面重算，也就不能说它「不唯一」。生成仍用录制时的定位。
  // 但「录制时本来就不唯一 / 没核实 / 已选定」不能被这个标记盖掉，否则会隐藏真正的降级信息。
  if (step.target.page_gone) {
    if (step.target.unverified) return 'unverified'
    const gone = chosenOf(step.target)
    if (gone) return gone.index_invalid ? 'invalid' : 'chosen'
    return pickFor(config.framework, step.target.candidates || []) ? 'page_gone' : 'ambiguous'
  }
  // 录制那一刻页面就被这一步带走了（回车提交、点掉链接）：元素不在新 document 上，
  // 定位是按快照推出来的、没核实过。单独标出来让用户回放确认，而不是伪装成唯一或不唯一。
  if (step.target.unverified) return 'unverified'
  // 用户看过页面上的框、亲手选定的：这就是他确认过的定位，不该再按自动选择标成结构定位。
  const picked = chosenOf(step.target)
  if (picked) return picked.index_invalid ? 'invalid' : 'chosen'
  const chosen = pickFor(config.framework, step.target.candidates || [])
  if (!chosen) {
    // 有唯一候选、但每条都指向了别的元素：后端会退回其中一条并标 suspect。
    // 这里跟着标，否则界面说「不唯一」而生成侧其实取不到任何定位，两边对不上。
    // 只看自动选择池：css 在有可用语义候选时不算，避免把「语义多匹配 + 唯一 css」误标成存疑。
    const pool = autoPool(config.framework, step.target.candidates || [])
    const unique = pool.some(c => c.count === 1)
    return unique ? 'suspect' : 'ambiguous'
  }
  if (FRAGILE_KINDS.includes(chosen.kind)) return 'fragile'
  // 定位里写着会变的数字（「916终端总数」）：今天能跑，页面数据一更新就命中 0。
  // 不用红色——它没错，只是活不过下一次数据刷新；但必须让用户在录制时就看见。
  if (chosen.volatile) return 'volatile'
  if (step.target.status === 'stale') return 'stale'
  return 'unique'
}

function withNth(desc, index, count) {
  // index 的语义是「多个匹配里取第几个」。count == 1 时它没有意义，
  // 硬拼会渲染成 .nth(0)——而 row_scoped 这类本身就唯一的定位更没有序号可言。
  if (index == null || (count != null && count <= 1)) return desc
  // RF 的定位本身就是 xpath 字符串，再拼 .nth() 是错的，用中文明说取第几个。
  if (config.framework === 'robot-selenium') return `${desc}  →  第 ${index + 1} 个`
  return `${desc}.nth(${index})`
}

// 这一步属于哪个页面。两个页面都有「确定」时，光看元素名分不出来。
//
// 导航步骤一律不标：它属于全局菜单，标成「点它时所在的页」是错的
// （「终端资产」会被标成故障自愈页）。页面内操作才标，那才是它真正所在的页。
// 名字优先级：有区分度的标题 → 从跳转推断出的中文名 → 路由末段。
function pageLabel(step) {
  const page = step.target && step.target.page
  if (!page) return ''
  if (navStepNos.value.has(step.no)) return ''
  if (page.title && usefulPageTitles.value.has(page.title)) return page.title
  return routeNames.value.get(page.route) || routeLabel(page.route)
}

function routeLabel(route) {
  if (!route) return ''
  const parts = String(route).split('/').filter(Boolean)
  if (!parts.length) return '首页'
  const last = parts[parts.length - 1]
  // 详情页的路由末段是压过的 :id，本身没有信息量，退一段取资源名。
  if (last === ':id' && parts.length > 1) return parts[parts.length - 2]
  // 登录后的落地页没人「跳到」它，推断不出中文名，直接显示 dashboard 很突兀。
  if (['dashboard', 'index', 'home', 'main', 'default'].includes(last.toLowerCase())) return '首页'
  return last
}

function pageTitleAttr(step) {
  const page = step.target && step.target.page
  if (!page) return ''
  return page.title ? `${page.title} · ${page.route}` : page.route
}

function locatorText(target) {
  // 用户亲手选过的，显示他确认的那条：生成时也优先走它（见 emit._locator_info）。
  // chosenOf 会剔掉「切过框架后属于另一套候选」的旧选择——生成侧同样不认它。
  const picked = chosenOf(target)
  if (picked) return withNth(picked.desc, picked.index, picked.count)
  const chosen = pickFor(config.framework, target.candidates || [])
  if (chosen) return withNth(chosen.desc, chosen.index, chosen.count)
  // 没核实过的步骤按快照里语义最强的那条显示，和生成时用的是同一条。
  const first = (target.candidates || [])[0]
  if (target.unverified && first) return first.desc
  return '无唯一定位'
}

function statusLabel(status) {
  return ({
    unique: '唯一', fragile: '结构定位', ambiguous: '不唯一', unverified: '未核实',
    page_gone: '页面已翻页', stale: '页面已变化', chosen: '已选定', invalid: '序号失效',
    suspect: '定位存疑', volatile: '定位含数字'
  })[status] || status
}

// 徽标只写四个字，把「凭什么算唯一」放进 title：role_bare 和普通唯一的前提不一样，
// 不说明的话用户会以为它和「有名字的语义定位」一样稳。
function statusHintBase(step) {
  const status = effectiveStatus(step)
  const chosen = pickFor(config.framework, step.target?.candidates || [])
  if (status === 'volatile') {
    return '定位里写着会被提取的数字（916终端总数）。页面数据一更新就命中 0，取不到值；'
      + '点「定位详情」换一条不含数字的候选，或让开发给这个数值加个固定的 class'
  }
  if (status === 'unique' && chosen?.kind === 'role_bare') {
    return 'role 定位，当前唯一；新增同类控件后按序号取'
  }
  if (status === 'unique' && ['row_scoped', 'rf_row_scoped'].includes(chosen?.kind)) {
    return '按行锚定：先锁业务行，再在行内定位'
  }
  if (status === 'unique' && chosen?.kind === 'rf_id_loose') {
    return '按 id 定位，含数字；刷新可能变化，优先 name / aria'
  }
  if (status === 'page_gone') {
    return '页面已翻走，无法复核；按录制定位生成'
  }
  if (status === 'unique' && ['class_part', 'rf_class_part'].includes(chosen?.kind)) {
    return '按 class 定位，去构建哈希；改类名会失效'
  }
  if (status === 'unique') return '语义定位，唯一命中'
  if (status === 'fragile') return '结构定位，改版可能失效'
  if (status === 'ambiguous') {
    return step.target?.page_gone
      ? '匹配多个元素；页面已翻走，回放确认'
      : '匹配多个元素，按录制序号取'
  }
  if (status === 'unverified') {
    return step.target?.page_gone
      ? '页面已翻走且未复核；按录制定位生成'
      : '元素已消失，未复核；按录制定位生成'
  }
  if (status === 'stale') return '元素已变化，非录制时目标'
  if (status === 'suspect') {
    return '定位命中其他元素，生成不采用；请重新框选'
  }
  if (status === 'chosen') {
    const picked = step.target?.chosen || {}
    const hit = (step.target?.candidates || []).find(c => c.desc === picked.desc)
    const total = hit?.count
    const caveat = step.target?.page_gone ? '；页面已翻走，未复核' : ''
    return `已确认：匹配 ${total ?? '?'} 个，取第 ${(picked.index ?? 0) + 1} 个${caveat}`
  }
  if (status === 'invalid') {
    return '序号已失效，需重新选择'
  }
  return ''
}

// 计数取自按下鼠标那一刻的步骤：点完元素已经没了，徽标仍按当时的结果显示，
// 但要在提示里说清楚，否则用户会奇怪「为什么页面上框不出它」。
function statusHint(step) {
  const base = statusHintBase(step)
  return step.target?.vanished_after
    ? base + '（元素点后消失，计数取按下时）'
    : base
}

function statusTone(status) {
  // ambiguous 现在会降级生成（不再阻断），所以用警告色而不是红色；
  // suspect 是「看着唯一、其实指错了人」，写进脚本必错，用红色。
  return ({
    unique: 'success', fragile: 'warning', ambiguous: 'warning', unverified: 'warning',
    page_gone: 'warning', stale: 'info', chosen: 'success', invalid: 'danger', suspect: 'danger',
    volatile: 'warning'
  })[status] || 'info'
}

// ---- 工作区检测 ----
// ---- 项目记忆 ----
// 后端在录制一开始就在后台读一遍项目（见 backend/.../recording/memory.py），
// 这里只做三件事：显示它学到了什么、准不准、学歪了能删掉。
// 「能删」不是装饰：模型把某个写法记错时，没有擦除通道就等于这个工作区废了。
const projectMemory = ref(null)
const memoryPolling = ref(false)
let memoryTimer = null

const memoryBusy = computed(() => (projectMemory.value?.status || '') === 'learning')

const memoryChip = computed(() => {
  const data = projectMemory.value
  const summary = data?.summary || {}
  if (!data || data.status === 'missing') {
    return { text: '还没学', tone: 'is-warn', hint: '开始录制后会在后台读一遍项目' }
  }
  if (data.status === 'learning') {
    return { text: '学习中', tone: '', hint: '正在读项目，通常录完就绪' }
  }
  if (data.status === 'failed') {
    return { text: '没学成', tone: 'is-warn', hint: (data.error || '').slice(0, 120) || '这次先按老路生成' }
  }
  const counts = `${summary.areas || 0} 处结构 · ${(summary.helpers || []).length} 个封装`
  return data.stale
    ? { text: '已过期', tone: 'is-warn', hint: `${counts}；项目改过，下次生成仍用这份` }
    : { text: '已学', tone: 'is-ok', hint: counts }
})

// 项目地图：一份 markdown（目录职责 + 写法 + 封装）。
// 有地图就只显示地图——旧的 details 列表是地图渲染不出来时的兜底。
const memoryMap = computed(() => (projectMemory.value?.map || '').trim())

const memoryFacts = computed(() => {
  const summary = projectMemory.value?.summary || {}
  const out = []
  if (summary.test_dir) out.push({ key: 'dir', label: '用例目录', text: summary.test_dir })
  if (summary.layout) out.push({ key: 'layout', label: '目录布局', text: summary.layout })
  if (summary.naming) out.push({ key: 'naming', label: '命名', text: summary.naming })
  for (const name of summary.helpers || []) {
    out.push({ key: 'h-' + name, label: '封装', text: name })
  }
  if (summary.files) out.push({ key: 'files', label: '读过', text: summary.files + ' 个文件' })
  return out
})

async function loadMemory(silent = true) {
  clearTimeout(memoryTimer)
  const workspace = (config.workspace || '').trim()
  if (!workspace) {
    projectMemory.value = null
    return
  }
  try {
    const { data } = await api.getRecordingMemory(workspace, config.framework)
    projectMemory.value = data
    // 学习在后台跑：learning 时过一会儿再看一眼，学完就自然停下，不做无限轮询。
    if (data.status === 'learning') {
      memoryTimer = setTimeout(() => loadMemory(true), 12000)
    }
  } catch (error) {
    if (!silent) ElMessage.warning(errorText(error))
  }
}

async function refreshMemory() {
  if (!config.model) {
    ElMessage.warning('先选模型：学画像是模型在读项目')
    return
  }
  memoryPolling.value = true
  try {
    await api.refreshRecordingMemory({
      workspace_path: config.workspace,
      model: config.model,
      framework: config.framework
    })
    projectMemory.value = { ...(projectMemory.value || {}), status: 'learning' }
    memoryTimer = setTimeout(() => loadMemory(true), 6000)
  } catch (error) {
    ElMessage.warning(errorText(error))
  } finally {
    memoryPolling.value = false
  }
}

async function forgetMemory() {
  try {
    await ElMessageBox.confirm(
      '删掉之后，下一次生成不再带项目画像，会重新现场读项目。确定删掉吗？',
      '删掉项目记忆',
      { type: 'warning', confirmButtonText: '删掉', cancelButtonText: '留着' }
    )
  } catch {
    return
  }
  try {
    await api.forgetRecordingMemory(config.workspace)
    projectMemory.value = { status: 'missing' }
  } catch (error) {
    ElMessage.warning(errorText(error))
  }
}

// 换工作区 = 换一套写法，画像必须重新读；换框架同理（Playwright 和 Robot 的约定不通用）。
watch(() => [config.workspace, config.framework], () => loadMemory(true))

async function detectWorkspace() {
  const workspace = (config.workspace || '').trim()
  if (!workspace) return
  detecting.value = true
  try {
    const { data } = await api.detectRecordingWorkspace(workspace, (config.python || '').trim())
    detect.value = data
    // 检测只是「没选过时的预填」，不是权威：项目里同时有 Playwright 和 Robot 时会话、
    // 或者用户就是想拿 RF 写一个 Playwright 仓库时，把选择改回检测结果等于替他做决定。
    // 冲突留给下面那行提示，由用户自己点。自动预填也不改 frameworkSource，下次仍可继续跟检测走。
    if (data.framework && config.frameworkSource !== 'user') config.framework = data.framework
  } catch (error) {
    detect.value = null
    ElMessage.warning(errorText(error))
  } finally {
    detecting.value = false
  }
}

/** 用户亲手点了框架：从此检测结果不再覆盖它（标记随配置一起持久化）。 */
function pickFramework(value) {
  // 点一下就代表「这次由我决定」：哪怕点的正是当前值，也不再让检测改它。
  config.framework = value
  config.frameworkSource = 'user'
}

/** 检测结果和当前选择不一致时，用户主动采纳检测值。 */
function adoptDetectedFramework() {
  if (!detect.value || !detect.value.framework) return
  config.framework = detect.value.framework
  config.frameworkSource = 'user'
}

// ---- 任务书浮层 ----
// 遮罩只是其中一半：panel=1 时本页就是那个 600 多宽的独立窗口，窗口内的 96vw
// 再大也大不过窗口，所以同时让后端把面板窗口铺宽，关掉再摆回并排。
// 窗口调不动（嵌入模式 / 系统拒绝 / 浏览器已关）不影响浮层本身，那是纯增强。
let sheetBodyOverflow = ''

function openPlanSheet() {
  if (planSheetOpen.value) return
  if (!planData.value && !shownPlanError.value) return
  planSheetOpen.value = true
  sheetBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  focusSheetWindow(true)
}

function closePlanSheet() {
  if (!planSheetOpen.value) return
  planSheetOpen.value = false
  document.body.style.overflow = sheetBodyOverflow || ''
  sheetBodyOverflow = ''
  closeNoteComposer()
  focusSheetWindow(false)
}

function focusSheetWindow(open) {
  // 失败不提示：用户此刻在看任务书，窗口能不能挪宽不是他要操心的事。
  api.focusRecordingSheet(open).catch(() => {})
}

function onSheetKeydown(event) {
  if (event.key !== 'Escape' || !planSheetOpen.value) return
  // 进度弹窗压在最上面：Esc 先收它（生成继续），别顺手把任务书也关了。
  if (emitModal.open) {
    dismissEmitModal()
    event.stopPropagation()
    return
  }
  // 意见气泡开着就先让它关：Esc 逐层退回，别一下把整份任务书也关掉。
  if (noteComposer.open) {
    closeNoteComposer()
    event.stopPropagation()
    return
  }
  event.stopPropagation()
  closePlanSheet()
}

watch(planSheetOpen, (open) => {
  if (open) window.addEventListener('keydown', onSheetKeydown, true)
  else window.removeEventListener('keydown', onSheetKeydown, true)
})

// 录制重新开始 = 这一版任务书作废，浮层不能留在屏幕上让人对着旧步骤确认。
watch(isStopped, (stopped) => {
  if (!stopped) closePlanSheet()
})

// ---- 任务书：选中片段写意见 ----
// 不用自定义富文本：任务书本身是普通 DOM，浏览器选区就够用。
// 选完直接在选区下方弹出气泡，不用先点一下按钮、也不用再弹一个居中对话框。
// 意见会记下选区落在哪一步，正文行尾显示编号，右栏（现在是文末意见区）能对上号。
// 气泡尺寸写在这里而不是量 DOM：第一次打开时元素还没渲染，量不到高度。
const NOTE_POP_W = 340
const NOTE_POP_H = 236

function closeNoteComposer() {
  noteComposer.open = false
  noteComposer.comment = ''
}

function clearSelTip() {
  if (noteComposer.open) closeNoteComposer()
}

// 点在气泡外面就收：任务书很长，用户可能直接去滚下一段。
function onDocMouseDown(event) {
  closeInsertMenus(event.target)
  if (!noteComposer.open) return
  if (event.target && event.target.closest && event.target.closest('.note-pop')) return
  closeNoteComposer()
}

function placeNoteComposer(rect, anchorId) {
  const margin = 12
  // 优先贴在选区下方；下方不够就翻到上方，两个方向都放不下时贴着底边。
  let x = rect ? rect.left + rect.width / 2 - 80 : (window.innerWidth - NOTE_POP_W) / 2
  x = Math.min(Math.max(margin, x), window.innerWidth - NOTE_POP_W - margin)
  let y = rect ? rect.bottom + 10 : window.innerHeight - NOTE_POP_H - 48
  let above = false
  if (rect && y + NOTE_POP_H > window.innerHeight - margin) {
    // 下面放不下就翻到选区上方，箭头方向跟着翻，不然会指着反方向。
    y = Math.max(margin, rect.top - NOTE_POP_H - 10)
    above = true
  }
  y = Math.min(Math.max(margin, y), window.innerHeight - NOTE_POP_H - margin)
  noteComposer.x = x
  noteComposer.y = y
  noteComposer.above = above
  noteComposer.anchorId = anchorId || ''
  noteComposer.anchorLabel = anchorLabelOf(anchorId)
}

function openComposer(text, rect, anchorId) {
  noteComposer.quote = text || ''
  noteComposer.comment = ''
  noteComposer.open = true
  placeNoteComposer(rect, anchorId)
  nextTick(() => {
    if (noteInput.value) noteInput.value.focus()
  })
}

function onPlanSelect() {
  const selection = window.getSelection()
  const root = planBody.value
  if (!root || !selection || selection.isCollapsed) {
    clearSelTip()
    return
  }
  const text = selection.toString().trim()
  if (text.length < 2) {
    clearSelTip()
    return
  }
  // 选区必须完全落在任务书正文里，别把页面别处的文字带进来。
  if (!root.contains(selection.anchorNode) || !root.contains(selection.focusNode)) {
    clearSelTip()
    return
  }
  // 顺着选区起点往上找最近的锚点，意见就知道自己挂在哪一步 / 哪一节。
  const node = selection.anchorNode
  const el = node && (node.nodeType === 3 ? node.parentElement : node)
  const host = el && el.closest ? el.closest('[data-plan-anchor]') : null
  const anchorId = host ? host.getAttribute('data-plan-anchor') : ''
  const rect = selection.getRangeAt(0).getBoundingClientRect()
  openComposer(text.slice(0, 400), rect, anchorId)
}

// 整体意见没有选区可依，从按钮位置往上方铺，避免挡住底部决策条。
function openNote(quote) {
  openComposer(quote || '', null, '')
}

function saveNote() {
  const comment = noteComposer.comment.trim()
  if (!comment) {
    ElMessage.warning('填写修改要求，再添加')
    return
  }
  const note = {
    id: ++noteSeq,
    quote: noteComposer.quote,
    comment,
    anchorId: noteComposer.anchorId,
    anchorLabel: noteComposer.anchorLabel
  }
  planNotes.value.push(note)
  closeNoteComposer()
  ElMessage.success('已添加意见')
  flashNoteId.value = note.id
  if (flashNoteTimer) clearTimeout(flashNoteTimer)
  flashNoteTimer = setTimeout(() => { flashNoteId.value = 0 }, 1200)
}

function removeNote(id) {
  planNotes.value = planNotes.value.filter(note => note.id !== id)
}

function adoptSuggestion() {
  if (!planSuggestion.value) return
  planTargetOverride.value = planSuggestion.value
  planTargetManual.value = false
  ElMessage.success(`这次会写到 ${planSuggestion.value}`)
}

function openPlanTargetPicker() {
  if (!config.workspace.trim()) {
    ElMessage.warning('请先选择工作区，再选择写入位置')
    return
  }
  planTargetError.value = ''
  planPicker.start = dirnameOf(planTarget.value)
  // 反斜杠先归一：这个文件名会进「新建」输入框，带 \ 会被组件判成非法名。
  planPicker.name = fileBaseName(String(planTarget.value || '').replace(/\\/g, '/')) || suggestedFileName.value
  planPicker.visible = true
}

// 和手填时代同一套规则：不能绝对路径、不能带 ..、不能有通配符。
// 选择器给的是工作区相对路径，正常不会命中；但后端可能原样带回，校验一次不亏。
function validatePlanTargetPath(next) {
  if (!next) return '路径不能为空'
  if (next.startsWith('/') || /^[a-zA-Z]:/.test(next) || next.split('/').includes('..')) {
    return '要填工作区内的相对路径，不能是绝对路径或带 ..'
  }
  if (/[*?[\]]/.test(next)) return '路径里不能有 * ? [ ]'
  return ''
}

function onPlanPathSelected({ path }) {
  const next = String(path || '').trim().replace(/\\/g, '/')
  const message = validatePlanTargetPath(next)
  if (message) {
    planTargetError.value = message
    return
  }
  // 选回 AI 原本给的位置，就把 override 清掉：否则「位置已手动修改」会一直挂着。
  planTargetOverride.value = next === String(planData.value?.target_path || '') ? '' : next
  planTargetManual.value = true
  planTargetError.value = ''
}

function notePayload() {
  return planNotes.value.map(({ quote, comment }) => ({ quote, comment }))
}

// ---- 规划：只出任务书，不写文件 ----
async function runPlan(replan) {
  if (actionEditBlocked()) return
  if (generating.value) return
  planPending.value = true
  planError.value = null
  genError.value = null
  if (!replan) {
    planState.value = null
    planNotes.value = []
  }
  startPolling(1000)
  try {
    const { data } = await api.planRecording({
      model: config.model,
      workspace_path: config.workspace.trim(),
      framework: config.framework,
      // 留空 = 让规划按项目约定选；用户手改过就用他改的那条，重新规划也不丢。
      target_path: (planTargetOverride.value || config.targetPath.trim()),
      title: config.title.trim() || 'recorded flow',
      python: (config.python || '').trim() || undefined,
      // 重新规划时把上一版和用户意见一起带上，规划 agent 才知道要改哪里。
      previous_plan: replan ? planData.value : undefined,
      feedback: replan ? notePayload() : []
    })
    planState.value = { result: data, sig: stepsSignature.value, at: Date.now() }
    // 新一版任务书自带路径，上一轮的手改作废，否则会拿旧 override 覆盖新结果。
    planTargetOverride.value = ''
    planTargetManual.value = false
    planTargetError.value = ''
    if (replan) {
      const count = planNotes.value.length
      planNotes.value = []
      ElMessage.success(count ? `已按你的 ${count} 条意见重新生成任务书` : '任务书已重新生成')
    } else {
      ElMessage.success('任务书已生成，确认后再执行')
    }
    await nextTick()
    // 生成完直接把任务书翻开：这里没有「先看摘要再点开」的必要，
    // 用户点的是「生成任务书」，产物就该立刻在眼前。
    openPlanSheet()
  } catch (error) {
    const status = error.response && error.response.status
    const details = (error.response && error.response.data && error.response.data.details) || []
    if (status === 409) {
      ElMessage.info('已有任务在进行，这里会同步显示进度')
      loadCurrent()
      return
    }
    if (details.includes('cancelled')) {
      // 取消是用户自己按的，不算失败：不写 planError，卡片回到「生成任务书」。
      // 浮层已经开着（从浮层里点的重试）就顺手关掉——里面没有内容可看了。
      ElMessage.info('已取消这次规划')
      if (planSheetOpen.value && !planData.value) closePlanSheet()
      return
    }
    planError.value = { message: errorText(error), details }
  } finally {
    planPending.value = false
    loadCurrent()
  }
}

// ---- 写入：只从任务书的「按此执行」进来 ----
// 取消当前规划 / 生成：后端 abort 会话并杀掉 serve，进度条随即落定。
// 兜底路径（会话已失效、退回一次性生成）收不到取消信号，如实告诉用户。
// 真正发请求。弹窗里已经就地确认过，面板那颗「取消」还要自己问一次。
async function doCancelEmit() {
  emitCancelling.value = true
  try {
    const { data } = await api.cancelRecordingEmit()
    if (data.cancelled) ElMessage.info('已请求停止，等当前这一步收尾')
    else ElMessage.info('这一轮走的是兜底路径，没法中途取消，请稍等它结束')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    emitCancelling.value = false
    emitModalConfirm.value = false
  }
}

async function cancelEmit() {
  // 停的是正在进行的一轮生成：中途打断会留下半成品文件，值得确认一次。
  // 规划不写文件，只是白等一次，措辞要分开说，否则用户会以为任务书也没了。
  const planning = emit.value.mode === 'plan'
  try {
    await ElMessageBox.confirm(
      planning
        ? '停止后这次规划会中断，当前这版任务书保留。'
        : '停止后这一轮生成会中断，已经写出的文件会保留。',
      planning ? '停止规划' : '停止生成',
      { confirmButtonText: '停止', cancelButtonText: '继续等待', type: 'warning' }
    )
  } catch {
    return
  }
  await doCancelEmit()
}

async function executePlan(overwrite) {
  if (actionEditBlocked()) return
  // 没有确认过的写入位置就不写：任务书的「按此执行」本身就是授权动作。
  if (!planData.value || !planTarget.value || planStale.value || generating.value) return
  // 待确认不再是「提醒一下再放行」：直接把那几步排队弹出来，选完或明确降级之后才能写。
  if (blockers.value.length) {
    if (!browserOpen.value) {
      // 浏览器已随「停止」关掉，没法重新框选。这时唯一出路是明确说「按录制时记的定位写」，
      // 否则这份录制会卡在「改不了也生成不了」——停止即结束的前提是这里能走通。
      const nos = blockers.value
      try {
        await ElMessageBox.confirm(
          `还有 ${nos.length} 步（第 ${nos.join('、')} 步）定位待确认。浏览器已关闭，没法重新框选；`
          + '按录制时记下的定位生成，生成后请回放确认。',
          '按录制时定位生成',
          { confirmButtonText: '按录制时定位生成', cancelButtonText: '取消', type: 'warning' })
      } catch {
        return
      }
      try {
        for (const no of nos) await api.degradeRecordingTarget(no)
        await loadCurrent()
      } catch (error) {
        ElMessage.error(errorText(error))
        return
      }
      // 降级之后重新走一遍：这时 blockers 已经清空，会直接进生成。
      return executePlan(overwrite)
    }
    ElMessage.warning(`还有 ${blockers.value.length} 步定位待确认，先选完再生成`)
    startLocReview()
    return
  }
  localPending.value = true
  // 一点执行就把进度弹窗打开：请求最慢要两三分钟，按钮转圈说明不了「现在在写还是在跑」。
  openEmitModal()
  // 点击到服务端任务起来之间有最多一次轮询的间隔，先把节奏提上来，进度条立刻有反应。
  startPolling(1000)
  genError.value = null
  genResult.value = null
  // 回放结果不在这里清：它验的是录制本身，生成不改录制，结论仍然成立。
  try {
    const { data } = await api.generateRecording({
      model: config.model,
      workspace_path: config.workspace.trim(),
      framework: config.framework,
      // 用户确认过的位置：可能来自规划，也可能是他在卡片上手改的。
      target_path: planTarget.value,
      title: config.title.trim() || 'recorded flow',
      python: (config.python || '').trim() || undefined,
      overwrite,
      plan: planData.value,
      // 用户在任务书上写的意见：不重新规划也要生效，直接带给写手。
      plan_feedback: notePayload()
    })
    genResult.value = data
    planNotes.value = []
    // 写完了：任务书这一版的任务也结束了，别让它继续盖在结果上（结果卡片在面板里）。
    closePlanSheet()
    // 降级要说出来：用户看到「重新读了项目」才知道这一轮不是复用上下文写的。
    const sessionInfo = data.session || {}
    if (sessionInfo.reused === false) {
      ElMessage.warning(`已写入 ${data.path}，但上一轮的阅读上下文已失效，本次重新读了项目`)
    } else if (data.outside && data.outside.length) {
      ElMessage.warning(`已写入 ${data.path}，另有 ${data.outside.length} 个文件被改动，可在结果里逐个还原`)
    } else {
      ElMessage.success(`已写入 ${data.path}`)
    }
  } catch (error) {
    const details = (error.response && error.response.data && error.response.data.details) || []
    const status = error.response && error.response.status
    if (details.includes('plan_stale')) {
      // 后端判定任务书与录制对不上：强制重新规划，别拿旧任务书硬写。
      if (planState.value) planState.value = { ...planState.value, stale: true }
      emitModal.open = false
      ElMessage.warning('录制步骤变过了，请重新规划任务书')
      return
    }
    if (details.includes('workspace_changed')) {
      // 换了工作区/框架：旧任务书里的写法是另一个仓库的，不能硬套。
      planState.value = null
      emitModal.open = false
      ElMessage.warning('工作区或框架变了，请重新生成任务书')
      return
    }
    if (details.includes('cancelled')) {
      emitModal.open = false
      ElMessage.info('已取消本次生成')
      return
    }
    const isConflict = status === 409 && details.some(d => String(d).startsWith('conflict:'))
    if (isConflict) {
      // 系统确认框的层级低于进度弹窗，不先收起来就会被整个盖住、点不到。
      emitModal.open = false
      try {
        await ElMessageBox.confirm(
          `目标文件 ${planTarget.value} 已存在。覆盖后可以在「生成记录」里撤销，恢复原内容。是否覆盖？`,
          '文件已存在',
          { confirmButtonText: '覆盖', cancelButtonText: '取消', type: 'warning' }
        )
      } catch {
        localPending.value = false
        return
      }
      localPending.value = false
      await executePlan(true)
      return
    }
    // 409 的另一半是「另一个窗口已经在生成」：那不是错误，跟着它的进度走就行。
    if (status === 409) {
      ElMessage.info('已有生成任务在进行，这里会同步显示进度')
      loadCurrent()
      return
    }
    genError.value = { message: errorText(error), details }
  } finally {
    localPending.value = false
    // 请求回来时服务端状态已经落定，立刻刷一次，别让按钮在这 1 秒里又变回可点。
    loadCurrent()
  }
}

// 导出生成包：家里生成、公司覆盖，不用一条条找脚本和 .autocase 下的附属文件。
async function exportGenerationPackage(result) {
  if (!result || !result.generation_id || exportingPackage.value) return
  exportingPackage.value = true
  try {
    const { data } = await api.exportRecordingGenerationPackage(result.generation_id)
    const title = String(result.title || result.path || '生成包').replace(/[\\/:*?"<>|\r\n\t]+/g, '_').slice(0, 60)
    saveBlob(data, `AutoCase-生成包-${title}-${dateStamp()}.zip`)
    ElMessage.success('生成包已导出：解压覆盖到目标工作区根目录即可')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    exportingPackage.value = false
  }
}

function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function dateStamp() {
  const now = new Date()
  const pad = value => String(value).padStart(2, '0')
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
}

// 越界改动不自动还原：模型确实可能需要写 helper，删掉不如让用户看一眼再决定。
async function revertOutside(paths) {
  const result = shownResult.value
  if (!result || !result.backup_id || !paths || !paths.length) return
  reverting.value = paths.length === 1 ? paths[0] : '__all__'
  try {
    const { data } = await api.revertRecordingBackup(
      result.backup_id, paths, config.workspace.trim())
    const done = new Set((data.reverted || []).map(row => row.path))
    // 两个来源都要改：本地这份是优先显示源，服务端那份不改的话，轮询一秒后又冒出来。
    for (const holder of [genResult.value, emit.value.result]) {
      if (holder && holder.outside) holder.outside = holder.outside.filter(p => !done.has(p))
    }
    const failed = data.failed || []
    const skipped = data.skipped || []
    if (failed.length) {
      ElMessage.error(`有 ${failed.length} 个文件没还原成功：${failed[0].reason || '未知原因'}`)
    } else if (skipped.length) {
      ElMessage.warning(`已还原 ${done.size} 个；${skipped.length} 个没有原始内容可还原`)
    } else {
      ElMessage.success(`已还原 ${done.size} 个文件`)
    }
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    reverting.value = ''
  }
}

// 回放用的候选必须和「要生成的那个框架」一致：生成时选 RF，回放就得用 rf_* 候选，
// 否则「校验通过」只能证明 Playwright 那套定位没坏，说明不了生成的脚本。
// 这里不再读生成结果：回放验的是录制本身，没有产物也该能跑。
const replayFramework = computed(() => config.framework)

// 暂停时也能跑：暂停期间不再收新步骤，IR 是稳定的，正是「先验一段再接着录」的时机。
// 录制中（没暂停）不放开——步骤一边录一边变，结论和界面上的步骤对不上。
const canReplay = computed(() => isStopped.value || (isRecording.value && paused.value))

const replayTitle = computed(() => {
  const result = replayResult.value
  if (!result) return ''
  if (result.ok) return `回放校验通过 · ${result.done}/${result.total} 步走通`
  if (result.failed_no) return `回放校验未通过 · 第 ${result.failed_no} 步（${result.failed_type || '?'}）`
  return '回放校验未执行'
})

// 回放之后步骤又变了（接着录、删步骤、改顺序）：结论只覆盖当时跑的那几步，
// 别让它看起来仍然代表整段录制。用步骤号快照判断，比数字数可靠。
const replayNos = ref('')
const replayStale = computed(() => (
  !!replayResult.value && replayNos.value !== steps.value.map((s) => s.no).join(',')
))
const replayExtra = computed(() => {
  const total = (replayResult.value && replayResult.value.total) || 0
  return steps.value.length > total ? steps.value.length - total : 0
})

// 回放要起浏览器把录制重跑一遍，步骤多时十几秒，必须给进度反馈。
// 注意：界面上的「快速校验」按钮已下线（见 rail-foot 的注释），这个函数目前没有
// 调用方。后端接口保留着，恢复入口时直接把按钮那行放出来即可，不用改这里。
async function runReplay() {
  if (replaying.value) return
  replaying.value = true
  replayResult.value = null
  replayOpen.value = false
  // 记下「跑的到底是哪几步」，回来后一比对就知道期间有没有又录了新的。
  replayNos.value = steps.value.map((s) => s.no).join(',')
  try {
    const { data } = await api.replayRecording({ framework: replayFramework.value })
    replayResult.value = data
    // 通过只关心结论，折叠；失败要直接看到是哪一步、什么错，展开。
    replayOpen.value = !data.ok
    if (data.ok) ElMessage.success(`回放校验通过：${data.done} 步全部走通`)
    else ElMessage.warning(`回放校验未通过：第 ${data.failed_no} 步`)
  } catch (error) {
    replayResult.value = {
      ok: false, done: 0, total: steps.value.length, steps: [],
      error: errorText(error), failed_no: null
    }
    replayOpen.value = true
  } finally {
    replaying.value = false
  }
}

function detailText(item) {
  const text = String(item)
  if (text.startsWith('ambiguous:')) return `第 ${text.split(':')[1]} 步定位待确认`
  if (text.startsWith('missing:')) return `第 ${text.split(':')[1]} 步：页面上已找不到目标元素`
  if (text.startsWith('conflict:')) return `目标文件已存在：${text.slice('conflict:'.length)}`
  return text
}

function errorText(error) {
  if (error && error.response && error.response.data && error.response.data.error) return error.response.data.error
  return (error && error.message) || '操作失败'
}

// ---- AI 执行用例（最小试跑）----
// 只把选中的用例、起始地址和模型交给后端；后端让 OpenCode 用原生 Playwright
// 浏览器工具去操作真实页面，这里轮询并展示工具调用时间线和最终结论。
const AIOP_TOOL_LABELS = {
  browser_navigate: '打开页面',
  browser_navigate_back: '后退',
  browser_snapshot: '读取页面',
  browser_click: '点击',
  browser_type: '输入',
  browser_select_option: '选择',
  browser_press_key: '按键',
  browser_hover: '悬停',
  browser_wait_for: '等待',
  browser_take_screenshot: '截图',
  browser_handle_dialog: '处理弹窗',
  browser_evaluate: '执行脚本',
  browser_console_messages: '读取控制台',
  browser_network_requests: '读取网络请求',
  browser_file_upload: '上传文件',
  browser_close: '关闭页面',
}
const aiOp = reactive({
  visible: false,
  mode: 'pick', // pick = 选择已有用例，custom = 手动编写步骤
  cases: [],
  loadingCases: false,
  casesError: '',
  caseId: '',
  custom: {
    title: '',
    preconditions: '',
    steps: '',
    expected: '',
  },
  baseUrl: '',
  starting: false,
  cancelling: false,
  run: null,
  runId: '',
  runOnly: false, // 点开始执行后只展示 AI 操作过程，不再把用例表单顶在上面
  error: '',
  edit: {
    active: false,
    saving: false,
    error: '',
    title: '',
    preconditions: '',
    steps: '',
    expected: '',
  },
  save: {
    visible: false,
    projects: [],
    sprints: [],
    loading: false,
    loadingSprints: false,
    project: '',
    sprint: '',
    module: '',
    saving: false,
    error: '',
  },
})
let aiOpTimer = null

function stripAiOpLabel(value) {
  return String(value || '').trim()
    .replace(/^(?:前置条件|预期结果|预期|步骤\d*|步骤)[：:]\s*/, '')
    .replace(/^\d+\s*[.、)）]\s*/, '')
    .trim()
}

function parseAiOpSteps(raw) {
  if (!raw) return []
  let items = []
  if (Array.isArray(raw)) {
    items = raw
  } else {
    const text = String(raw).trim()
    if (text.startsWith('[')) {
      try {
        const parsed = JSON.parse(text)
        if (Array.isArray(parsed)) items = parsed
      } catch {
        // 不是合法 JSON 就按普通多行文本处理。
      }
    }
    if (!items.length) items = text.split('\n')
  }
  return items.map(stripAiOpLabel).filter(Boolean)
}

function aiOpCaseLabel(item) {
  const title = item && item.title ? item.title : '未命名用例'
  return item && item.module ? `${title} · ${item.module}` : title
}

const aiOpSelectedCase = computed(
  () => aiOp.cases.find(item => item.id === aiOp.caseId) || null
)
const aiOpCaseSteps = computed(() => parseAiOpSteps(aiOpSelectedCase.value?.steps))
const aiOpCasePre = computed(() => {
  const raw = aiOpSelectedCase.value?.preconditions || ''
  return raw.split('\n').map(stripAiOpLabel).filter(Boolean).join('；')
})
const aiOpCaseExpected = computed(() => {
  const raw = aiOpSelectedCase.value?.expected || ''
  return raw.split('\n').map(stripAiOpLabel).filter(Boolean).join('；')
})
const aiOpRunning = computed(
  () => ['starting', 'running'].includes(aiOp.run && aiOp.run.status)
)
const aiOpResult = computed(() => {
  const result = aiOp.run && aiOp.run.result
  return result && typeof result === 'object' ? result : null
})
const aiOpResultSteps = computed(
  () => (Array.isArray(aiOpResult.value && aiOpResult.value.steps) ? aiOpResult.value.steps : [])
)
const aiOpEvents = computed(
  () => (aiOp.run && Array.isArray(aiOp.run.events) ? aiOp.run.events : [])
)
const aiOpCustomSteps = computed(() => parseAiOpSteps(aiOp.custom.steps))
const aiOpCustomReady = computed(() => (
  !!String(aiOp.custom.title || '').trim() && aiOpCustomSteps.value.length > 0
))
const aiOpCanSave = computed(() => aiOpCustomReady.value)
const aiOpCanStart = computed(() => (
  (aiOp.mode === 'custom' ? aiOpCustomReady.value : !!aiOp.caseId)
  && !aiOp.edit.active
  && !!String(aiOp.baseUrl || '').trim()
  && !!String(config.model || '').trim()
  && !aiOp.starting
  && !aiOpRunning.value
))
const aiOpStatusText = computed(() => {
  const status = aiOp.run && aiOp.run.status
  if (status === 'starting') return '正在启动浏览器…'
  if (status === 'running') return 'AI 正在操作页面…'
  if (status === 'done') return aiOpResult.value ? '执行完成' : '模型已结束（未返回结构化结论）'
  if (status === 'failed') return '执行失败'
  if (status === 'cancelled') return '已取消'
  return '等待开始'
})
const aiOpStatusTone = computed(() => {
  const status = aiOp.run && aiOp.run.status
  if (status === 'starting' || status === 'running') return 'is-run'
  if (status === 'failed') return 'is-bad'
  if (status === 'cancelled') return 'is-muted'
  if (status === 'done') {
    if (!aiOpResult.value) return 'is-muted'
    return aiOpResult.value.ok ? 'is-ok' : 'is-bad'
  }
  return 'is-muted'
})

function resetAiOpCaseEdit() {
  aiOp.edit.active = false
  aiOp.edit.saving = false
  aiOp.edit.error = ''
  aiOp.edit.title = ''
  aiOp.edit.preconditions = ''
  aiOp.edit.steps = ''
  aiOp.edit.expected = ''
}

function startAiOpCaseEdit() {
  const item = aiOpSelectedCase.value
  if (!item || aiOpRunning.value) return
  aiOp.edit.title = String(item.title || '')
  aiOp.edit.preconditions = String(item.preconditions || '')
  aiOp.edit.steps = parseAiOpSteps(item.steps).join('\n')
  aiOp.edit.expected = String(item.expected || '')
  aiOp.edit.error = ''
  aiOp.edit.active = true
}

function cancelAiOpCaseEdit() {
  if (aiOp.edit.saving) return
  resetAiOpCaseEdit()
}

async function saveAiOpCaseEdit() {
  const item = aiOpSelectedCase.value
  if (!item || aiOp.edit.saving) return
  const title = String(aiOp.edit.title || '').trim()
  const steps = parseAiOpSteps(aiOp.edit.steps)
  if (!title) {
    aiOp.edit.error = '请填写用例标题'
    return
  }
  if (!steps.length) {
    aiOp.edit.error = '请填写测试步骤'
    return
  }
  aiOp.edit.saving = true
  aiOp.edit.error = ''
  try {
    const { data } = await api.updateTestcase(item.id, {
      title,
      preconditions: String(aiOp.edit.preconditions || '').trim(),
      steps: JSON.stringify(steps),
      expected: String(aiOp.edit.expected || '').trim(),
    })
    const updated = data && data.testcase
    if (updated) {
      const index = aiOp.cases.findIndex(entry => entry.id === updated.id)
      if (index >= 0) aiOp.cases.splice(index, 1, updated)
      else aiOp.cases = [updated, ...aiOp.cases]
    }
    resetAiOpCaseEdit()
    ElMessage.success('用例已更新')
  } catch (error) {
    aiOp.edit.error = errorText(error) || '保存失败'
  } finally {
    aiOp.edit.saving = false
  }
}

watch(() => aiOp.caseId, () => {
  if (aiOp.edit.active && !aiOp.edit.saving) resetAiOpCaseEdit()
})
watch(() => aiOp.mode, () => {
  if (aiOp.edit.active && !aiOp.edit.saving) resetAiOpCaseEdit()
})

function aiOpToolLabel(tool) {
  return AIOP_TOOL_LABELS[tool] || tool || '浏览器操作'
}

function aiOpStepStatus(status) {
  if (status === 'passed') return '通过'
  if (status === 'failed') return '失败'
  if (status === 'skipped') return '跳过'
  return status || '未知'
}

async function openAiOperator() {
  aiOp.visible = true
  aiOp.error = ''
  // 任务还在跑就只展示 AI 操作；已结束的话重新打开回到表单，方便换一条用例。
  aiOp.runOnly = aiOpRunning.value
  if (!String(aiOp.baseUrl || '').trim()) aiOp.baseUrl = String(config.baseUrl || '').trim()
  if (!aiOp.cases.length && !aiOp.loadingCases) await loadAiOpCases()
  if (aiOp.runId && aiOpRunning.value) startAiOpPolling()
}

async function loadAiOpCases() {
  aiOp.loadingCases = true
  aiOp.casesError = ''
  try {
    const { data } = await api.getTestcases({})
    aiOp.cases = (data && data.testcases) || []
  } catch (error) {
    aiOp.casesError = errorText(error) || '加载用例失败'
  } finally {
    aiOp.loadingCases = false
  }
}

function stopAiOpPolling() {
  if (aiOpTimer) {
    clearInterval(aiOpTimer)
    aiOpTimer = null
  }
}

function startAiOpPolling() {
  stopAiOpPolling()
  if (!aiOp.runId) return
  aiOpTimer = setInterval(pollAiOp, 1000)
}

async function pollAiOp() {
  if (!aiOp.runId) {
    stopAiOpPolling()
    return
  }
  try {
    const { data } = await api.getAiCaseOperator(aiOp.runId)
    aiOp.run = data
    if (!['starting', 'running'].includes(data.status)) stopAiOpPolling()
  } catch (error) {
    // 任务已过期就从轮询里退出；网络抖动留给下一次轮询重试。
    if (error && error.response && error.response.status === 404) {
      stopAiOpPolling()
      aiOp.error = errorText(error)
    }
  }
}

async function startAiOp() {
  if (!aiOpCanStart.value) return
  aiOp.error = ''
  aiOp.starting = true
  try {
    const payload = {
      base_url: String(aiOp.baseUrl || '').trim(),
      model: String(config.model || '').trim(),
      theme: appTheme.value,
      palette: appPalette.value,
    }
    if (aiOp.mode === 'custom') {
      payload.case = {
        title: String(aiOp.custom.title || '').trim(),
        preconditions: String(aiOp.custom.preconditions || '').trim(),
        steps: aiOpCustomSteps.value,
        expected: String(aiOp.custom.expected || '').trim(),
      }
    } else {
      payload.case_id = aiOp.caseId
    }
    const { data } = await api.startAiCaseOperator(payload)
    aiOp.run = data
    aiOp.runId = data.id
    aiOp.cancelling = false
    aiOp.runOnly = true
    startAiOpPolling()
  } catch (error) {
    aiOp.error = errorText(error)
  } finally {
    aiOp.starting = false
  }
}

async function openAiOpSave() {
  if (!aiOpCanSave.value) return
  aiOp.save.error = ''
  aiOp.save.visible = true
  if (!aiOp.save.projects.length && !aiOp.save.loading) await loadAiOpSaveProjects()
  if (aiOp.save.project) {
    const existing = aiOp.save.projects.find(item => item.id === aiOp.save.project)
    if (existing) await loadAiOpSaveSprints(existing.id)
    else {
      aiOp.save.project = ''
      aiOp.save.sprint = ''
      aiOp.save.sprints = []
    }
  }
}

async function loadAiOpSaveProjects() {
  aiOp.save.loading = true
  aiOp.save.error = ''
  try {
    const { data } = await api.getProjects()
    aiOp.save.projects = data.projects || []
  } catch (error) {
    aiOp.save.error = errorText(error) || '加载项目失败'
  } finally {
    aiOp.save.loading = false
  }
}

async function loadAiOpSaveSprints(projectId) {
  if (!projectId) {
    aiOp.save.sprints = []
    return
  }
  aiOp.save.loadingSprints = true
  try {
    const { data } = await api.getSprints({ project_id: projectId })
    aiOp.save.sprints = data.sprints || []
  } catch {
    aiOp.save.sprints = []
  } finally {
    aiOp.save.loadingSprints = false
  }
}

async function onAiOpSaveProjectChange(value) {
  const raw = String(value || '').trim()
  const existing = aiOp.save.projects.find(item => item.id === raw)
    || aiOp.save.projects.find(item => item.name === raw)
  if (existing) {
    aiOp.save.project = existing.id
    aiOp.save.sprint = ''
    await loadAiOpSaveSprints(existing.id)
  } else {
    // 用户输入的是新项目名称：等保存时再创建，先把旧项目的迭代清掉。
    aiOp.save.sprints = []
    aiOp.save.sprint = ''
  }
}

async function resolveAiOpSaveProject(raw) {
  const existing = aiOp.save.projects.find(item => item.id === raw)
    || aiOp.save.projects.find(item => item.name === raw)
  if (existing) return existing
  try {
    const { data } = await api.createProject({ name: raw, description: '' })
    const project = data.project
    aiOp.save.projects = [project, ...aiOp.save.projects]
    aiOp.save.project = project.id
    return project
  } catch (error) {
    if (error && error.response && error.response.status === 409) {
      await loadAiOpSaveProjects()
      const found = aiOp.save.projects.find(item => item.name === raw)
      if (found) return found
    }
    throw error
  }
}

async function resolveAiOpSaveSprint(projectId, raw) {
  const existing = aiOp.save.sprints.find(item => item.id === raw)
    || aiOp.save.sprints.find(item => item.name === raw)
  if (existing) return existing
  const { data } = await api.createSprint({ project_id: projectId, name: raw })
  const sprint = data.sprint
  aiOp.save.sprints = [sprint, ...aiOp.save.sprints.filter(item => item.id !== sprint.id)]
  aiOp.save.sprint = sprint.id
  return sprint
}

async function saveAiOpCase() {
  if (aiOp.save.saving) return
  const title = String(aiOp.custom.title || '').trim()
  const steps = aiOpCustomSteps.value
  const projectRaw = String(aiOp.save.project || '').trim()
  const sprintRaw = String(aiOp.save.sprint || '').trim()
  if (!title) { aiOp.save.error = '请填写用例标题'; return }
  if (!steps.length) { aiOp.save.error = '请填写测试步骤'; return }
  if (!projectRaw) { aiOp.save.error = '请选择或新建项目'; return }
  if (!sprintRaw) { aiOp.save.error = '请选择或新建迭代'; return }
  aiOp.save.saving = true
  aiOp.save.error = ''
  try {
    const project = await resolveAiOpSaveProject(projectRaw)
    const sprint = await resolveAiOpSaveSprint(project.id, sprintRaw)
    const { data } = await api.createTestcase({
      project_id: project.id,
      sprint_id: sprint.id,
      module: String(aiOp.save.module || '').trim(),
      title,
      preconditions: String(aiOp.custom.preconditions || '').trim(),
      steps,
      expected: String(aiOp.custom.expected || '').trim(),
    })
    const saved = data && data.testcase
    if (saved) {
      aiOp.cases = [saved, ...aiOp.cases.filter(item => item.id !== saved.id)]
    }
    aiOp.save.visible = false
    ElMessage.success(`已保存为用例：${title}`)
  } catch (error) {
    aiOp.save.error = errorText(error) || '保存失败'
  } finally {
    aiOp.save.saving = false
  }
}

async function cancelAiOp() {
  if (!aiOp.runId || aiOp.cancelling) return
  aiOp.cancelling = true
  try {
    const { data } = await api.cancelAiCaseOperator(aiOp.runId)
    aiOp.run = data
  } catch (error) {
    aiOp.error = errorText(error)
  } finally {
    aiOp.cancelling = false
  }
}

function onAiOpClosed() {
  // 关闭弹窗只暂停界面轮询；后台任务继续跑，重新打开会接着显示。
  stopAiOpPolling()
  aiOp.save.visible = false
  if (!aiOp.edit.saving) resetAiOpCaseEdit()
}

// ---- 生命周期 ----
// 窗口变窄（多屏切换、退出全屏）时收一下面板，别把被测页面挤没。
function clampPanelWidth() {
  if (!embedMode.value) return
  const room = Math.max(340, Math.min(900, window.innerWidth - 900))
  if (panelWidth.value > room) panelWidth.value = room
}

onMounted(async () => {
  loadCurrent()
  // 配置要在 loadCurrent 之后、工作区检测之前补：检测会按工作区回填框架，
  // 顺序反了会把存档里的框架覆盖掉。
  await applyLoadedDraft()
  clampPanelWidth()
  nextTick(initSortable)
  // 进度条只在生成中需要动：250ms 一跳够顺，平时空转不做事。
  tickTimer = setInterval(() => {
    if (emitRunning.value) nowTick.value = Date.now() / 1000
  }, 250)
  window.addEventListener('resize', clampPanelWidth)
  // 多选态按 Esc 退出：框选到一半想放弃时，不必再去够工具栏那颗按钮。
  window.addEventListener('keydown', onSelectKeydown)
  // 捕获阶段：焦点在输入框里也要能暂停，不能被输入框先吃掉。
  window.addEventListener('keydown', onPauseHotkey, true)
  document.addEventListener('mousedown', onDocMouseDown, true)
  try {
    const { data } = await api.getAutomationModels()
    modelOptions.value = data.models || []
    // 后端给的 default 是设置页里的全局默认；没有就直接用列表里第一个非内置模型，
    // 绝不回落到 `opencode models` 的第一行（那个永远是 opencode/big-pickle）。
    applyDefaultModel(data.default)
  } catch {
    modelOptions.value = []
  }
  if (config.workspace) detectWorkspace()
  loadMemory(true)
})

// 页面被 keep-alive 缓存：回到页面时刷新会话状态，离开时停止轮询。
onActivated(() => {
  pollEnabled = true
  loadCurrent()
})
onDeactivated(() => {
  pollEnabled = false
  stopPolling()
  stopEventStream()
  // 页面被缓存时浮层要收起来：body 上的滚动锁是全局的，留着会把整站锁死。
  closePlanSheet()
})
onUnmounted(() => {
  stopPolling()
  stopEventStream()
  stopAiOpPolling()
  clearTimeout(stopDialogTimer)
  clearTimeout(memoryTimer)
  clearInterval(tickTimer)
  window.removeEventListener('resize', clampPanelWidth)
  window.removeEventListener('keydown', onSelectKeydown)
  window.removeEventListener('keydown', onPauseHotkey, true)
  window.removeEventListener('keydown', onSheetKeydown, true)
  document.removeEventListener('mousedown', onDocMouseDown, true)
  // 浮层开着就切走页面：body 的 overflow 是全局的，不还回去整站都滚不动。
  if (planSheetOpen.value) document.body.style.overflow = sheetBodyOverflow || ''
  clearTimeout(flashTimer)
  if (sortable) {
    sortable.destroy()
    sortable = null
  }
  // 页面里的框是浮层，不清掉会一直留在被测页面上。
  if (peek.value.no) api.clearRecordingHighlight().catch(() => {})
  // 弹窗还开着就切走页面：不还原的话，这扇窗口会一直停在被放大过的宽度上。
  restoreLocPanel()
})

// 展开的那条步骤被删掉、或者列表整体换掉时，把浮层一并收掉：
// 面板会跟着 v-if 消失，但页面上的框不会自己不见。
watch(steps, (list) => {
  if (peek.value.no && !list.some(s => s.no === peek.value.no)) closePeek()
})
</script>

<style scoped>
.recording-page { max-width:1440px; margin:0 auto; }

/* 按钮的基础规范见 styles/buttons.css（本页根元素挂了 ui-buttons 类）；
   下面只放本页特有的按钮形态。 */

/* 卡片头两侧的轻量按钮（面板模式的「并排 / 配置」） */
.is-panel .panel-head :deep(.el-button.is-text) { height: 26px; padding: 0 8px; font-size: 12.5px; }

/* ===== 收起态：整扇窗口被挪到屏幕右缘外，只剩最左边那一块 =====
   窗口缩不到 36px（Chromium 最小 514 CSS 宽），露出的是「窗口被裁剩的左边一条」，
   这条里只放把手。宽度必须和后端 PANEL_PEEK_CSS（36 CSS）一致，否则会露出半截正常界面。
   样式直接复用嵌入模式收起后那条窄栏（.embed-rail），两种收起态看起来才是同一个东西。 */
.recording-page.is-handle { max-width:none; padding:0; background:var(--bg-card); }
.recording-page.is-handle > *:not(.panel-handle) { display:none !important; }
.recording-page.is-handle .panel-handle {
  position:fixed; left:0; top:0; bottom:0; width:36px; height:auto;
}

/* ===== 嵌入模式：单窗口，左边被测系统、右边可收起的编排面板 ===== */
.recording-page.is-embed {
  max-width:none; padding:0; height:100vh; display:flex; flex-direction:row;
  background:var(--bg-sunken); overflow:hidden;
}
.embed-frame { flex:1; min-width:0; height:100vh; border:0; background:var(--bg-card); display:block; }
.is-embed .page-col { flex:none; height:100vh; overflow:hidden; background:var(--bg-sunken); border-left:1px solid var(--line-soft);
  /* 「收起 / 展开」时面板宽度平滑过渡，iframe 跟着一起伸缩；拖动分栏时必须关掉，否则手感发飘 */
  transition:width .26s cubic-bezier(.4,0,.2,1); }
.is-embed.is-resizing .page-col { transition:none; }
.is-embed .page-col.is-panel { display:flex; flex-direction:column; gap:10px; padding:10px 12px 12px; box-sizing:border-box; }
/* 拖拽手柄要 position: relative，否则 z-index 不生效、会被 iframe 盖住点不到 */
.embed-resizer { flex:none; position:relative; width:6px; margin-left:-4px; z-index:6; cursor:col-resize; }
.embed-resizer::after { content:''; position:absolute; inset:0 2px; border-radius:2px; background:transparent; transition:background .15s ease; }
.embed-resizer:hover::after { background:var(--accent-soft); }
/* 拖动期间让 iframe 不参与命中测试，避免 pointermove 被 iframe 吃掉 */
.is-embed.is-resizing .embed-frame { pointer-events:none; }
.is-embed.is-resizing .embed-resizer { cursor:col-resize; }
.embed-rail {
  flex:none; width:36px; height:100vh; border:0; border-left:1px solid var(--line-soft); background:var(--bg-card);
  display:flex; flex-direction:column; align-items:center; gap:12px; padding:14px 0; cursor:pointer; color:var(--muted);
}
.embed-rail:hover { background:var(--bg-card); color:var(--accent); }
.rail-caret { font-size:16px; line-height:1; }
.rail-count { font-size:11.5px; font-weight:700; font-variant-numeric:tabular-nums; color:var(--muted); }
.rail-dot { width:7px; height:7px; border-radius:50%; background:var(--bg-active); margin-top:auto; }
.rail-dot.live { background:var(--ok); box-shadow:0 0 0 3px rgba(52,199,89,.18); }
.panel-collapse { border:0; background:transparent; color:var(--muted); cursor:pointer; padding:2px 4px; border-radius:6px; line-height:1; }
.panel-collapse:hover { background:var(--bg-sunken); color:var(--accent); }
.collapse-arrow { font-size:16px; }

/* 面板模式：录制时并排的右侧编排栏 =====
   只有一列，步骤列表吃掉剩余高度；配置默认收起，靠顶部「配置」按钮展开。 */
.recording-page.is-panel {
  max-width:none; height:100vh; padding:10px 12px 12px; display:flex; flex-direction:column; gap:10px;
  box-sizing:border-box;
}
/* nowrap 是硬约束：头部一旦允许换行，窄面板下「录制中」会被压成 20px 宽、一个字一行。 */
.panel-head { flex:none; display:flex; align-items:center; gap:7px; padding:6px 9px; border:1px solid var(--line-soft); border-radius:10px; background:var(--bg-card); box-shadow:0 1px 2px rgba(16,24,40,.05); flex-wrap:nowrap; overflow:hidden; }
/* 头部图标按钮：24px 高，和下面那行工具同高，看起来是一套控件 */
.panel-icon { width:26px; height:24px; flex:none; display:flex; align-items:center; justify-content:center; border:1px solid var(--line-soft); background:var(--bg-card); color:var(--ink-2); border-radius:6px; cursor:pointer; padding:0; }
.panel-icon:hover:not(:disabled) { border-color:var(--accent); color:var(--accent); }
.panel-icon.is-on { border-color:var(--warn); color:var(--warn); background:var(--warn-soft); }
.panel-icon.is-stop { border-color:var(--danger-line, #f3c4c4); }
.panel-icon.is-stop:hover:not(:disabled) { border-color:var(--danger, #d64545); }
.panel-icon:disabled { opacity:.45; cursor:default; }
.panel-icon :deep(.el-icon) { font-size:14px; }
.panel-more { display:flex; flex-direction:column; gap:2px; align-items:center; }
.panel-more i { display:block; width:2.5px; height:2.5px; border-radius:50%; background:currentColor; }
/* 工具行：4 格均分、一行 26px。六个文字按钮排两行会白吃 30px，而等待/封装都不高频。 */
.panel-tools { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:5px; flex:1 1 100%; min-width:0; }
.panel-tools :deep(.el-dropdown) { display:block; width:100%; }
.panel-tool { width:100%; height:26px; padding:0 6px; border:1px solid var(--line-soft); background:var(--bg-card); color:var(--ink-2); border-radius:6px; font-size:12px; cursor:pointer; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.panel-tool:hover:not(:disabled) { border-color:var(--accent); color:var(--accent); }
.panel-tool:disabled { opacity:.45; cursor:default; }
.panel-dot { width:8px; height:8px; border-radius:50%; background:var(--bg-active); flex:none; }
.panel-dot.is-live { background:var(--ok); box-shadow:0 0 0 3px rgba(52,199,89,.18); animation:panel-pulse 1.8s ease-in-out infinite; }
.panel-dot.is-paused { background:var(--warn); box-shadow:0 0 0 3px rgba(255,159,10,.2); }
@keyframes panel-pulse { 0%,100% { opacity:1; } 50% { opacity:.45; } }
.panel-title { font-size:13px; font-weight:700; color:var(--ink); flex:none; white-space:nowrap; max-width:112px; overflow:hidden; text-overflow:ellipsis; }
.panel-count { font-size:11.5px; color:var(--muted); background:var(--bg-sunken); border-radius:999px; padding:1px 8px; flex:none; white-space:nowrap; }
/* 待确认：比步数更该抢眼——它决定「现在能不能生成」，用警示色而不是灰底 */
.panel-pending { font-size:11.5px; color:var(--danger, #a32d2d); background:rgba(226,75,74,.1); border:1px solid rgba(226,75,74,.25); border-radius:999px; padding:1px 8px; white-space:nowrap; min-width:0; overflow:hidden; text-overflow:ellipsis; }
/* 标题条上的快捷操作：只做「现在对浏览器做什么」，低频操作仍在下面那排工具栏 */
.panel-quick { border:1px solid var(--line-soft); background:var(--bg-card); color:var(--ink); font-size:12px; padding:2px 9px; border-radius:6px; cursor:pointer; line-height:18px; white-space:nowrap; }
.panel-quick:hover:not(:disabled) { border-color:var(--accent); color:var(--accent); }
.panel-quick:disabled { opacity:.45; cursor:default; }
.panel-quick.is-on { border-color:var(--warn); color:var(--warn); background:rgba(255,159,10,.08); }
.panel-quick.is-stop { border-color:rgba(226,75,74,.45); color:#a32d2d; }
.panel-quick.is-stop:hover:not(:disabled) { background:rgba(226,75,74,.08); border-color:#e24b4a; color:#a32d2d; }
.panel-actions { margin-left:auto; display:flex; gap:4px; align-items:center; flex:none; }
.panel-actions :deep(.el-dropdown) { display:flex; }
/* 独立面板窗口（被测系统禁止 iframe 时的 split 布局）里，page-col 必须是这一列的
   弹性容器：以前它保持块级、内容高度自适应，下面几层 flex:1 / min-height:0 全都无处可依，
   步骤多起来整列被撑出 100vh，再被 #app.is-panel-mode .el-main 的 overflow:hidden 裁掉
   —— 表现就是「步骤列表滚不动」。嵌入模式有自己的 .page-col 规则，不受影响。 */
.recording-page.is-panel .page-col { flex:1; min-height:0; display:flex; flex-direction:column; }
.is-panel .recording-body, .is-embed .page-col .recording-body { display:flex; flex-direction:column; gap:10px; flex:1; min-height:0; }
.is-panel .main-layout { display:flex; flex-direction:column; gap:10px; flex:1; min-height:0; }
.is-panel .panel-card { margin-bottom:0; border-radius:10px; }
.is-panel .panel-card :deep(.el-card__header) { padding:10px 14px; }
.is-panel .panel-card :deep(.el-card__body) { padding:12px; }
.is-panel .steps-card { flex:1; min-height:0; display:flex; flex-direction:column; }
/* 整个卡片内容区作为唯一的滚动容器：列表和草稿一起滚，工具栏吸顶。
   之前列表自己滚、草稿另算，窄栏里草稿会被卡片裁掉。 */
.is-panel .steps-card :deep(.el-card__body) { flex:1; min-height:0; display:flex; flex-direction:column; overflow-y:auto; }
.is-panel .side-rail { flex:none; border-radius:10px; }
/* 面板里的「准备与生成」压成一行：状态在左、两颗按钮在右。
   原来是标题 + 状态行 + 回放说明 + 全宽主按钮 + 脚注，占掉 260px；
   步骤区只剩一两行可看（用户实测反馈）。 */
.rail-head.is-line { padding:8px 10px; border-bottom:0; }
.rail-line-state {
  display:flex; align-items:center; gap:6px; min-width:0;
  font-size:12px; color:var(--ink-2); white-space:nowrap;
}
.rail-line-state b { font-weight:600; color:var(--ink); font-variant-numeric:tabular-nums; }
.rail-line-warn { font-size:11px; color:var(--warn); }
.rail-line-acts { display:flex; align-items:center; gap:6px; flex:none; }
.rail-line-acts :deep(.el-button) { padding:5px 10px; font-size:12px; }
/* 检查项收成一行：默认只说最要紧的一条，点开才铺开 4–6 行。 */
.rail-check-line { padding:0; }
.rail-check-toggle {
  display:flex; align-items:center; gap:6px; width:100%; padding:6px 8px;
  border:1px solid var(--line-soft); border-radius:8px; background:var(--bg-sunken);
  font-size:11.5px; color:var(--ink-2); cursor:pointer; text-align:left;
}
.rail-check-toggle:hover { background:var(--bg-hover); }
.rail-check-text { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.rail-check-act { flex:none; color:var(--muted); }
.is-panel .side-rail.is-line .rail-scroll { padding:0 10px 10px; }
.is-panel .rail-head { padding:10px 14px; }
.is-panel .rail-scroll { padding:12px; }
.is-panel .rail-foot { padding:10px 12px 12px; }
.is-panel .timeline { flex:none; overflow:visible; margin-top:12px; padding-right:2px; }
/* 顶栏已经有状态和步数，卡片头里的重复信息收起来 */
.is-panel .steps-card .state-pill { display:none; }
/* 工具栏在窄栏里收小一号，尽量一行放完；滚动时吸顶 */
.is-panel .toolbar {
  flex-wrap:wrap; gap:6px; position:sticky; top:-12px; z-index:2;
  background:var(--bg-card); padding:12px 0 8px; margin:-12px 0 0;
}
.is-panel .toolbar :deep(.el-button) { padding:6px 10px; font-size:12.5px; height:30px; }
.is-panel .config-card :deep(.el-card__body) { padding:14px; }
/* 面板/嵌入模式只有 600px 宽，配置改回单列 */

/* 页头：与「自动化脚本」页保持一致 */
/* 页头收一档：小字从蓝色大写标签改成灰色注脚，标题靠字重而不是字号抢视线 */
.page-header { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; margin-bottom:20px; }
.eyebrow { color:var(--muted); font-size:10.5px; font-weight:600; letter-spacing:.09em; margin-bottom:6px; text-transform:uppercase; }
h1 { margin:0; color:var(--ink); font-size:22px; font-weight:600; letter-spacing:-.02em; }
.page-header p { margin:6px 0 0; color:var(--muted); font-size:12.5px; line-height:1.6; max-width:820px; }
.page-intro { min-width:0; }
.page-actions { display:flex; align-items:center; gap:8px; flex:none; padding-top:2px; }
.hint-dot { display:inline-flex; align-items:center; justify-content:center; width:14px; height:14px; margin-left:3px; border-radius:50%; background:var(--bg-sunken); color:var(--muted); font-size:10px; font-weight:700; cursor:help; vertical-align:1px; }

/* 卡片 */
.panel-card { border:1px solid var(--line-soft); border-radius:14px; overflow:hidden; box-shadow:0 1px 2px rgba(16,24,40,.04), 0 10px 30px rgba(16,24,40,.05); margin-bottom:20px; }
.panel-card :deep(.el-card__header) { padding:11px 16px; border-bottom:1px solid var(--line-soft); background:linear-gradient(180deg,var(--bg-card),var(--bg-card)); }
.panel-card :deep(.el-card__body) { padding:14px 16px; }
.section-header { display:flex; justify-content:space-between; align-items:center; gap:12px; }
.steps-head-right { display:flex; align-items:center; gap:8px; flex:none; }
/* 存档按钮：24px 方框，和状态胶囊同一行，不额外占高度。
   已存过时描边和图标一起转成主色——用户扫一眼就知道「这条已经在记录里了」。 */
.steps-save {
  width:24px; height:24px; padding:0; flex:none;
  display:inline-flex; align-items:center; justify-content:center;
  border:1px solid var(--line-ctl); border-radius:6px;
  background:var(--bg-card); color:var(--ink-2); cursor:pointer;
  transition:border-color .14s ease, color .14s ease, background .14s ease;
}
.steps-save:hover:not(:disabled) { border-color:var(--accent); color:var(--accent); background:var(--accent-soft); }
.steps-save:disabled { cursor:default; opacity:.6; }
.steps-save.is-saved { border-color:var(--accent); color:var(--accent); background:var(--accent-soft); }
/* AI 分组是「对整条流程做一次」的动作，不是往步骤里插东西：
   放进标题行、和存档并排，用 ghost 形态——它比一个图标承载更多字，
   但常态不着色，免得和状态胶囊抢注意力。 */
.steps-ai {
  display:inline-flex; align-items:center; gap:5px;
  height:24px; padding:0 8px 0 7px;
  border:1px solid transparent; border-radius:6px;
  background:transparent; color:var(--ink-2);
  font-size:12px; font-weight:600; cursor:pointer;
  transition:color .14s ease, background .14s ease, border-color .14s ease;
}
.steps-ai:hover:not(:disabled) { border-color:var(--accent-line); background:var(--accent-soft); color:var(--accent); }
.steps-ai:disabled { opacity:.5; cursor:default; }
.steps-ai-glyph { display:block; flex:none; }
.steps-ai-spin {
  width:11px; height:11px; border-radius:50%; flex:none;
  border:1.5px solid var(--line-ctl); border-top-color:var(--accent);
  animation:closing-spin .8s linear infinite;
}
.steps-save-glyph { display:block; flex:none; }
.steps-save-spin {
  width:12px; height:12px; border-radius:50%;
  border:1.5px solid var(--line-ctl); border-top-color:var(--accent);
  animation:closing-spin .8s linear infinite;
}
.card-title { position:relative; padding-left:12px; font-size:15px; font-weight:700; color:var(--ink); }
.card-title::before { content:''; position:absolute; left:0; top:50%; transform:translateY(-50%); width:4px; height:15px; border-radius:3px; background:linear-gradient(180deg,var(--accent),var(--accent)); }
.field-hint { color:var(--muted); font-size:12px; line-height:1.5; margin-top:6px; }
.root-hint { margin-left:6px; color:var(--faint); font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11.5px; }

/* ===== 配置区（静物）=====
   默认是一排「标签 + 值」，点开才换成输入框。整块只有两种分隔线：行与行之间的细线、
   编辑态的下划线；不再给每个字段套一个盒子，也不再用蓝色竖条标记卡片标题。 */
.config-card {
  /* 全部指向 tokens.css：这套「静物」语言现在要铺到别的页面，值只能有一处定义 */
  --cfg-ink: var(--ink);
  --cfg-muted: var(--muted);
  --cfg-line: var(--line);
  --cfg-line-soft: var(--line-soft);
  --cfg-accent: var(--accent);
  --cfg-mono: var(--mono);
}
/* 卡片撑满左列：主行动要贴住卡片底边，否则下面会空出一大块白 */
.config-card { display:flex; flex-direction:column; }
.config-card :deep(.el-card__header) { flex:none; padding:14px 20px; background:var(--bg-card); }
.config-card :deep(.el-card__body) { flex:1; display:flex; flex-direction:column; padding:2px 20px 18px; }
.config-card .card-title { font-size:14px; font-weight:600; }
.config-card .card-title::before { display:none; }
.cfg-saved { margin-left:auto; font-size:11.5px; color:var(--cfg-muted); }

/* 面板顶部那句「改动只对本次生效」：两处配置不是同一份，这句话得让人看得见 */
.cfg-note {
  margin: 0 0 10px;
  padding: 7px 10px;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--cfg-muted);
  background: var(--bg-sunken);
  border-left: 2px solid var(--cfg-accent);
  border-radius: 0 6px 6px 0;
}

/* 只读标记：不抢眼，但要让人一眼看出这行改不了，而不是点了没反应 */
.cfg-ro {
  flex: none;
  padding: 1px 5px;
  font-size: 11px;
  color: var(--cfg-muted);
  border: 1px solid var(--cfg-line-soft);
  border-radius: 4px;
}

.cfg-form { flex:1; display:flex; flex-direction:column; }
.cfg-field { padding:13px 0 2px; border-bottom:1px solid var(--cfg-line-soft); }
.cfg-field:last-of-type { border-bottom:0; }
.cfg-field--sub { border-bottom:0; padding-top:10px; }
.cfg-label { font-size:11.5px; color:var(--cfg-muted); letter-spacing:.01em; }

/* ===== 目标文件：文件条 =====
   其余字段是「标签 + 一行值」，这一行多一层：文件名（亮）+ 目录（灰、等宽）。
   多出来的高度是刻意的——它是产物落点，视觉上不该和「换个模型」同权重。 */
.cfg-label--split { display:flex; align-items:center; gap:8px; }
.tgt-chip {
  margin-left:auto; flex:none; white-space:nowrap;
  font-size:10.5px; line-height:1; padding:3px 6px; border-radius:5px;
  letter-spacing:.02em; color:var(--cfg-muted);
  background:var(--bg-sunken); border:1px solid var(--cfg-line-soft);
}
.tgt-chip.is-new { color:var(--ok); background:var(--ok-soft); border-color:var(--ok-line); }
.tgt-chip.is-warn { color:var(--warn); background:var(--warn-soft); border-color:var(--warn-line); }
.tgt-row { display:flex; align-items:center; gap:9px; padding:7px 0 9px; cursor:text; }
.tgt-ic { flex:none; color:var(--faint); }
.tgt-main { flex:1; min-width:0; display:flex; flex-direction:column; gap:2px; }
.tgt-name {
  font-size:13px; line-height:1.3; color:var(--cfg-ink);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}
/* 留空时的「由任务书决定」是正常状态，不是缺失——所以用 muted 而不是 faint，
   和真正的空值（比如还没选工作区）区分开。 */
.tgt-name.is-auto { color:var(--cfg-muted); }
.tgt-sub {
  font-family:var(--cfg-mono); font-size:11px; line-height:1.3; color:var(--faint);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}
.tgt-btn {
  flex:none; display:inline-flex; align-items:center; gap:5px;
  height:26px; padding:0 9px; font-size:11.5px; color:var(--cfg-muted);
  background:transparent; border:1px solid var(--cfg-line); border-radius:6px;
  cursor:pointer; transition:color .14s ease, border-color .14s ease;
}
.tgt-btn:not(:disabled):hover { color:var(--cfg-ink); border-color:var(--faint); }
.tgt-btn:disabled { color:var(--faint); cursor:default; }
.cfg-view { display:flex; align-items:center; gap:10px; height:32px; cursor:text; }
.cfg-text { flex:1; min-width:0; font-size:13px; color:var(--cfg-ink); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; transition:color .14s ease; }
.cfg-view:hover .cfg-text { color:var(--ink); }
/* 工作区只能通过「更换」选目录，这一行本身不可编辑：光标和悬停态都不能骗人 */
.cfg-view.is-static { cursor:default; }
.cfg-view.is-static:hover .cfg-text { color:var(--cfg-ink); }
.cfg-text.is-empty { color:var(--faint); }
.cfg-field--hero .cfg-text { font-size:14px; }
.cfg-mono { font-family:var(--cfg-mono); font-size:12.5px; letter-spacing:-.01em; }
/* 「编辑」只在悬停时出现：默认状态是一张摘要，不该有七个提示在喊 */
.cfg-hint { flex:none; font-size:11.5px; color:var(--faint); opacity:0; transition:opacity .14s ease, color .14s ease; }
.cfg-view:hover .cfg-hint { opacity:1; color:var(--cfg-accent); }
/* 模型行右侧的连通测试：比「更换」实一层（它有边框、常驻可见），
   因为它是一次会真花钱的动作，藏进 hover 里没人会发现。 */
.cfg-test {
  flex:none; display:inline-flex; align-items:center; gap:4px;
  height:24px; padding:0 8px; font-size:11.5px; color:var(--cfg-muted);
  background:transparent; border:1px solid var(--cfg-line); border-radius:6px;
  cursor:pointer; transition:color .14s ease, border-color .14s ease, background .14s ease;
}
.cfg-test:not(:disabled):hover { color:var(--cfg-ink); border-color:var(--faint); background:var(--bg-sunken); }
.cfg-test:disabled { color:var(--faint); cursor:default; }
.cfg-test .is-spin { animation:cfg-spin .9s linear infinite; }
@keyframes cfg-spin { to { transform:rotate(360deg); } }
.cfg-acts { display:flex; gap:12px; flex:none; }
.cfg-act { border:0; background:none; padding:0; font-size:11.5px; color:var(--muted); cursor:pointer; transition:color .14s ease; }
.cfg-act:not(:disabled):hover { color:var(--cfg-accent); }
.cfg-act:disabled { color:var(--faint); cursor:default; }

/* 编辑态：只剩一条下划线，聚焦时变蓝加粗 */
/* 与只读行同高（32px）：切换编辑时下面的行不能跳一下 */
.cfg-input { height:32px; }
.cfg-input :deep(.el-input__wrapper) {
  height:32px; padding:0 0 5px; background:transparent; border-radius:0; box-shadow:none;
  border-bottom:1px solid var(--cfg-line);
}
.cfg-input :deep(.el-input__wrapper.is-focus) {
  border-bottom:1.5px solid var(--cfg-accent); padding-bottom:4.5px;
}
.cfg-input :deep(.el-input__inner) { font-family:var(--cfg-mono); font-size:12.5px; color:var(--cfg-ink); }
.cfg-input :deep(.el-input__inner::placeholder) { font-family:var(--cfg-mono); color:var(--faint); }
.cfg-select { width:100%; height:32px; }
.cfg-select :deep(.el-select__wrapper) {
  min-height:32px; height:32px; padding:0 0 5px; background:transparent; box-shadow:none; border-radius:0;
  border-bottom:1.5px solid var(--cfg-accent);
}
/* 起始地址编辑态：协议分段按钮占固定宽度，地址输入占满剩余宽度 */
.cfg-url-edit { display:flex; align-items:center; gap:8px; min-width:0; }
.cfg-scheme-seg { flex:none; display:inline-flex; gap:2px; padding:2px; border-radius:8px; background:var(--bg-sunken); }
.cfg-scheme-btn {
  border:0; background:transparent; padding:0 7px; height:24px; border-radius:6px;
  font-family:var(--cfg-mono); font-size:11.5px; color:var(--muted); cursor:pointer;
  transition:background .14s ease, color .14s ease;
}
.cfg-scheme-btn:hover { color:var(--cfg-ink); }
.cfg-scheme-btn.is-on { background:var(--bg-card); color:var(--cfg-ink); box-shadow:0 1px 2px rgba(16,24,40,.09); }
.cfg-url-input { flex:1; min-width:0; }
/* 最近地址下拉：完整 URL 用等宽字，长地址单行省略，悬停看全称 */
:global(.cfg-url-popper .el-autocomplete-suggestion__list li) {
  font-family:var(--cfg-mono); font-size:12px; line-height:28px;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}

/* 框架：只有两个取值，分段控制器比下拉少一次点击，也让「当前用哪套」一直可见 */
.cfg-seg { display:inline-flex; gap:2px; margin:8px 0 10px; padding:2px; border-radius:9px; background:var(--bg-sunken); }
.cfg-seg-item { border:0; background:transparent; padding:6px 12px; border-radius:7px; font-size:12px; color:var(--muted); cursor:pointer; transition:background .14s ease, color .14s ease; }
.cfg-seg-item:hover { color:var(--cfg-ink); }
.cfg-seg-item.is-on { background:var(--bg-card); color:var(--cfg-ink); box-shadow:0 1px 2px rgba(16,24,40,.09); }

/* 检测结果：小方片而不是药丸——药丸太像标签，杂在表单里更吵 */
.cfg-detect { display:flex; flex-wrap:wrap; align-items:center; gap:6px; padding:0 0 10px; }
.cfg-chip { display:inline-flex; align-items:center; height:20px; padding:0 7px; border-radius:5px; background:var(--bg-sunken); color:var(--muted); font-size:11px; font-family:var(--cfg-mono); max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cfg-chip.is-ok { background:var(--ok-soft); color:var(--ok); }
.cfg-chip.is-warn { background:var(--warn-soft); color:var(--warn); }
.cfg-details { flex-basis:100%; margin-top:4px; font-size:11.5px; color:var(--muted); }
.cfg-details summary { cursor:pointer; color:var(--muted); }
/* 检测到的框架和当前选择不一致：一行说明 + 一颗「改为 X」，贴在 chips 下面另起一行。 */
.cfg-detect-note { flex-basis:100%; display:flex; align-items:center; flex-wrap:wrap; gap:8px; padding-top:2px; font-size:11.5px; line-height:1.6; color:var(--muted); }
/* 框架是谁定的：自动识别时才说明，手动选过就不必再解释。 */
.cfg-src { margin-left:6px; color:var(--faint); font-weight:400; }

/* 项目记忆：一行状态 + 展开清单。它是「凭什么这么写」的解释，不是必填项，
   所以文字压到 11.5px、只在展开时才占高度。 */
.cfg-memory .cfg-label { display:flex; align-items:center; justify-content:space-between; }
.cfg-memory .cfg-view { gap:8px; }
.cfg-mem-hint { color:var(--faint); font-size:11.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cfg-memory.is-busy .cfg-chip { animation:cfg-pulse 1.6s ease-in-out infinite; }
@keyframes cfg-pulse { 0%,100% { opacity:1 } 50% { opacity:.55 } }
.cfg-mem-line { display:flex; gap:8px; padding:3px 0; line-height:1.6; }
.cfg-mem-key { flex:none; min-width:52px; color:var(--faint); }
.cfg-mem-text { color:var(--ink); overflow-wrap:anywhere; }
.cfg-mem-line.is-warn .cfg-mem-key { color:var(--warn); }
.cfg-mem-forget { margin-top:6px; color:var(--faint); }
.cfg-mem-forget:hover { color:var(--danger, #d9534f); }
/* 项目地图：整份是等宽排版的文档，保留原有换行与缩进（white-space:pre），
   高度封顶后内部滚动——不然一份地图能把整个配置区顶到屏幕外。 */
.cfg-map {
  margin:8px 0 4px; padding:10px 12px; max-height:340px; overflow:auto;
  background:var(--bg-sunken); border:1px solid var(--line-soft); border-radius:8px;
  font-family:var(--mono); font-size:11.5px; line-height:1.7; color:var(--ink);
  white-space:pre; tab-size:2;
}
@media (prefers-reduced-motion: reduce) { .cfg-memory.is-busy .cfg-chip { animation:none; } }

/* 高级项：折成一行，右侧直接写当前值，不展开也知道用的是哪个解释器 */
.cfg-adv { display:flex; align-items:center; gap:6px; width:100%; margin-top:12px; padding:10px 0 2px; border:0; background:none; font-size:11.5px; color:var(--muted); cursor:pointer; text-align:left; }
.cfg-adv:hover { color:var(--cfg-accent); }
.cfg-caret { display:inline-flex; transform:rotate(-90deg); transition:transform .16s ease; }
.cfg-caret.is-open { transform:rotate(0deg); }
.cfg-adv-value { margin-left:auto; font-family:var(--cfg-mono); color:var(--faint); }

/* 主行动：整宽收在配置末尾，它是上面这些设置的出口 */
.cfg-foot { margin-top:auto; padding-top:16px; border-top:1px solid var(--cfg-line-soft); }
.config-card .el-button.cfg-start { width:100%; height:38px; border-radius:9px; font-size:13px; letter-spacing:0; }
code { font-family: ui-monospace, 'Cascadia Code', Consolas, monospace; font-size:12px; }
.detect-sample { color:var(--ink); font-family: ui-monospace, Consolas, monospace; font-size:12px; line-height:1.7; }
.evidence-line { display:flex; gap:8px; padding:3px 0; }
.evidence-kind { color:var(--ink-2); font-weight:600; min-width:110px; }
.evidence-source { color:var(--faint); margin-left:auto; }

/* 主布局：左边步骤吃满，右边一列专管「准备 → 生成」，配置收进页头抽屉。 */
.main-layout { display:flex; flex-direction:column; gap:16px; min-width:0; }
/* 普通模式整页锁一屏：标题常驻，左右两列各自内部滚动，步骤再多也不把页面撑长。
   100dvh - 56(顶栏) - 44(上下留白 22×2) = 内容高度 */
.recording-page:not(.is-panel):not(.is-embed) { height:calc(100dvh - 100px); display:flex; flex-direction:column; }
/* page-col 是内容的外壳（embed 模式也用它）：普通模式下必须把高度传下去，链条才不断 */
.recording-page:not(.is-panel):not(.is-embed) .page-col { flex:1; min-height:0; display:flex; flex-direction:column; }
.recording-page:not(.is-panel):not(.is-embed) .page-col > .page-header { flex:none; }
/* 配置已经是固定抽屉，不再占栅格列 —— 主区只有 main-layout 一个孩子。 */
.recording-body { display:grid; grid-template-columns:minmax(0,1fr); grid-template-rows:minmax(0,1fr); gap:16px; align-items:stretch; flex:1; min-height:0; }
.recording-page:not(.is-panel):not(.is-embed) .main-layout { display:grid; grid-template-columns:minmax(0,1fr) 336px; grid-template-rows:minmax(0,1fr); gap:16px; height:100%; min-height:0; }
.recording-body .main-layout { height:100%; min-height:0; }
.recording-body .steps-card { flex:1; min-height:0; display:flex; flex-direction:column; }
.recording-body .steps-card :deep(.el-card__body) { flex:1; min-height:0; overflow-y:auto; }
.recording-body .panel-card { margin-bottom:0; }

/* 右侧收尾栏：检查项与回放自己滚，生成按钮钉在栏底。 */
.side-rail {
  display:flex; flex-direction:column; min-width:0; min-height:0;
  background:var(--bg-card); border:1px solid var(--line-soft); border-radius:14px; overflow:hidden;
  box-shadow:0 1px 2px rgba(16,24,40,.04), 0 10px 30px rgba(16,24,40,.05);
}
.recording-page:not(.is-panel):not(.is-embed) .side-rail { height:100%; }
.rail-head { flex:none; display:flex; align-items:center; justify-content:space-between; gap:10px; padding:11px 16px; border-bottom:1px solid var(--line-soft); }
.rail-steps { font-size:11.5px; color:var(--muted); font-variant-numeric:tabular-nums; }
/* 配置摘要：左边那栏撤掉之后，这三条是最常回看的上下文，点一下打开抽屉 */
.rail-brief { position:relative; display:flex; flex-direction:column; gap:6px; width:100%; padding:10px 34px 10px 12px; border:1px solid var(--line-soft); border-radius:10px; background:var(--bg-sunken); text-align:left; cursor:pointer; transition:background .14s ease, border-color .14s ease; }
.rail-brief:hover { background:var(--bg-hover); border-color:var(--line-ctl); }
.rail-brief:focus-visible { outline:2px solid var(--focus-ring); outline-offset:1px; }
.rb-row { display:grid; grid-template-columns:56px minmax(0,1fr); gap:8px; align-items:baseline; }
.rb-k { font-size:11.5px; color:var(--muted); }
.rb-v { min-width:0; font-size:11.5px; color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.rb-v.is-empty { color:var(--muted); }
.rb-mono { font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11px; }
.rb-edit { position:absolute; top:9px; right:11px; font-size:11.5px; color:var(--accent); }
.rail-brief:hover .rb-edit { text-decoration:underline; }
.rail-scroll { flex:1; min-height:0; overflow-y:auto; padding:14px 16px; display:flex; flex-direction:column; gap:14px; }
.rail-scroll .checklist { margin-bottom:0; }
.rail-foot { flex:none; padding:12px 16px 14px; border-top:1px solid var(--line-soft); background:var(--bg-card); }
.rail-foot .field-hint { margin-top:8px; }
/* 回放校验挪到底部操作区：它和「生成任务书」都是收尾动作，放一起，中间不再空一块。
   分隔线换到下方——上面还有检查项，下面就是主按钮。 */
.rail-foot .replay-block { margin:0 0 10px; padding:0 0 10px; border-top:0; border-bottom:1px dashed var(--line-soft); }
.rail-foot .gen-replay-steps { max-height:132px; }
/* 禁用态别淡成看不见：这里不是「这个功能不可用」，是「还差配置/定位」 */
.rail-foot :deep(.el-button.generate-btn.is-disabled) { background:var(--bg-sunken); border:1px solid var(--line-soft); color:var(--muted); }
/* 面板 / 嵌入模式不是一屏三栏：栏退化成步骤下面的一张普通卡，跟以前一样随内容长高。
   摘要条只在主界面有意义（配置列被撤掉了），面板里自己就能展开配置，别白占高度。 */
.is-panel .side-rail, .is-embed .side-rail { flex:none; }
.is-panel .rail-scroll, .is-embed .rail-scroll { flex:none; overflow:visible; }
.is-panel .rail-brief, .is-embed .rail-brief { display:none; }

/* 配置抽屉：主界面从右侧滑出 480px，不遮挡步骤；面板里退化成内联卡片（display:contents）。 */
.cfg-shell { position:fixed; inset:0; z-index:1700; pointer-events:none; }
.cfg-shell.is-inline { position:static; display:contents; }
.cfg-shell.is-open { pointer-events:auto; }
.cfg-backdrop { position:absolute; inset:0; background:rgba(16,24,40,.36); opacity:0; transition:opacity .18s ease; }
.cfg-shell.is-open .cfg-backdrop { opacity:1; pointer-events:auto; }
.cfg-drawer {
  position:absolute; top:0; right:0; bottom:0; width:480px; max-width:calc(100vw - 48px);
  display:flex; flex-direction:column; background:var(--bg-card);
  border-left:1px solid var(--line-soft); box-shadow:-24px 0 48px -32px rgba(16,24,40,.55);
  transform:translateX(100%); transition:transform .22s cubic-bezier(.16,1,.3,1);
}
.cfg-shell.is-open .cfg-drawer { transform:none; }
.cfg-shell.is-inline .cfg-drawer { position:static; width:auto; max-width:none; transform:none; background:none; border:0; box-shadow:none; display:contents; }
.cfg-drawer-head { flex:none; display:flex; align-items:baseline; gap:10px; padding:14px 18px; border-bottom:1px solid var(--line-soft); }
.cfg-drawer-title { font-size:14px; font-weight:600; color:var(--ink); }
.cfg-drawer-note { font-size:11.5px; color:var(--muted); }
.cfg-drawer-close { margin-left:auto; width:24px; height:24px; padding:0; border:0; border-radius:6px; background:none; color:var(--muted); font-size:12px; cursor:pointer; }
.cfg-drawer-close:hover { background:var(--bg-hover); color:var(--ink); }
/* 抽屉里标题已经在外层，卡自己的头重复一遍；卡片边框也去掉，铺满抽屉宽度。 */
.cfg-shell:not(.is-inline) .config-card { flex:1; min-height:0; overflow-y:auto; margin:0; border:0; border-radius:0; box-shadow:none; }
.cfg-shell:not(.is-inline) .config-card :deep(.el-card__header) { display:none; }
/* 抽屉里的配置比一屏长：卡片本来是滚动容器，但 body 被 flex:1 钉死高度，
   内容溢出后没有可滚区域——用户实测「滚动条划不动」。让 body 自己滚并允许收缩。 */
.cfg-shell:not(.is-inline) .config-card :deep(.el-card__body) { min-height:0; overflow-y:auto; }
.gen-result-actions { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-top:8px; }
.gen-result-actions .field-hint { margin-top:0; }
/* 回放校验：和生成无关，停止录制后就摆在这里，别让它看起来像生成的附属动作。 */
.replay-block { margin-top:12px; padding-top:12px; border-top:1px dashed var(--line-soft); }
.replay-row { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.replay-row .field-hint { margin-top:0; }
/* 回放后又接着录了：结论变旧，别让它继续冒充整段录制的结果 */
.replay-stale { margin:6px 0 0; font-size:12px; color:var(--warn); }

/* 状态 */
.state-pill { display:inline-flex; align-items:center; height:24px; padding:0 10px; border-radius:999px; font-size:12px; font-weight:700; background:var(--bg-sunken); color:var(--muted); }
.state-recording { background:var(--danger-soft); color:var(--danger); }
.state-stopped, .state-idle_timeout, .state-closed { background:var(--ok-soft); color:var(--ok); }
.state-failed, .state-cancelled { background:var(--warn-soft); color:var(--warn); }

/* 工具栏：两个浅色底分组（浏览器控制 / 插入步骤）。
   组内按钮常态无边框无底色，悬停才浮起白底——样式只留两档（实心 + ghost），
   比原来「八个同权重描边按钮」干净。 */
.toolbar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; transition:gap .2s ease; }
.toolbar-group { display:flex; flex-wrap:wrap; align-items:center; gap:2px; padding:4px; border-radius:10px; background:var(--bg-sunken); border:1px solid var(--line-soft); }
.toolbar-group :deep(.el-button) { margin-left:0; height:32px; padding:0 10px; background:transparent; border-color:transparent; box-shadow:none; color:var(--ink-2); }
.toolbar-group :deep(.el-button + .el-button) { margin-left:0; }
/* 图标与文字统一 5px：Element Plus 默认给 icon+span 加 6px margin，和 flex gap 会叠成 11px */
.toolbar-group :deep(.el-button) { display:inline-flex; align-items:center; justify-content:center; gap:5px; }
.toolbar-group :deep(.el-button .el-icon + span) { margin-left:0; }
.toolbar-group :deep(.el-button .el-icon) { font-size:15px; flex:none; }
/* 下拉按钮尾部的小三角：和文字同色系但更淡，表示「还有一层」而不是装饰 */
.toolbar-caret { font-size:9px; margin-left:3px; opacity:.55; line-height:1; }
.toolbar-group :deep(.el-button:not(.is-disabled):hover) { background:var(--bg-card); border-color:var(--line-soft); color:var(--ink); box-shadow:0 1px 2px rgba(16,24,40,.08); }
.toolbar-group :deep(.el-button.is-disabled) { background:transparent; border-color:transparent; color:var(--faint); }
/* 实心按钮和激活态必须写在 ghost 悬停之后：选择器权重相同，靠顺序取胜 */
.toolbar-group :deep(.el-button--primary) { background:var(--accent); border-color:var(--accent); color:#fff; }
.toolbar-group :deep(.el-button--primary:not(.is-disabled):hover) { background:var(--accent); border-color:var(--accent-hover); color:#fff; }
.toolbar-group :deep(.el-button--danger) { background:var(--danger); border-color:var(--danger); color:#fff; }
.toolbar-group :deep(.el-button--danger:not(.is-disabled):hover) { background:var(--danger); border-color:var(--danger); color:#fff; }
/* 激活态（正在拾取 / 已暂停）用浅色底，不用实心：否则一排里会出现三个重色块 */
.toolbar-group :deep(.el-button--warning.is-plain) { background:var(--warn-soft); border-color:var(--warn-line); color:var(--warn); }
.toolbar-group :deep(.el-button--warning.is-plain:not(.is-disabled):hover) { background:var(--warn-soft); border-color:var(--warn-line); color:var(--warn); }
.toolbar-group :deep(.el-button--success.is-plain) { background:var(--ok-soft); border-color:var(--ok-line); color:var(--ok); }
.toolbar-group :deep(.el-button--success.is-plain:not(.is-disabled):hover) { background:var(--ok-soft); border-color:var(--ok-line); color:var(--ok); }
/* 停止录制里的白色方块：录制的通用记号，比再找一个图标更容易认 */
.rec-stop { width:8px; height:8px; border-radius:2px; background:currentColor; flex:none; }
/* 分组底块本身就是分隔，展开状态不再画竖线 */
.toolbar-sep { display:none; }
/* 即时回放按钮 + 速度箭头：两个控件包在一个格子内，面板三列网格不会多出一行。 */
.replay-control { display:inline-flex; align-items:center; gap:2px; min-width:0; }
.replay-speed-btn { height:32px; padding:0 7px; border:1px solid var(--line-soft); border-radius:8px; background:var(--bg-card); color:var(--ink-2); cursor:pointer; font-size:11px; line-height:1; flex:none; }
.replay-speed-btn:hover:not(:disabled) { border-color:var(--line-field); color:var(--ink); }
.replay-speed-btn:disabled { opacity:.45; cursor:not-allowed; }
.is-panel .replay-speed-btn { height:26px; padding:0 5px; }
.toolbar.is-lean .replay-control { width:100%; }
.toolbar.is-lean .replay-control :deep(.el-button) { width:auto; flex:1 1 auto; min-width:0; }
/* 悬浮面板只有 420px：工具栏按默认尺寸要占三行，把「暂停 / 拾取 / 停止」提走之后
   再把按钮压小一档，六个低频操作正好两行，省下的高度全给步骤列表。 */
.is-panel .toolbar { gap:6px; }
/* 精简模式下每条分组之间有一条通栏细线，每条都要另起一行——六个按钮就被拆成三行。
   悬浮面板高度紧张，去掉细线后正好 3×2，工具栏固定两行。 */
.is-panel .toolbar.is-lean .toolbar-sep { display:none; }
.is-panel .toolbar-group { padding:3px; gap:1px; }
.is-panel .toolbar-group :deep(.el-button) { height:26px; padding:0 7px; font-size:12px; }
.is-panel .toolbar-group :deep(.el-button .el-icon) { font-size:14px; }
/* 步骤行同样压一档：一行 60px 上下，八步能整屏看完，不用滚。 */
/* 面板行留白保持不变，只把圆心告诉竖线：10px 左内边距 + 12.5px 节点半径。
   不把 padding-left 归零，否则整列圆和正文都会左移 10px。 */
.is-panel .step { padding:8px 10px; --rail-x:22.5px; }
.is-panel .step-main { gap:8px; }
.is-panel .step-text { font-size:13px; }
/* 面板窄：正文永远单行省略。少了这条，flex 会把 .step-text 压到 min-content，
   一条长 URL 就变成每字一行（实测 320px 面板下的真实表现）。
   **悬停不再切成换行**：悬停正是操作区最宽的时刻，以前一切换就把「点击「终端管理」」
   从中间劈成两行；完整文案改由 title 提示给出。 */
.is-panel .step-main, .is-embed .step-main { flex-wrap:nowrap; }
.is-panel .step-text, .is-embed .step-text { flex:1 1 0; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.is-panel .step-url, .is-embed .step-url { margin-top:3px; font-family:var(--mono); font-size:10.5px; color:var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.is-panel .step-locator { margin-top:4px; }
.is-panel .step-note { margin-top:2px; font-size:12px; }
/* 单行 flex 切成 3 列网格属于重排，没法补间；给按钮一个归位动画，切换时就不会「啪」地跳。
   两个 keyframes 内容一样但名字不同——名字一变动画就会重播，收起和展开都能各放一次。 */
.toolbar :deep(.el-button) { animation:toolbar-settle .18s ease both; }
.toolbar.is-lean :deep(.el-button) { animation-name:toolbar-settle-lean; }
@keyframes toolbar-settle { from { opacity:.5; transform:translateY(1.5px); } to { opacity:1; transform:none; } }
@keyframes toolbar-settle-lean { from { opacity:.5; transform:translateY(1.5px); } to { opacity:1; transform:none; } }

/* 收起后工具栏排成两行三列，列宽一致；中间的竖线换成一条通栏细线，
   正好把「录制控制 / 步骤操作」分成上下两组，窄到 420px 也不会散架。
   分组容器用 display:contents 退化成排版占位，按钮重新回到同一张网格里排队。 */
.toolbar.is-lean {
  display:grid;
  /* 面板是平铺按钮（不是主窗口那两个下拉），三列正好四行；
     改四列会把「动作库」甩到下一行，多出一整行高度 */
  grid-template-columns:repeat(3, minmax(0, 1fr));
  gap:6px;
  align-items:stretch;
}
.toolbar.is-lean .toolbar-group { display:contents; }
.toolbar.is-lean :deep(.el-button) {
  width:100%;
  min-width:0;
  padding:0 5px;
  font-size:12.5px;
  overflow:hidden;
  background:var(--bg-card);
  border-color:var(--line-soft);
}
.toolbar.is-lean :deep(.el-button:not(.is-disabled):hover) { background:var(--bg-card); border-color:var(--line-field); }
/* 收起态也要留住实心 / 激活态的底色，否则实心按钮被刷成白底白字 */
.toolbar.is-lean :deep(.el-button--primary) { background:var(--accent); border-color:var(--accent); color:#fff; }
.toolbar.is-lean :deep(.el-button--primary:not(.is-disabled):hover) { background:var(--accent); border-color:var(--accent-hover); color:#fff; }
.toolbar.is-lean :deep(.el-button--danger) { background:var(--danger); border-color:var(--danger); color:#fff; }
.toolbar.is-lean :deep(.el-button--danger:not(.is-disabled):hover) { background:var(--danger); border-color:var(--danger); color:#fff; }
.toolbar.is-lean :deep(.el-button--warning.is-plain) { background:var(--warn-soft); border-color:var(--warn-line); color:var(--warn); }
.toolbar.is-lean :deep(.el-button--success.is-plain) { background:var(--ok-soft); border-color:var(--ok-line); color:var(--ok); }
.toolbar.is-lean :deep(.el-button > span) { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
.toolbar.is-lean .toolbar-sep { display:block; grid-column:1 / -1; width:100%; height:1px; margin:2px 0; background:var(--bg-sunken); }
/* 未录制时这排只有「开始」一个主行动，其余全是步骤操作：
   让它整行铺满，下面 9 个按钮正好三行，不会在末尾留下一个空格子。 */
.toolbar.is-lean :deep(.lean-wide) { grid-column:1 / -1; }
.pick-hint { margin-top:12px; padding:9px 12px; border-radius:9px; background:var(--warn-soft); color:var(--warn); font-size:12.5px; line-height:1.5; }
/* 停止后浏览器还开着：这条提示必须常驻，否则用户会以为窗口是遗留的、直接关掉 */
.keep-open-hint { margin-top:12px; padding:9px 12px; border-radius:9px; background:var(--accent-soft); color:var(--accent); font-size:12.5px; line-height:1.5; }
.pause-hint { margin-top:12px; padding:9px 12px; border-radius:9px; background:var(--warn-soft); color:var(--warn); border:1px dashed var(--warn-soft); font-size:12.5px; line-height:1.5; }
.loc-owner-hint { margin-top:12px; padding:8px 12px; border-radius:9px; background:var(--accent-soft); color:var(--accent); border:1px solid var(--accent-line); font-size:12.5px; line-height:1.5; }
/* 解析器状态：一行 16px 的小字，就绪时几乎是背景音，只有启动中/不可用时才显眼 */
.ask-hint { display:flex; align-items:center; gap:6px; margin-top:7px; font-size:11.5px; color:var(--muted); line-height:1.4; }
.ask-hint .ask-dot { flex:none; width:6px; height:6px; border-radius:50%; background:var(--bg-active); }
.ask-hint.ready .ask-dot { background:var(--ok); }
.ask-hint.starting .ask-dot, .ask-hint.warming .ask-dot { background:var(--warn); animation:ask-pulse 1.2s ease-in-out infinite; }
.ask-hint.failed { color:var(--warn); }
.ask-hint.failed .ask-dot { background:var(--danger); }
@keyframes ask-pulse { 0%, 100% { opacity:.35; } 50% { opacity:1; } }
.session-error { margin-top:12px; }

/* 空状态：一行提示，别用 el-empty 那张大插画占半屏 */
.steps-empty { display:flex; align-items:center; gap:8px; margin-top:14px; padding:12px 14px; border:1px dashed var(--line-soft); border-radius:10px; background:var(--bg-card); color:var(--muted); font-size:13px; }
.steps-empty-dot { flex:none; width:7px; height:7px; border-radius:50%; background:var(--accent-soft); }
/* 宽屏首屏右侧本来就空：给一句说明，而不是一条空横线 */
.steps-empty.is-roomy { flex-direction:column; align-items:center; gap:8px; margin-top:0; padding:72px 24px; border:0; background:transparent; text-align:center; }
.steps-empty.is-roomy .steps-empty-dot { width:9px; height:9px; margin-bottom:6px; background:var(--accent-soft); box-shadow:0 0 0 6px rgba(201,214,234,.22); }
.steps-empty-title { font-size:13px; color:var(--muted); }
.steps-empty-sub { font-size:12px; color:var(--muted); line-height:1.75; max-width:330px; }
.steps-empty-cta { margin-top:6px; }

/* 时间线 */
.timeline { list-style:none; margin:12px 0 0; padding:0; display:flex; flex-direction:column; gap:0; position:relative; }
/* 编辑动作时给列表底部留一块落点：否则拖到最后一个步骤下面的空白处不算「放进流程」，
   Sortable 会把动作步骤弹回动作里（实测）。 */
.timeline.is-action-editing { padding-bottom:44px; }
/* 时间轴：卡片改成「一条线串起来的行」。左侧序号是节点，按步骤类型着色，
   扫一眼能看出这一段是操作、动作还是校验；卡片边框去掉后密集步骤也不会碎。
   竖线的横坐标不从行推导，而是由 --rail-x 直接给出圆心：面板行有 10px 左内边距，
   以前线写死 left:12px、圆心却在 22.5px，整条轴歪 10px 就是这个原因。 */
.step { --rail-x:12.5px; display:flex; gap:11px; align-items:flex-start; padding:7px 8px 7px 0; position:relative;
  /* 左侧 3px 透明边：段内要用同宽的品牌色条，只有所有行都占住这 3px，
     段内段外的序号圈才会落在同一条竖线上（否则每进出一个段，整列就跳 3px）。 */
  border:0; border-left:3px solid transparent; border-radius:9px; background:transparent;
  transition:background .15s ease, box-shadow .18s ease; }
.step::before { content:''; position:absolute; left:calc(var(--rail-x) - .5px); top:0; bottom:0;
  width:1px; background:color-mix(in srgb, var(--ink) 10%, transparent); }
.step:first-child::before { top:13px; }
.step:last-child::before { display:none; }
.step:hover { background:var(--bg-hover); }
.step:hover { border-color:var(--accent-line); box-shadow:0 4px 14px rgba(16,24,40,.06); }

/* ---- 分组：分隔线 + 字重，不做卡片 ---- */
/* 13 个段各来一个圆角块（再配一条蓝脊）会把列表压得很重，蓝脊还容易被当成进度条。
   现在用「段头一条线、段尾一条线」把内容夹住：线负责边界，字重负责层级，一概不上色。
   段内步骤保持原样，不缩进也不换底色——时间轴因此能一路对齐，进出段时不会跳一下。 */
.group-head { display:flex; align-items:center; gap:8px; margin:10px 0 0;
  padding:0 8px 0 4px; min-height:34px;
  border-bottom:1px solid var(--line-soft); border-radius:6px 6px 0 0; cursor:pointer; }
.group-head.is-collapsed { border-radius:6px; }
.group-head:hover { background:color-mix(in srgb, var(--ink) 4%, transparent); }
.group-head .group-caret { padding:0; height:20px; width:20px; min-height:0; color:var(--muted); }
.group-head:hover .group-caret { color:var(--ink-2); }
.group-head .group-caret :deep(.el-icon) { font-size:13px; }
.group-name { font-size:13px; font-weight:500; color:var(--ink);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.group-count { font-size:11.5px; color:var(--muted); }
.group-actions { margin-left:auto; display:flex; gap:2px; opacity:0; transition:opacity .15s ease; }
.group-head:hover .group-actions, .group-head:focus-within .group-actions { opacity:1; }
/* 段尾一条线收口：不然展开后看不出这一段到哪儿结束。
   margin 保持 0，间距交给下一个段头的 margin-top，两条线不会挤在一起。 */
.step.is-in-group.is-group-end { border-bottom:1px solid var(--line-soft); }
/* 不唯一现在是「可降级生成」，用琥珀色提示而不是红色阻断 */
.step.is-blocked { background:color-mix(in srgb, var(--warn) 7%, transparent); }
/* border-box：25px 是含 1.5px 描边的实际外径，圆心才固定在 12.5px。
   底色必须不透明 —— 半透明时竖线会从圆里透出来，像一根线串起三个圈。 */
.step-no { flex-shrink:0; width:25px; height:25px; box-sizing:border-box; border-radius:50%; background:var(--bg-card);
  border:1.5px solid var(--line-ctl); color:var(--muted); font-size:10.5px; font-weight:500;
  display:flex; align-items:center; justify-content:center; font-variant-numeric:tabular-nums;
  position:relative; z-index:1; }
/* 节点色只区分四类，再多就花了：操作默认蓝，动作紫，校验绿，等待/特殊黄。
   底色用 color-mix 混进卡片色得到实色：rgba / 语义 soft 在暗色下都是半透明的，
   竖线会从圆里透出来；这样混两套主题都自动得到对应的不透明底色。 */
.step.type-call .step-no { color:#b39ddb; border-color:rgba(179,157,219,.34); background:color-mix(in srgb, #b39ddb 14%, var(--bg-card)); }
.step.type-assert .step-no, .step.type-wait .step-no { color:var(--ok); border-color:var(--ok-line); background:color-mix(in srgb, var(--ok) 14%, var(--bg-card)); }
.step.type-sleep .step-no, .step.type-ready .step-no,
.step.type-slider .step-no, .step.type-captcha .step-no { color:var(--warn); border-color:var(--warn-line); background:color-mix(in srgb, var(--warn) 14%, var(--bg-card)); }
.step.type-goto .step-no, .step.type-reload .step-no, .step.type-new_page .step-no { color:#8fb8e0; border-color:rgba(143,184,224,.32); background:color-mix(in srgb, #8fb8e0 16%, var(--bg-card)); }
.step.is-blocked .step-no { color:var(--warn); border-color:var(--warn); background:color-mix(in srgb, var(--warn) 16%, var(--bg-card)); }
.step-body { flex:1; min-width:0; }
/* 就地续录的锚点：整行左侧加一条色带，下面再接一条虚线横幅。
   两处一起给是因为只看色带看不出「新步骤会从这里往下长」。
   横幅是 li 的第二个 flex 行，所以只有这一行允许换行，别的行布局不受影响。 */
.step.is-anchor { flex-wrap:wrap; background:var(--accent-soft);
  box-shadow:inset 2px 0 0 var(--accent); }
.step.is-anchor .step-no { border-color:var(--accent); color:var(--accent); }
.insert-anchor { flex-basis:100%; display:flex; align-items:center; gap:6px;
  margin:2px 0 6px 36px; padding:3px 8px; border-radius:7px;
  border:1px dashed var(--accent-line); background:color-mix(in srgb, var(--accent) 8%, transparent);
  font-size:11.5px; color:var(--accent); }
.insert-anchor-dot { flex:none; width:6px; height:6px; border-radius:50%; background:var(--accent);
  animation:anchorPulse 1.6s ease-in-out infinite; }
.insert-anchor-tip { flex:1; min-width:0; }
.insert-anchor-off { height:auto !important; padding:0 2px !important; color:var(--accent) !important; }
@keyframes anchorPulse { 0%,100% { opacity:.35; } 50% { opacity:1; } }
/* 全局提示条：和行内横幅同一套配色，但更窄——它是常驻的，不该把列表再顶下去一行多。 */
.insert-scope { display:flex; align-items:center; gap:6px; margin:0 0 6px;
  padding:4px 8px; border-radius:8px; border:1px solid var(--accent-line);
  background:color-mix(in srgb, var(--accent) 7%, transparent);
  font-size:11.5px; color:var(--accent); }
.insert-scope-dot { flex:none; width:6px; height:6px; border-radius:50%; background:var(--accent);
  animation:anchorPulse 1.6s ease-in-out infinite; }
.insert-scope-text { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.insert-scope-off { height:auto !important; padding:0 2px !important; color:var(--accent) !important; }
/* 回放状态条：跑着时是进度，失败时是错误 + 两个重跑入口。
   位置和高度不变，只换颜色，避免状态跳变时整个列表跟着弹一下。
   它挂在卡片头（「录制步骤」标题下面）——不在滚动区里，所以既不随滚动飘、
   也不会盖住吸顶的工具栏（之前放在列表里、z-index 又高于工具栏，滚上去就成了「悬浮」）。 */
.replay-scope {
  display:flex; align-items:center; gap:6px; margin:6px 0 0;
  padding:5px 8px; border-radius:8px; border:1px solid var(--accent-line);
  /* 背景必须不透明：半透明的 accent-soft 会让下面滚过去的步骤透出来。
     先铺卡片底色，再把同一层淡色叠上去 = 「在卡片上刷一层淡色」。 */
  background-color:var(--bg-card);
  background-image:linear-gradient(var(--accent-soft), var(--accent-soft));
  box-shadow:0 8px 16px -14px rgba(0,0,0,.5);
  font-size:11.5px; color:var(--accent-ink); }
.replay-scope.is-failed { border-color:var(--danger-line); color:var(--danger);
  background-image:linear-gradient(var(--danger-soft), var(--danger-soft)); }
.replay-scope.is-done { border-color:var(--ok-line); color:var(--ok);
  background-image:linear-gradient(var(--ok-soft), var(--ok-soft)); }
.replay-scope.is-stopped { border-color:var(--line-soft); color:var(--muted);
  background-image:linear-gradient(var(--chip-bg), var(--chip-bg)); }
.replay-scope-dot { flex:none; width:6px; height:6px; border-radius:50%; background:currentColor; }
.replay-scope.is-running .replay-scope-dot { animation:anchorPulse 1.2s ease-in-out infinite; }
.replay-scope-text { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.replay-scope-actions { flex:none; display:flex; align-items:center; gap:2px; }
.replay-scope :deep(.el-button.is-text) { height:auto; padding:0 2px; color:inherit; }
/* 失败行贴着那一步，但不抢正文的视觉重量：淡底 + 细边，只有字是红的。 */
.step-replay-error { margin-top:6px; padding:6px 8px; border-radius:7px;
  border:1px solid var(--danger-line); background:var(--danger-soft); }
.sre-head { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.sre-badge { flex:none; font-size:10.5px; font-weight:600; color:#fff; background:var(--danger);
  padding:1px 5px; border-radius:4px; }
.sre-msg { flex:1; min-width:0; font-size:12px; color:var(--danger); word-break:break-word; }
.sre-at { flex:none; font-size:10.5px; color:var(--muted); }
.sre-foot { display:flex; align-items:center; gap:2px; margin-top:2px; }
.sre-foot :deep(.el-button.is-text) { height:auto; padding:0 4px; color:var(--danger); font-size:11.5px; }
/* 时序提示：和失败红卡区分开，用暖色；一键插入固定等待是这里的主要操作。 */
.step-replay-hint { margin-top:6px; padding:6px 8px; border-radius:7px;
  border:1px solid var(--warn-line); background:var(--warn-soft); }
.srh-head { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.srh-badge { flex:none; font-size:10.5px; font-weight:600; color:#fff; background:var(--warn);
  padding:1px 5px; border-radius:4px; }
.srh-msg { flex:1; min-width:0; font-size:12px; color:var(--warn); word-break:break-word; }
.srh-at { flex:none; font-size:10.5px; color:var(--muted); }
.srh-foot { display:flex; align-items:center; justify-content:flex-end; gap:6px; margin-top:6px; }
.srh-foot :deep(.el-button.is-text) { height:auto; padding:0 4px; color:var(--warn); font-size:11.5px; }
.srh-insert.el-button {
  height:24px; padding:0 9px; border-radius:6px;
  border:1px solid var(--warn-line); background:color-mix(in srgb, var(--warn) 14%, transparent);
  color:var(--warn); font-size:11.5px; font-weight:600;
}
.srh-insert.el-button:hover {
  border-color:var(--warn); background:color-mix(in srgb, var(--warn) 24%, transparent); color:var(--warn);
}
.srh-insert.el-button :deep(.el-icon) { margin-right:3px; }
/* 回放正跑到的这一行：左边框染色 + 淡底。左边那 3px 是所有行都占住的透明边，
   改颜色不会让序号列跳动，比整行加粗更省地方。 */
.step.is-replay-current {
  background: color-mix(in srgb, var(--accent) 10%, transparent);
  border-left-color: var(--accent);
}
.step-main { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.step-text { color:var(--ink); font-size:14px; line-height:1.5; word-break:break-word; }
.step-note { margin-top:4px; color:var(--muted); font-size:12.5px; }
/* 接口步骤的副行：「校验几条、取了哪些变量」。它是说明不是正文——
   11.5px、比标题弱一档，变量名做成小标签，扫一眼能数清取了几个值。 */
.step-req { display:flex; align-items:center; gap:5px; flex-wrap:wrap; margin-top:4px; min-width:0;
  font-size:11.5px; line-height:1.5; color:var(--muted); }
.step-req-icon { flex:none; font-size:11px; color:var(--faint); }
.step-req-text { white-space:nowrap; }
/* 一条校验都没有时得说重一点：接口步骤不验等于没验，这一行不该看起来像装饰。 */
.step-req-text.is-none { color:var(--warn); }
.step-req-sep { color:var(--faint); }
.step-req-var { font-family:var(--mono); font-size:10.5px; line-height:1.6; color:var(--ink-2);
  background:var(--bg-sunken); border:1px solid var(--line-soft); border-radius:4px; padding:0 4px; }
/* 点击引起的跳转落点：一行等宽小字，比正文更弱，只解释「为什么会多一行等待」 */
.step-nav { display:flex; align-items:center; gap:5px; margin-top:5px; font-family:var(--mono); font-size:11.5px; color:var(--muted); }
.step-nav-arrow { flex:none; color:var(--faint); }
.step-nav-url { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.step-locator { margin-top:8px; display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.step-alias { color:var(--ink-2); font-size:12.5px; font-weight:600; }
/* 页面归属标签：比元素名浅、比定位码实，一眼能分出「这是页面、后面那个才是元素」。
   宽度封顶 + 省略号，面板窄时它先让路，不挤掉真正要看的元素名。 */
.step-page {
  color:var(--muted); font-size:11.5px; max-width:96px; flex-shrink:1; min-width:0;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}
/* 分隔符用伪元素：这一行本来就挤（别名 + 定位码 + 状态 + 两个图标），
   多一个 flex 子项就多一份 8px 的 gap。 */
.step-page::after { content:'›'; margin-left:5px; opacity:.55; }
/* 本次录制落到过哪些页面：一行小字，放在步骤列表末尾。
   导航步骤不标页面标签，没有这一行就看不出页面信息到底录到没有。 */
.steps-pages {
  margin-top:10px; padding-top:8px; border-top:1px dashed var(--line-soft);
  font-size:11.5px; color:var(--muted); display:flex; gap:6px; flex-wrap:wrap;
}
.steps-pages-key { flex:none; font-weight:600; }
.steps-pages-list { min-width:0; word-break:break-all; }
.locator-code { color:var(--muted); font-size:11.5px; background:var(--bg-card); border:1px solid var(--line-soft); border-radius:6px; padding:2px 6px; word-break:break-all; }
/* 面板窗口（悬浮窄条）里定位默认收起：一行只留「别名 + 状态」，鼠标移上去再把定位摊开。
   420px 宽下常显定位会把每一行撑成两三行，一屏只能看四步。

   高度用 grid-template-rows 0fr→1fr 过渡：0fr 就是真正的 0 高，不用猜一个够大的
   max-height（内容短时会留一段空白），也不用 display:none↔block——那两个都不可过渡，
   卡片会在一帧内跳高，下面的行全被顶一下。 */
.is-panel .locator-reveal { display:grid; grid-template-rows:0fr; opacity:0; margin-top:0; }
.is-panel .locator-reveal-inner { min-height:0; overflow:hidden; }
.is-panel .locator-reveal .locator-code { display:block; max-height:64px; overflow:auto; }
.is-panel .step:hover .locator-reveal,
.is-panel .step:focus-within .locator-reveal { grid-template-rows:1fr; opacity:1; margin-top:2px; }
@media (prefers-reduced-motion: no-preference) {
  .is-panel .locator-reveal {
    transition:grid-template-rows .18s cubic-bezier(.2, .8, .3, 1),
               opacity .14s ease,
               margin-top .18s cubic-bezier(.2, .8, .3, 1);
  }
}
/* 操作条回到标题右侧同一行：正文占满剩余宽度，图标靠右。
   上移/下移删掉后，常驻的只剩 插入 / 编辑 / 解封 / 删除。 */
.step-actions { display:flex; flex-direction:row; align-items:center; gap:4px; flex-shrink:0; }
/* Element Plus 给相邻按钮各加 12px 外边距。工具栏早重置了，这里不重置的话，
   四个图标之间会白散出 36px——全是从标题那里抢来的。 */
.step-actions :deep(.el-button + .el-button) { margin-left:0; }
/* 执行前等待：平时只显示「⏱ 5s」，点时钟展开秒数输入，再点一次收回；
   展开时旁边给一个 × 直接取消等待。 */
.settle-ctrl { display:flex; align-items:center; gap:3px; flex:none; }
.settle-toggle { height:24px; width:24px; padding:0; color:var(--muted); }
.settle-toggle:hover { color:var(--accent); background:var(--accent-soft); }
.settle-toggle.is-on { color:var(--accent); }
.settle-value { padding:0 2px; border:0; background:none; color:var(--accent);
  font-size:11px; font-variant-numeric:tabular-nums; cursor:pointer; }
.settle-value:hover { text-decoration:underline; }
.settle-value:disabled { opacity:.6; cursor:default; }
.settle-input { width:58px; }
.settle-input :deep(.el-input__wrapper) { padding:0 6px; }
/* 「允许重试」：和时钟并排，样式刻意做成同一套，用户一眼知道是两个开关而不是两种东西 */
.retry-ctrl { display:flex; align-items:center; gap:3px; flex:none; }
.retry-toggle { height:24px; width:24px; padding:0; color:var(--muted); }
.retry-toggle:hover { color:var(--accent); background:var(--accent-soft); }
.retry-toggle.is-on { color:var(--accent); }
.retry-value { padding:0 2px; border:0; background:none; color:var(--accent);
  font-size:11px; font-variant-numeric:tabular-nums; cursor:pointer; }
.retry-value:hover { text-decoration:underline; }
.retry-value:disabled { opacity:.6; cursor:default; }
.retry-input { width:44px; }
.retry-input :deep(.el-input__wrapper) { padding:0 4px; }
.retry-times { font-size:10.5px; color:var(--muted); }
/* 定位预览：行内小准星，点一下在浏览器里把匹配元素全框出来并编号 */
.peek-btn { height:22px; width:22px; padding:0; margin-left:-2px; color:var(--muted); }
.peek-btn:hover { color:var(--accent); background:var(--accent-soft); }
/* 定位详情入口：紧挨着准星。准星=圈出来自己看，放大镜=给结论 + 逐条候选。 */
.loc-detail-btn { height:22px; width:22px; padding:0; margin-left:-4px; color:var(--muted); }
.loc-detail-btn:hover { color:var(--accent); background:var(--accent-soft); }
.chosen-warn { color:var(--warn); font-size:11.5px; font-weight:600; }
/* 中心被遮挡后自动上提过目标：不是错误，但用户该知道定位换了元素，否则看脚本会对不上。 */
.lifted-hint { color:var(--muted); font-size:11.5px; font-weight:600; border-bottom:1px dashed var(--line-ctl); cursor:help; }
.peek-panel {
  margin-top:8px; padding:9px 10px; border-radius:9px;
  background:var(--bg-card); border:1px solid var(--line-soft);
}
.peek-head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.peek-title { font-size:12.5px; color:var(--ink-2); }
.peek-desc {
  font-size:11px; color:var(--muted); background:var(--bg-card); border:1px solid var(--line-soft);
  border-radius:5px; padding:1px 5px; word-break:break-all;
}
.peek-close { margin-left:auto; height:20px; padding:0 4px; }
.peek-items { margin-top:7px; display:flex; flex-direction:column; gap:4px; }
.peek-item {
  display:flex; align-items:center; gap:8px; width:100%; text-align:left;
  padding:4px 8px; border-radius:7px; border:1px solid var(--line-soft); background:var(--bg-card);
  cursor:pointer; font-size:12px; color:var(--ink-2); font-family:inherit;
}
.peek-item:hover { border-color:var(--accent-line); background:var(--bg-card); }
.peek-item.is-active { border-color:var(--danger); background:var(--danger-soft); color:var(--danger); }
.peek-no {
  flex:none; width:16px; height:16px; border-radius:4px; background:var(--bg-sunken); color:var(--muted);
  font-size:10.5px; line-height:16px; text-align:center; font-weight:600;
}
.peek-item.is-active .peek-no { background:var(--danger); color:#fff; }
.peek-text { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.peek-hidden { flex:none; font-size:10.5px; color:var(--muted); }
.peek-more { margin-top:6px; font-size:11.5px; color:var(--muted); }

/* ===== 定位详情弹窗 =====
   单栏 520：结论一句话放最上面，下面是「采用的是哪条」，候选默认折叠。
   面板窗口常常只有 400~800px，两栏排版在这里会被挤成一条，所以不做左右分栏。
   宽度用 min(520px, 100vw - 24px) 写在 el-dialog 的 width 上——
   面板被拖到 460 时，弹窗得跟着收窄，不能横向溢出。 */
.ld-head { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }
.ld-title { font-size:14px; font-weight:600; color:var(--ink); }
.ld-step { font-size:11.5px; color:var(--muted); }
.ld-alias { font-size:12px; color:var(--ink-2); }
.ld-loading, .ld-error { padding:20px 0; text-align:center; font-size:12.5px; color:var(--muted); }
.ld-error { color:var(--danger); }
.ld-body { display:flex; flex-direction:column; gap:12px; }
.ld-verdict {
  display:flex; flex-direction:column; gap:3px; padding:9px 11px;
  border-radius:8px; border:1px solid var(--line-soft); background:var(--bg-sunken);
}
.ld-verdict-title { font-size:13px; font-weight:600; color:var(--ink); }
.ld-verdict-sub { font-size:11.5px; color:var(--muted); line-height:1.6; }
.ld-verdict.is-ok { border-color:color-mix(in srgb, var(--ok) 40%, transparent); background:var(--ok-soft); }
.ld-verdict.is-ok .ld-verdict-title { color:var(--ok); }
.ld-verdict.is-warn { border-color:color-mix(in srgb, var(--warn) 40%, transparent); background:var(--warn-soft); }
.ld-verdict.is-warn .ld-verdict-title { color:var(--warn); }
.ld-verdict.is-bad { border-color:color-mix(in srgb, var(--danger) 36%, transparent); background:var(--danger-soft); }
.ld-verdict.is-bad .ld-verdict-title { color:var(--danger); }
.ld-block { display:flex; flex-direction:column; gap:6px; min-width:0; }
.ld-label { font-size:11px; color:var(--faint); letter-spacing:.4px; }
.ld-code {
  font-family:var(--mono); font-size:11.5px; color:var(--ink-2);
  background:var(--bg-sunken); border:1px solid var(--line-soft); border-radius:6px;
  padding:7px 9px; word-break:break-all;
}
.ld-meta { font-size:11px; color:var(--muted); word-break:break-all; }
/* 定位里带着会变的数字：黄框，和「多命中」那种警告同一档语气，
   但不用红色——这条今天是对的，只是活不过数据更新。 */
.ld-warn {
  font-size:11.5px; line-height:1.7; color:var(--ink-2);
  background:color-mix(in srgb, var(--warn) 10%, transparent);
  border:1px solid color-mix(in srgb, var(--warn) 38%, transparent);
  border-radius:6px; padding:7px 9px; word-break:break-all;
}
.ld-toggle {
  display:inline-flex; align-items:center; gap:6px; align-self:flex-start;
  padding:0; border:0; background:none; color:var(--muted); font-size:11.5px;
  cursor:pointer; font-family:inherit;
}
.ld-toggle:hover { color:var(--accent); }
.ld-caret { font-size:10px; }
.ld-cands { display:flex; flex-direction:column; gap:4px; max-height:210px; overflow-y:auto; }
.ld-cand {
  display:flex; align-items:center; gap:7px; padding:5px 8px; width:100%;
  border-radius:6px; border:1px solid var(--line-soft); background:var(--bg-card);
  font-family:inherit; text-align:left; cursor:pointer;
}
/* 能点的候选：hover 才给反馈。不能点的（0 个 / 多个匹配）保持原样，
   免得看起来像「点了会有反应」。 */
.ld-cand:not(:disabled):hover { border-color:var(--accent-line); background:var(--accent-soft); }
.ld-cand:disabled { cursor:default; opacity:.72; }
.ld-cand.is-dead { opacity:.55; }
.ld-cand.is-picked { border-color:var(--accent); box-shadow:inset 0 0 0 1px var(--accent-soft); }
.ld-cands-hint {
  font-size:11px; color:var(--muted); line-height:1.6; padding:0 2px 2px;
}
/* AI 选取：放在候选表下方而不是表格里：它不是一条候选，只在手动点击时调用。 */
.ld-ai-row {
  display:flex; align-items:center; gap:10px; font-size:11.5px; color:var(--ink-2);
}
.ld-ai-text { flex:1; min-width:0; }
.ld-ai-actions { flex:none; display:flex; align-items:center; gap:6px; }
.ld-ai-btn {
  flex:none; padding:2px 10px; border-radius:6px; cursor:pointer; font-family:inherit;
  font-size:11.5px; color:var(--accent); background:var(--bg-card);
  border:1px solid var(--accent-line);
}
.ld-ai-btn:hover:not(:disabled) { background:var(--accent-soft); }
.ld-ai-btn:disabled { opacity:.5; cursor:not-allowed; }
.ld-ai-note {
  font-size:11px; line-height:1.6; color:var(--ink-2);
  padding:6px 8px; border-radius:6px; word-break:break-all;
  background:var(--accent-soft); border:1px solid var(--accent-line);
}
.ld-ai-note b { color:var(--accent); font-weight:600; }
.ld-cand-kind {
  flex:none; font-size:10.5px; color:var(--muted);
  background:var(--bg-sunken); border-radius:4px; padding:1px 5px;
}
/* 生成时到底用哪条——这一列整张表的意义所在，必须一眼能挑出来 */
.ld-cand.is-adopted { border-color:color-mix(in srgb, var(--accent) 45%, transparent); background:var(--accent-soft); }
.ld-cand-adopted {
  flex:none; font-size:10px; line-height:16px; padding:0 6px;
  color:var(--accent); border:1px solid color-mix(in srgb, var(--accent) 40%, transparent); border-radius:999px;
}
/* 手动指定的那条和自动采用的要在字面上分开：前者是用户拍的板，后者是程序挑的。 */
.ld-cand-adopted.is-manual { color:var(--ink-2); border-color:var(--line-ctl); }
.ld-cand-desc { flex:1; min-width:0; font-size:11px; color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
/* 候选列表里标出「这条含数字」：用户挑候选时能一眼避开会变的那条。 */
.ld-cand-vol {
  flex:none; font-size:10px; line-height:16px; padding:0 5px; color:var(--warn);
  border:1px solid color-mix(in srgb, var(--warn) 40%, transparent); border-radius:999px;
}
/* 组件库给的类名（v-field__input / el-input__inner）：能选，但它描述的是「这是个什么控件」，
   同一个弹窗里的几个输入框都叫这个名字，所以要标出来，别让人以为是业务自己的命名。 */
.ld-cand-vendor {
  flex:none; font-size:10px; line-height:16px; padding:0 5px; color:var(--muted);
  border:1px solid var(--line-ctl); border-radius:999px;
}
.ld-cand-count { flex:none; font-size:10.5px; color:var(--muted); }
.ld-cand-count.is-multi { color:var(--warn); font-weight:600; }
.ld-cand-count.is-zero { color:var(--faint); }
/* 多匹配的候选要明说「这行还能点」，否则用户看到「2 个」只会以为它不可选。 */
.ld-cand-multi {
  flex:none; font-size:10px; line-height:16px; padding:0 6px; color:var(--ink-2);
  border:1px dashed var(--line-ctl); border-radius:999px;
}
/* 展开出来的序号条：缩进对齐描述列，和上面那行候选连在一起读。 */
.ld-nth-picks {
  display:flex; flex-wrap:wrap; align-items:center; gap:5px;
  margin:0 0 3px 8px; padding:5px 8px; border-radius:7px;
  background:var(--bg-sunken); border:1px solid var(--line-soft);
}
.ld-nth-hint { font-size:11px; color:var(--muted); }
.ld-nth {
  min-width:24px; height:22px; padding:0 6px; border-radius:6px; cursor:pointer;
  border:1px solid var(--line-ctl); background:var(--bg-card);
  color:var(--ink-2); font-family:inherit; font-size:11.5px; font-variant-numeric:tabular-nums;
}
.ld-nth:hover { border-color:var(--accent-line); background:var(--accent-soft); }
.ld-nth.is-on { border-color:var(--accent); background:var(--accent-soft); color:var(--accent); font-weight:600; }
/* 正在页面上框着的那个：和「已采用」的实心样式分开，悬停只是预览、松开就没了。 */
.ld-nth.is-peek { border-color:var(--accent-line); background:var(--accent-soft); color:var(--ink); }
.ld-nth.is-on.is-peek { border-color:var(--accent); color:var(--accent); }
.ld-nth-more { font-size:10.5px; color:var(--faint); }
.ld-note {
  font-size:11.5px; color:var(--muted); line-height:1.7;
  border-top:1px solid var(--line-soft); padding-top:9px; word-break:break-all;
}
.ld-note b { color:var(--ink-2); font-weight:600; }

/* ===== 定位待确认卡片 =====
   固定在右上角：嵌入模式下正好压在编排栏上，被测页面里那些带编号的框一个都不挡。
   高度封顶 + 列表自己滚，匹配到几十个也不会把整屏吃掉。 */
/* 「定位待确认」弹窗：按下那一刻的截图 + 编号框。
   它是必选弹窗（没有关闭按钮、点遮罩和 Esc 都不关），所以标题区不需要 ×。 */
/* 「定位待确认」弹窗：左边是按下那一刻的截图，右边是候选列表。
   外壳用 styles/dialog.css 的 .dlg-split / .dlg-viewer / .dlg-panel，
   这里只管图和框，别另造一套边距。 */
/* 居中规则在 styles/dialog.css：遮罩层不是本组件的元素，
   scoped 选择器加不上 data-v，写在这里不会生效。 */
/* 高度跟着图走，不用 dialog.css 那个固定视口高度：
   横屏截图在固定 660 高的画布里只占 270，上下会空出两大块。 */
.loc-dialog .dlg-split { height: auto; }

/* 「已经有步骤」的选择弹窗：两个选项各带一句后果，别让人只看按钮名猜。 */
.sc-head { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }
.sc-title { font-size:15px; font-weight:500; color:var(--ink); }
.sc-sub { font-size:12px; color:var(--muted); }
.sc-body { display:flex; flex-direction:column; gap:9px; }
.sc-opt { display:flex; gap:10px; padding:11px 12px; border:1px solid var(--line-soft); border-radius:10px; background:var(--bg-sunken); }
.sc-dot { width:7px; height:7px; border-radius:50%; margin-top:6px; flex:none; }
.sc-dot.is-keep { background:var(--ok); }
.sc-dot.is-fresh { background:var(--danger); }
.sc-name { font-size:13px; font-weight:500; color:var(--ink); }
.sc-desc { margin-top:3px; font-size:12px; line-height:1.55; color:var(--muted); }
.sc-foot { display:flex; align-items:center; }
.sc-actions { margin-left:auto; display:flex; gap:8px; }
/* 保存弹窗：名字是唯一输入，副标题只交代「多少步 / 哪个站点」，不堆说明。 */
.sd-head { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }
.sd-title { font-size:15px; font-weight:500; color:var(--ink); }
.sd-sub { font-size:12px; color:var(--muted); }
.sd-label { font-size:12px; color:var(--muted); margin-bottom:6px; }
.sd-hint { margin-top:7px; font-size:11.5px; line-height:1.55; color:var(--faint); }
/* 宽窗里给图 1.75 份：1600 宽的帧缩到 ~700 才勉强能读表格；窄了就退回单列。
   写进 min-width 里，否则会盖掉 dialog.css 在 900 以下改成单列的那条。 */
@media (min-width: 981px) {
  .loc-dialog .dlg-split { grid-template-columns: minmax(0, 1.75fr) minmax(0, 1fr); }
  /* 放大后的面板窗口就是「一屏弹窗」，别再用通用弹窗那套 200px 预留：那套是给
     表单弹窗留键盘和错误提示的。这里留 156 就够标题 + 按钮，省下的 44 全给图——
     图是 16:10 的，高度每多 10px，能显示的画面宽就多 16px。 */
  .loc-dialog .dlg-split { height: clamp(400px, calc(100dvh - 156px), 760px); }
  .loc-dialog .dlg-panel { max-height: none; }
  /* 放大后的面板窗口高度就是屏幕工作区（这台机 783 CSS）。弹窗整体再兜一道上限：
     窗口被系统压矮时，footer 不该被顶到屏幕外面去。 */
  .loc-dialog { max-height: calc(100dvh - 16px); }
}
.loc-dialog .dlg-panel { max-height: min(660px, calc(100dvh - 210px)); }
/* 没图时左栏整块收起，列表占满：留一个空画布只会让人以为图没加载出来。 */
.loc-dialog .dlg-split.no-shot { grid-template-columns: minmax(0, 1fr); }
.loc-dialog .dlg-split.no-shot .dlg-viewer { display: none; }
/* 没图时只剩一句原因：给点内边距，否则窄屏下文字会贴着框线 */
.loc-dialog .dlg-stage-empty { padding: 18px; text-align: center; }

/* 图的宽高比由 --shot-ratio 决定（focusRect 的宽高比，不是整页的）。
   宽度同时受「可用宽度」和「高度预算」约束：取小的那个，图既不会被拉变形，也不会顶破弹窗。 */
.shot-stage {
  position: relative;
  width: 100%;
  max-width: calc((100dvh - 300px) * var(--shot-ratio, 1.6));
  aspect-ratio: var(--shot-ratio, 1.6);
  border: 1px solid var(--line-faint);
  border-radius: 8px;
  overflow: hidden;
  background: var(--bg-card);
}
/* 整张图放大后的那块，坐标系还是「整张图」：框的百分比定位一个字都不用改。
   百分比而不是 px，是因为画布宽度由 CSS 算，面板 600 和弹窗 900 拿不到同一个值。 */
.shot-inner {
  position: absolute;
  /* 「看整页 / 聚焦候选」切换时是平移+缩放，不是硬跳；150ms 够看清但不会拖泥带水 */
  transition: left .16s cubic-bezier(.3, .7, .3, 1), top .16s cubic-bezier(.3, .7, .3, 1),
              width .16s cubic-bezier(.3, .7, .3, 1), height .16s cubic-bezier(.3, .7, .3, 1);
}
.shot-stage img { display: block; width: 100%; height: 100%; user-select: none; }
/* 框按百分比定位，所以弹窗宽度变了、图片缩放变了都对得上 */
.shot-box {
  position:absolute; box-sizing:border-box; margin:0; padding:0;
  border:1.5px solid var(--accent); border-radius:5px; background:transparent;
  cursor:pointer; transition:background .14s ease, border-color .14s ease, opacity .14s ease;
}
.shot-box:hover { background:color-mix(in srgb, var(--accent) 18%, transparent); }
/* 悬停联动：指到哪个，其余的淡下去，A/B 两个框挨在一起时也不会看串 */
.shot-box.is-dim { opacity:.3; }
.shot-box.is-hover {
  border-width:2.5px; z-index:2;
  background:color-mix(in srgb, var(--accent) 16%, transparent);
}
/* 字母压在框的左上角做成实心小方块：细框在浅色页面上几乎看不见，
   有个实心块才能一眼数清「一共几个」 */
.shot-no {
  position:absolute; left:-1px; top:-1px; min-width:18px; height:18px;
  display:flex; align-items:center; justify-content:center;
  padding:0 5px; border-radius:4px 0 4px 0;
  background:var(--accent); color:var(--ink-inverse);
  font-family:var(--mono); font-size:11px; font-weight:600; line-height:1;
}
/* 上方有空位就把徽标挪到框外：压在框里那 18px 正好盖住元素开头的字 */
.shot-box.is-tag-out .shot-no { top:-19px; border-radius:4px 4px 4px 0; }
/* 录制时真正点的那一个：琥珀色，和「已选中」的实心蓝分开。
   底色只铺一层很淡的：铺满了会把元素本身的文字盖掉，那就等于没截。 */
.shot-box.is-origin { border-color:var(--warn); border-width:2px; background:color-mix(in srgb, var(--warn) 7%, transparent); }
.shot-box.is-origin .shot-no { background:var(--warn); }
.shot-box.is-picked { border-color:var(--accent); background:color-mix(in srgb, var(--accent) 22%, transparent); }
.shot-box.is-picked .shot-no { background:var(--accent); }

.shot-bar { display:flex; align-items:center; gap:10px; flex:none; }
.shot-tip { margin:0; flex:1; min-width:0; font-size:11.5px; line-height:1.6; color:var(--faint); }
.shot-tip b { color:var(--muted); font-weight:600; }
.shot-toggle {
  flex:none; padding:3px 9px; border-radius:6px; cursor:pointer;
  border:1px solid var(--line-soft); background:var(--bg-card);
  font:11.5px/1.5 var(--sans); color:var(--muted);
  transition:border-color .14s ease, color .14s ease;
}
.shot-toggle:hover { border-color:var(--accent-line); color:var(--accent); }
.loc-head-count { font-weight:400; color:var(--faint); }
.loc-gone { font-size:11.5px; color:var(--warn); display:flex; align-items:center; gap:5px; }
.loc-gone::before { content:''; width:5px; height:5px; border-radius:50%; background:var(--warn); }
.loc-noshot {
  margin:0 0 6px; padding:6px 9px; border-radius:7px; font-size:11.5px; line-height:1.55;
  color:var(--muted); background:var(--bg-sunken); border:1px solid var(--line-soft);
}

/* 候选：一行一张卡。字母 → 证件照 → 说明，三列对得齐齐的，扫一眼就能对上。 */
.loc-list { display:flex; flex-direction:column; gap:6px; }
.loc-item {
  display:flex; align-items:center; gap:10px; width:100%; flex:none;
  padding:8px 10px 8px 9px; border-radius:9px; border:1px solid var(--line-soft);
  background:var(--bg-card); text-align:left; font-family:inherit; cursor:pointer;
  transition:border-color .14s ease, background .14s ease;
}
.loc-item:hover, .loc-item.is-hover { border-color:var(--accent-line); }
.loc-item.is-picked {
  border-color:var(--accent); background:var(--accent-soft);
  box-shadow:inset 2px 0 0 var(--accent);
}
.loc-no {
  flex:none; width:20px; height:20px; border-radius:6px;
  background:var(--bg-sunken); color:var(--muted);
  font:600 11px/20px var(--mono); text-align:center;
}
.loc-item.is-picked .loc-no { background:var(--accent); color:#fff; }
/* 证件照：同一张截图按元素位置裁出来的小窗。元素在视口外就没有像素可裁，标「屏外」。 */
.loc-thumb {
  position:relative; flex:none; width:64px; height:40px; overflow:hidden;
  border-radius:6px; border:1px solid var(--line-soft); background:var(--bg-sunken);
}
.loc-thumb img { position:absolute; max-width:none; max-height:none; user-select:none; }
.loc-thumb-ring {
  position:absolute; box-sizing:border-box;
  border:1.5px solid var(--accent); border-radius:3px;
  /* 只描边不填色：填了就把缩略图里那点本来就不大的字盖住了 */
  background:transparent;
}
.loc-thumb.is-origin .loc-thumb-ring { border-color:var(--warn); }
.loc-thumb.is-off { display:flex; align-items:center; justify-content:center; border-style:dashed; }
.loc-thumb-off { font-size:10.5px; color:var(--faint); letter-spacing:.5px; }
.loc-main { flex:1; min-width:0; display:flex; flex-direction:column; gap:2px; }
.loc-text {
  font-size:13px; color:var(--ink); line-height:1.45;
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical;
  overflow:hidden; white-space:normal; word-break:break-word;
}
.loc-meta { display:flex; align-items:center; gap:8px; font-size:11.5px; color:var(--faint); }
.loc-origin { color:var(--warn); }
.loc-hidden { color:var(--muted); }
.loc-note { margin:6px 0 0; font-size:11.5px; line-height:1.5; color:var(--ok); }
/* 右侧的选中圆点：整行可点，但需要一个「已选中」的明确落点，光靠边框还不够 */
.loc-check {
  flex:none; width:16px; height:16px; border-radius:50%;
  border:1px solid var(--line-strong); box-sizing:border-box;
  transition:border .14s ease, background .14s ease;
}
.loc-item.is-picked .loc-check { border:5px solid var(--accent); }

/* 面板窗口窄的时候 dialog.css 会把左右改成上下，画布固定 280px。
   这里不能让画布撑满固定高度：聚焦后的截图是一条横带，撑满就会上下各留一大块灰。
   改成跟着图走，弹窗自己长高。 */
@media (max-width: 980px) {
  .loc-dialog .dlg-split {
    grid-template-columns: minmax(0, 1fr);
    /* 单列时上下两块加起来会超过 split 的固定高度：600 宽面板里实测弹窗 818，
       比 783 的屏幕还高，footer 直接被顶出屏幕。让内容区自己滚，标题和按钮留住。 */
    max-height: calc(100dvh - 190px);
    overflow-y: auto;
  }
  .loc-dialog .dlg-viewer {
    height: auto; border-right: 0; border-bottom: 1px solid var(--line-soft);
  }
  .loc-dialog .dlg-stage { flex: none; }
  .loc-dialog .dlg-panel { max-height: min(520px, calc(100dvh - 260px)); }
  .shot-stage { max-width: calc(320px * var(--shot-ratio, 1.6)); }
}

/* 删除常驻：常态灰色，悬停才转红——每行一个红图标太吵，但得随手能删 */
.recording-page .step-actions .step-delete-btn:not(.is-disabled) { color:var(--faint); }
.recording-page .step-actions .step-delete-btn:not(.is-disabled):hover { color:var(--danger); background:var(--danger-soft); }
/* 插入成功后闪一下，指认新步骤落在哪 */
.step.is-flash { animation:step-flash 1.1s ease; }
@keyframes step-flash {
  0%, 55% { background:var(--warn-soft); border-color:var(--warn-line); }
  100% { background:var(--bg-card); border-color:var(--line-soft); }
}
/* 收起后只剩铅笔与删除：行内边距收紧，省出的宽度都给步骤文字 */
.is-lean .step { gap:8px; padding:8px; }
/* 步骤行图标：24×24，三个图标合计 80px；标题拿回两百多像素 */
.recording-page .step-actions :deep(.el-button.is-text) { width:24px; height:24px; padding:0; border-radius:6px; }
.recording-page .step-actions :deep(.el-button.is-text .el-icon) { font-size:14px; }

/* 拖拽排序（sortablejs）：编号或标题都能按住拖。
   正常态不让 Sortable 挪 DOM：被拖那一行原地变淡、继续占着位置，列表一帧都不动，
   落点由一条绝对定位的线来标。这样长列表里不会「卡片掉下来」，也不会抖。 */
.step-no { cursor:grab; }
.step-no:active { cursor:grabbing; }
.step-main { cursor:grab; }
.step-ghost { opacity:.3; background:transparent; box-shadow:none; }
.step-ghost::before { display:none; }
/* 拖动期间不跟着鼠标给每一行上高亮：整列在动，扫过哪里亮哪里反而看不清落点。 */
.timeline.is-dragging .step:hover { background:transparent; box-shadow:none; }
.drop-line { position:fixed; height:3px; border-radius:2px;
  background:var(--accent); pointer-events:none; z-index:100001; }
.step-chosen { box-shadow:0 8px 22px rgba(16,24,40,.12); }
.step-drag { opacity:.95; }
/* fallback 拖拽的跟手克隆（挂在 body 上，Sortable 内联 opacity:.8 / zIndex:100000）：
   投影 + 描边让「被拎起来的这份」和原地占位的虚线框一眼分开 */
.step-fallback, .action-step-fallback {
  opacity:.96 !important;
  /* 卡片必须不透明：半透明时下面的行会透出来，跟手的那张看着像文字叠在旧卡片上。 */
  background:var(--bg-card);
  box-shadow:0 18px 40px rgba(16,24,40,.26), 0 0 0 1px var(--accent-line) !important;
  border-radius:10px;
}

/* 就地编辑 */
.step-editor { display:flex; flex-direction:column; gap:8px; }
/* 点击步骤的编辑卡：两行「标签 + 值 / 控件」，和上面的输入框编辑保持同样的节奏。
   标签列固定宽度，两个控件起点对齐，扫一眼就知道改的是哪一项。 */
.step-edit-click { display:flex; flex-direction:column; gap:8px; }
.step-edit-head { font-size:11.5px; color:var(--muted); letter-spacing:.02em; }
.step-edit-line { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.step-edit-k { flex:0 0 66px; font-size:12px; color:var(--muted); }
.step-edit-v { flex:1 1 auto; min-width:0; font-size:13px; color:var(--ink);
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.step-edit-settle { width:88px; flex:0 0 auto; }
.step-edit-unit { font-size:12px; color:var(--muted); }
.step-edit-hint { font-size:11.5px; color:var(--muted); }
/* 拾取中：这一行要能一眼看出「现在轮到你在页面上点」，所以用主色而不是灰字。 */
.step-edit-live { font-size:12px; color:var(--accent); background:var(--accent-soft);
  border-radius:999px; padding:1px 9px; white-space:nowrap; }
.step-editor-actions { display:flex; justify-content:flex-end; gap:8px; }
.kind-tag { flex-shrink:0; display:inline-flex; align-items:center; gap:3px; height:22px; padding:0 9px; border-radius:6px; font-size:12px; font-weight:700; }
.kind-icon { font-size:12px; }
.kind-primary { background:var(--accent-soft); color:var(--accent); }
.kind-success { background:var(--ok-soft); color:var(--ok); }
.kind-warning { background:var(--warn-soft); color:var(--warn); }
.kind-danger { background:var(--danger-soft); color:var(--danger); }
.kind-info { background:var(--bg-sunken); color:var(--muted); }
/* 接口步骤的标签是 HTTP 方法本身：等宽、全大写、比汉字窄一点，
   靠颜色分读/写——GET 蓝（只读）、POST 绿（新建）、PUT 黄（修改）、DELETE 红（删）。 */
.kind-method {
  padding:0 7px; font-size:10.5px; font-weight:700; letter-spacing:.04em;
  font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.kind-m-get { background:var(--accent-soft); color:var(--accent); }
.kind-m-post { background:var(--ok-soft); color:var(--ok); }
.kind-m-put { background:var(--warn-soft); color:var(--warn); }
.kind-m-delete { background:var(--danger-soft); color:var(--danger); }
.kind-m-other { background:var(--bg-sunken); color:var(--muted); }

/* 断言 / 等待 / 编辑 共用同一张表单卡：同样的宽度和虚线，
   插入和编辑之间只差标题文案与底部那颗按钮——两张卡看起来必须是同一件东西。
   落点是一个空 li，卡片的缩进对齐上面那一步的正文，让人看出「改的是这一步」。 */
.draft-card { margin-top:16px; border:1.5px dashed var(--accent-line); border-radius:14px; padding:16px; background:var(--bg-card); }
.draft-slot { list-style:none; padding:0; margin:0; }
/* 通栏：卡片和步骤列表同宽，左右不留白。
   以前是「左 46 / 右 8」——左边对齐上面那一步的正文，右边随手 8；结果整块偏右、
   表单还被挤窄。卡片自己有虚线边框，本来就是独立的一块，不必再跟着正文缩进。 */
.draft-slot .draft-card { margin:4px 0 14px; }
.draft-head { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:10px; }
/* 从行内「+」进来时标明锚点，和工具栏那三个按钮打开时的区别一眼可见 */
.draft-anchor { margin-right:auto; font-size:11.5px; color:var(--accent); background:var(--accent-soft); border-radius:999px; padding:2px 9px; white-space:nowrap; }
/* 标题左侧的强调条：一眼看出这是一张「正在编辑」的卡，而不是列表里的普通一行 */
.draft-accent { width:3px; height:14px; border-radius:2px; background:var(--accent, #4c7cf3); flex:none; }
.draft-title { font-size:14px; font-weight:700; color:var(--ink); margin-right:auto; }
.draft-nl { display:flex; gap:10px; align-items:flex-start; }
.draft-nl .el-textarea { flex:1; }
/* 固定等待没有可解析的内容：一行秒数，不占地方也不用解释 */
.sleep-row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
/* 滑块验证：一行选择器 + 一行参数，和固定等待的排版保持一致 */
.slider-body { display:flex; flex-direction:column; gap:8px; }
/* 说明文字缩进到输入框下方（68 标签 + 8 间距），别再顶着标签列写 */
.slider-body .field-hint { padding-left:76px; }
/* 提取变量：候选数字点选。13/67 里取哪个只有用户知道，所以不猜——列出来让他点。
   只有一个数字时不显示这一段，用一句 field-hint 说明「已自动选中」。 */
.capture-body { display:flex; flex-direction:column; gap:8px; }
.capture-picks { display:flex; flex-direction:column; gap:6px; }
.capture-hint { font-size:11.5px; color:var(--muted); }
.capture-chips { display:flex; flex-wrap:wrap; gap:6px; }
.capture-chip {
  display:inline-flex; align-items:baseline; gap:5px; height:24px; padding:0 9px;
  border:1px solid var(--line-field); border-radius:6px; background:var(--bg-card);
  font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12px;
  color:var(--ink-2); cursor:pointer;
  transition:border-color .14s ease, background .14s ease, color .14s ease;
}
.capture-chip i { font-style:normal; font-size:9.5px; color:var(--faint); }
.capture-chip:hover { border-color:var(--line-field-hover); }
.capture-chip.is-on { background:var(--accent-soft); border-color:var(--accent); color:var(--accent); }
.capture-chip.is-on i { color:var(--accent); opacity:.7; }
.field-hint.is-warn { color:var(--warn); }
.match-body { display:flex; flex-direction:column; gap:8px; margin-top:10px; }
/* 目标控件 / 导入的文件 这类「标签 + 输入框 + 按钮」的行。
   标签用固定列而不是自然宽度：「目标控件」4 字、「导入的文件」5 字，
   自然宽度会让两行输入框左缘差 12px，整张表看着歪。
   第三列 auto 让按钮贴着右边，输入框吃掉中间剩余宽度，几行的按钮右缘也就齐了。 */
.slider-field { display:grid; grid-template-columns:68px minmax(0,1fr) auto; align-items:center; column-gap:8px; }
/* 标签右对齐：几个表单的标签长短不一（「目标控件」「导入的文件」），
   左对齐时输入框起点会跟着飘，右对齐后所有输入框落在同一条竖线上。 */
.slider-field .poll-label { text-align:right; }
.slider-field .poll-label { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
/* grid 列已经限宽，但 el-input 内部默认 min-width:auto，长 placeholder 会顶破所在列 */
.slider-field .el-input { min-width:0; }
/* grid 的第三列是 auto，按钮按内容宽占位，不会被中间列挤掉 */
/* 等待秒数只占一小格，单位紧跟其后：第三列 auto 会把「秒」推到最右边，
   中间留一大片空白，看着像输入框没填完。 */
.slider-field .wait-inline { display:flex; align-items:center; gap:6px; }
.slider-field .wait-inline .el-input-number { width:118px; }
.slider-field .field-suffix { font-size:12px; color:var(--muted); }
.slider-body .poll-row { margin-top:2px; }
/* 隐藏的原生文件选择器：只用来触发浏览器的选文件，界面上由「选择文件」按钮代劳 */
.file-hidden { display:none; }
/* 文件操作的方向开关：导入 / 校验下载。选中态沿用提取变量候选芯片那套（浅蓝底 + 蓝边 + 蓝字），
   而不是「白底 + 投影」——草稿卡本身就是白底，白底药丸压在 #f2f5fa 上几乎看不出选没选。 */
.file-seg-row { display:flex; align-items:center; gap:8px; }
.file-seg { display:inline-flex; gap:2px; padding:2px; border-radius:8px; background:var(--bg-sunken); }
.file-seg-item { border:1px solid transparent; background:transparent; padding:4px 12px; border-radius:6px; font-size:12.5px; color:var(--muted); cursor:pointer; transition:background .14s ease, color .14s ease, border-color .14s ease; }
.file-seg-item:hover:not(:disabled):not(.is-on) { color:var(--ink); background:var(--bg-hover); }
.file-seg-item.is-on { background:var(--accent-soft); border-color:var(--accent); color:var(--accent); font-weight:600; }
/* 编辑态不允许换方向（等于换一种步骤类型），未选中的那侧淡出，当前方向仍然清楚 */
.file-seg-item:disabled { cursor:default; }
.file-seg-item:not(.is-on):disabled { opacity:.5; }
.sleep-label { font-size:13px; color:var(--ink-2); }
.sleep-unit { font-size:13px; color:var(--muted); }
.sleep-hint { margin-left:4px; font-size:12px; color:var(--muted); }
/* 等待加载：三档 + 一个超时。分段沿用配置卡的 cfg-seg，只是不再吃满整行 */
.ready-body { display:flex; flex-direction:column; gap:10px; }
.ready-seg { margin:0; align-self:flex-start; }
.ready-note { font-size:11.5px; line-height:1.6; color:var(--muted); }
.parsed-preview { margin-top:12px; padding:12px; border-radius:10px; background:var(--ok-soft); border:1px solid var(--ok-line); }
.parsed-line { display:flex; gap:10px; align-items:flex-start; font-size:13.5px; color:var(--ink); flex-wrap:wrap; }
.parsed-label { color:var(--ok); font-weight:700; flex-shrink:0; }
.parsed-text { min-width:0; word-break:break-word; }
/* 解析结果只是「填表来源」：用户改过表单就以表单为准，标签要说清楚，否则会以为插入的还是预览那条 */
.parsed-tag { flex-shrink:0; margin-left:auto; font-size:11.5px; color:var(--ok); background:var(--ok-soft); border-radius:999px; padding:2px 9px; }
.parsed-tag.dirty { color:var(--warn); background:var(--warn-soft); }
.form-grid { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); gap:10px; }
/* 表格行断言：窄面板里一行挤三件东西，只让期望值输入框收缩，下拉和删除按钮保持可点。 */
.row-assert { display:flex; flex-direction:column; gap:8px; margin-top:10px; }
.row-assert-error { font-size:12px; color:var(--danger); line-height:1.5; }
.row-cond { display:flex; flex-direction:column; gap:6px; min-width:0; }
.row-cond-line { display:flex; align-items:center; gap:6px; min-width:0; }
/* 自定义行号跟在三个单选按钮后面；窄面板放不下时 .poll-row 会换行，不挤成一团。 */
.row-scope-input { width:110px; flex:0 0 auto; }
.row-cond-col { width:104px; flex:0 0 auto; }
.row-cond-op { width:72px; flex:0 0 auto; }
.row-cond-line .el-input { flex:1 1 auto; min-width:0; }
/* 时间条件第二行：窄面板里自动换行，输入框只占自己需要的宽度。 */
.row-time { display:flex; align-items:center; flex-wrap:wrap; gap:4px 6px; padding:6px 8px; background:var(--bg-sunken); border-radius:6px; min-width:0; }
.row-time-mode { width:108px; flex:0 0 auto; }
.row-time-format { width:160px; flex:0 0 auto; }
.row-time-num { width:50px; flex:0 0 auto; }
.row-time-num .el-input__wrapper { padding:0 6px; }
.row-time-tz { width:98px; flex:0 0 auto; }
.row-time-label { font-size:11.5px; color:var(--ink-2); white-space:nowrap; }
.row-assert code { font-family:var(--mono); font-size:11.5px; background:var(--bg-sunken); padding:0 3px; border-radius:3px; }
/* 底栏：一条分隔线横在卡片底部，提示独占一行、按钮右对齐。
   以前提示和按钮挤在同一行，长句子被挤成两行，按钮还跟着错位。 */
.draft-actions { margin:14px -16px 0; padding:10px 16px 0; border-top:1px solid color-mix(in srgb, var(--ink) 10%, transparent); display:flex; flex-wrap:wrap; align-items:center; justify-content:flex-end; gap:8px; }
.draft-actions-hint { flex:1 0 100%; margin:0 0 2px; font-size:11.5px; line-height:1.5; color:var(--muted); }
/* 插入前验证：结论用「当前页面状态」这个词，避免和回放校验混为一谈 */
.verify-box { margin-top:12px; padding:10px 12px; border-radius:10px; background:var(--bg-card); border:1px solid var(--accent-line); }
.verify-box.ok { background:var(--ok-soft); border-color:var(--ok-line); }
.verify-box.bad { background:var(--warn-soft); border-color:var(--warn-line); }
/* 轮询等待既不是通过也不是失败：此刻不成立是它的常态，单独一档中性色 */
.verify-box.neutral { background:var(--bg-card); border-color:var(--accent-line); }
.verify-box.neutral .verify-dot { background:var(--accent); }
.verify-box.neutral .verify-title { color:var(--accent); }
.verify-box.neutral .verify-detail { color:var(--muted); }

/* 轮询等待参数 */
/* 高级区：默认收起，收起时靠右侧摘要说明「会不会等」 */
.advanced-box { margin-top:10px; border-radius:10px; border:1px solid var(--line-soft); background:var(--bg-card); transition:border-color .18s ease, background .18s ease; }
.advanced-box.is-on { border-color:var(--accent-line); background:var(--bg-card); }
.advanced-head { display:flex; align-items:center; gap:6px; padding:8px 10px; cursor:pointer; user-select:none; border-radius:10px; }
.advanced-head:hover { background:var(--bg-hover); }
/* 三角用边框画，不用 ▸ 字符：小字号下中文字体会把它渲染成一个点 */
.advanced-caret { flex:none; width:0; height:0; border-left:5px solid var(--faint); border-top:4px solid transparent; border-bottom:4px solid transparent; transition:transform .16s ease; }
.advanced-caret.is-open { transform:rotate(90deg); }
.advanced-title { font-size:12.5px; color:var(--ink-2); }
.advanced-box.is-on .advanced-title { color:var(--accent); font-weight:600; }
.advanced-summary { margin-left:auto; font-size:12px; color:var(--muted); }
.advanced-box.is-on .advanced-summary { color:var(--accent); }
.advanced-help { flex:none; display:inline-flex; align-items:center; justify-content:center; width:15px; height:15px; border-radius:50%; border:1px solid var(--line-field); color:var(--muted); font-size:10px; line-height:1; cursor:help; }
.advanced-help:hover { border-color:var(--accent); color:var(--accent); }
.advanced-body { padding:0 10px 10px; }
.advanced-tip { max-width:250px; line-height:1.65; }
.poll-row { display:flex; align-items:center; flex-wrap:wrap; gap:6px; }
.poll-row + .poll-row { margin-top:8px; }
.poll-row :deep(.el-checkbox) { margin-right:0; }
.poll-row :deep(.el-input-number) { width:92px; }
.poll-label { font-size:12px; color:var(--muted); }
.poll-unit { font-size:12px; color:var(--muted); }
.verify-head { display:flex; align-items:center; gap:8px; min-width:0; }
.verify-dot { flex:none; width:8px; height:8px; border-radius:50%; background:var(--warn); }
.verify-box.ok .verify-dot { background:var(--ok); }
.verify-title { flex:none; font-size:12.5px; font-weight:700; color:var(--ink-2); }
.verify-box.ok .verify-title { color:var(--ok); }
.verify-box.bad .verify-title { color:var(--warn); }
.verify-loc {
  flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  font-size:11px; color:var(--muted); background:var(--bg-card); border:1px solid var(--line-soft); border-radius:4px; padding:1px 5px;
}
.verify-close { flex:none; margin-left:auto; border:0; background:none; color:var(--muted); font-size:15px; line-height:1; cursor:pointer; padding:0 2px; }
.verify-close:hover { color:var(--ink-2); }
.verify-row { display:flex; gap:8px; margin-top:6px; font-size:12px; line-height:1.5; color:var(--ink-2); }
.verify-key { flex:none; width:30px; color:var(--muted); }
.verify-val { min-width:0; word-break:break-word; }
.verify-detail { margin-top:6px; font-size:12px; color:var(--warn); line-height:1.5; }
.verify-note { margin-top:8px; color:var(--muted); font-size:11.5px; line-height:1.55; }

/* 生成 */
.checklist { display:flex; flex-direction:column; gap:10px; margin-bottom:18px; }
/* 未停止录制时只留一行，别让 4 条「未满足」把整张卡撑高 */
.gen-compact { margin-bottom:14px; padding:10px 12px; border-radius:10px; background:var(--bg-card); color:var(--muted); font-size:13px; line-height:1.5; }
.gen-compact b { color:var(--accent); font-weight:700; }
.gen-compact-bad { color:var(--danger); }
.check { display:flex; align-items:flex-start; gap:10px; font-size:13px; color:var(--muted); line-height:1.5; }
.check-text { flex:1; min-width:0; }
/* 行内补救入口：不抢主行动的注意力，但要在这一行里够得着 */
.check-action { flex:none; margin:-4px -6px -4px 0; color:var(--accent); font-size:12px; }
.check-dot { flex-shrink:0; width:9px; height:9px; margin-top:6px; border-radius:50%; background:var(--bg-active); }
.check.ok { color:var(--ok); }
.check.ok .check-dot { background:var(--ok); }
.check.bad { color:var(--danger); }
.check.bad .check-dot { background:var(--danger); }
.check.warn { color:var(--warn); }
.check.warn .check-dot { background:var(--warn); }
/* 整宽主行动：唯一比标准按钮高的一处（独占一行，不与任何按钮并排），
   926px 宽下 36px 才有分量；32px 会显得像一条薄片。 */
.recording-page :deep(.el-button.generate-btn) { width:100%; height:36px; font-size:13.5px; border-radius:9px; }
/* 生成进度：占掉按钮那块位置，高度接近，切换时整张卡不跳 */
.gen-progress { padding:10px 12px 11px; border:1px solid var(--line-soft); border-radius:9px; background:var(--bg-card); }
.gen-progress-head { display:flex; align-items:baseline; gap:8px; margin-bottom:8px; }
.gen-progress-label { flex:1; min-width:0; font-size:13px; font-weight:600; color:var(--ink);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gen-progress-pct { flex:none; font-size:12.5px; font-weight:600; color:var(--accent); font-variant-numeric:tabular-nums; }
.gen-progress :deep(.el-progress-bar__outer) { background:var(--bg-sunken); }
.gen-progress-foot { display:flex; align-items:center; gap:8px; margin-top:8px; font-size:11.5px; color:var(--muted); }
.gen-progress-detail { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gen-progress-time { flex:none; font-variant-numeric:tabular-nums; }
.gen-cancel { flex:none; height:20px; padding:0 4px; margin-left:2px; font-size:11.5px; }
.gen-block-reason { display:flex; align-items:flex-start; gap:7px; margin-top:2px; color:var(--warn); font-size:12.5px; line-height:1.5; }
.gen-block-dot { flex-shrink:0; width:7px; height:7px; border-radius:50%; background:var(--warn); margin-top:6px; }
.gen-error { margin-top:14px; padding:12px; border-radius:10px; background:var(--danger-soft); color:var(--danger); font-size:13px; }
.gen-error-title { font-weight:700; }
.gen-error-list { margin:8px 0 0; padding-left:18px; font-size:12.5px; line-height:1.6; }
.gen-result { margin-top:14px; padding:12px; border-radius:10px; background:var(--ok-soft); }
.gen-result-title { color:var(--ok); font-weight:700; font-size:13.5px; }
/* 降级定位提示：绿底结果里嵌一块琥珀，别让「已写入」的绿色盖住风险 */
.gen-degraded { margin-top:10px; padding:9px 11px; border-radius:8px; background:var(--warn-soft); border:1px solid var(--warn-line); }
.gen-degraded-title { color:var(--warn); font-size:12.5px; font-weight:600; }
.gen-degraded ul { margin:6px 0 0; padding-left:16px; color:var(--warn); font-size:12px; line-height:1.65; }
/* 越界清单：路径要能看清，还原按钮贴在行尾，不挤成一大块。 */
.gen-outside-list { list-style:none; padding-left:0 !important; }
.gen-outside-list li { display:flex; align-items:center; gap:8px; }
.gen-outside-list code { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gen-outside-list .el-button { flex:none; height:20px; padding:0 4px; font-size:11.5px; }
.gen-outside-actions { display:flex; align-items:center; gap:8px; margin-top:8px; }
/* 平台辅助文件：不是问题，只是要让账目对得上，别用警告色 */
.gen-platform-files {
  margin-top:10px; padding:9px 11px; border-radius:8px;
  background:var(--bg-sunken); border:1px solid var(--line-soft);
}
.gen-platform-title { color:var(--ink-2); font-size:12.5px; font-weight:600; }
.gen-platform-files ul { margin:6px 0 0; padding-left:0 !important; list-style:none; }
.gen-platform-files li { display:flex; align-items:center; gap:8px; font-size:12px; color:var(--muted); }
.gen-platform-files code {
  flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  font:11.5px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.gen-file-state { flex:none; font-size:11px; color:var(--muted); }
/* 补充说明（目前是「滑块模型 xxx」）：独占一行，别把上面的路径挤窄 */
.gen-file-note { flex-basis:100%; font-size:11px; color:var(--faint); }
/* 跑不起来时把 Playwright 的原始输出露一截：多半是配置/依赖问题，藏起来反而没法自查 */
.gen-run-tail {
  margin:8px 0 0; padding:8px 10px; max-height:180px; overflow:auto;
  border-radius:6px; background:var(--bg-sunken); color:var(--muted);
  font:11.5px/1.55 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space:pre-wrap; word-break:break-all;
}

/* 回放校验结果：折叠时只占一行，结论先行 */
.gen-replay { margin-top:10px; padding:9px 11px; border-radius:8px; background:var(--bg-card); border:1px solid var(--line-soft); }
.gen-replay-head {
  display:flex; align-items:center; gap:7px; width:100%; padding:0; border:0;
  background:none; cursor:pointer; text-align:left; font:inherit;
}
.gen-replay-head:hover .gen-replay-toggle { text-decoration:underline; }
.gen-replay-dot { width:7px; height:7px; border-radius:50%; flex:none; background:var(--ok); }
.gen-replay-dot.bad { background:var(--danger); }
.gen-replay-title { color:var(--ink-2); font-size:12.5px; font-weight:600; }
.gen-replay-title.bad { color:var(--danger); }
.gen-replay-toggle { margin-left:auto; color:var(--accent); font-size:12px; }
.gen-replay-error { margin-top:6px; color:var(--danger); font-size:12px; line-height:1.6; word-break:break-all; }
.gen-replay-note { margin-top:6px; color:var(--muted); font-size:11.5px; line-height:1.55; }
.gen-replay-steps { margin:8px 0 0; padding:0; list-style:none; max-height:220px; overflow-y:auto; }
.gen-replay-steps li {
  display:flex; align-items:center; gap:7px; padding:5px 0; border-top:1px dashed var(--line-soft);
  font-size:11.5px; color:var(--muted); min-width:0; flex-wrap:wrap;
}
.gen-replay-steps li.bad { color:var(--danger); }
.gen-replay-no { flex:none; width:20px; color:var(--muted); font-variant-numeric:tabular-nums; }
.gen-replay-type { flex:none; width:52px; color:var(--muted); }
.gen-replay-alias { flex:none; max-width:110px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gen-replay-loc {
  flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  color:var(--ink-2); font-size:11px; background:var(--bg-sunken); padding:1px 5px; border-radius:4px;
}
.gen-replay-loc.is-empty { background:none; color:var(--faint); padding:1px 0; }
.gen-replay-nth { flex:none; color:var(--warn); }
.gen-replay-poll { flex:none; color:var(--accent); }
/* 文件摘要比定位串长，允许它吃掉剩余宽度并截断：完整内容在 title 里 */
.gen-replay-file { flex:1 1 120px; min-width:0; color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
/* 失败原因是整句，独占一行，否则会把定位挤成省略号 */
.gen-replay-why { flex-basis:100%; padding-left:27px; color:var(--danger); font-size:11.5px; line-height:1.5; }

/* ---- 任务书 ---- */
.plan-head-meta { color:var(--muted); font-size:11.5px; font-weight:400; }
/* 任务书入口：生成卡里只留一行状态。正文在浮层里读，长表格不该挤进 420px 的侧栏。 */
.plan-ready { display:flex; align-items:center; gap:10px; }
.plan-ready-main { flex:1; min-width:0; }
.plan-ready-title { color:var(--ink); font-size:12.5px; font-weight:600; }
.plan-ready-sub {
  margin-top:3px; color:var(--muted); font-size:11.5px; line-height:1.5;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}
/* 失败态：和「任务书已就绪」同一行高，只把点换成感叹号、加一个原因行。
   重试按钮直接在这儿，不用先点进浮层——那一步正是原来缺的出口。 */
.plan-fail { display:flex; align-items:center; gap:8px; }
.plan-fail-mark {
  flex:none; width:16px; height:16px; border-radius:50%; display:flex;
  align-items:center; justify-content:center; background:var(--danger-soft);
  color:var(--danger); font-size:11px; font-weight:800;
}
.plan-fail-main { flex:1; min-width:0; }
.plan-fail-title { color:var(--danger); font-size:12.5px; font-weight:600; }
.plan-fail-why {
  margin-top:2px; color:var(--ink-2); font-size:11.5px; line-height:1.5;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}

/* 任务书浮层：左边通读、右边拍板。
   遮罩 z-index 取 1900——高于页面里所有自绘元素（导航 100、定位提示 60），
   低于 Element 的弹层（2000 起），意见弹窗和 toast 才能正常盖在它上面。 */
.plan-sheet-mask {
  position:fixed; inset:0; z-index:1900; display:flex; align-items:center; justify-content:center;
  padding:22px; background:rgba(16,24,40,.44);
}
.plan-sheet {
  display:flex; flex-direction:column; width:min(1120px,96vw); height:min(880px,92vh);
  overflow:hidden; background:var(--bg-card); border-radius:16px;
  box-shadow:0 24px 64px rgba(16,24,40,.26);
}
.plan-sheet-head {
  flex:none; display:flex; align-items:center; gap:10px; padding:12px 16px;
  border-bottom:1px solid var(--line-soft); background:var(--bg-card);
}
.plan-sheet-tip { margin-left:auto; color:var(--muted); font-size:11.5px; }
.chip-warn {
  padding:1px 7px; border-radius:5px; background:var(--danger-soft);
  color:var(--danger); font-size:10.5px;
}
.plan-sheet-close {
  flex:none; margin-left:auto; width:28px; height:28px; padding:0; border:0; border-radius:8px;
  background:transparent; color:var(--muted); font-size:13px; line-height:1; cursor:pointer;
}
.plan-sheet-close:hover { background:var(--bg-sunken); color:var(--ink); }

/* 目录 + 正文：单栏阅读，决策收在页脚一条。 */
.plan-sheet-body { flex:1; min-height:0; display:grid; grid-template-columns:180px minmax(0,1fr); }
.plan-outline {
  min-height:0; overflow-y:auto; padding:18px 10px;
  border-right:1px solid var(--line-faint); background:var(--bg-card);
  display:flex; flex-direction:column; gap:2px;
}
.plan-outline-item {
  display:flex; align-items:center; gap:7px; width:100%; padding:6px 9px;
  border:0; border-radius:7px; background:transparent; color:var(--muted);
  font-family:var(--sans); font-size:11.5px; line-height:1.6; text-align:left; cursor:pointer;
}
.plan-outline-item:hover { background:var(--bg-sunken); color:var(--ink-2); }
.plan-outline-item.is-on { background:var(--accent-soft); color:var(--accent-ink); font-weight:600; }
.plan-outline-no { flex:none; font-family:var(--mono); font-size:9.5px; color:var(--faint); }
.plan-outline-item.is-on .plan-outline-no { color:var(--accent-ink); }
.plan-outline-label { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.plan-outline-count { flex:none; font-size:10px; color:var(--faint); font-variant-numeric:tabular-nums; }
.plan-outline-count.is-warn { color:var(--warn); }

.plan-doc { min-height:0; overflow-y:auto; padding:26px 40px 40px; scroll-behavior:smooth; }
.plan-sec { max-width:700px; margin:0 auto; }
.plan-h {
  display:flex; align-items:baseline; gap:8px; margin:26px 0 10px;
  font-size:13px; font-weight:650; color:var(--ink);
}
.plan-sec:first-of-type .plan-h { margin-top:0; }
.plan-h-no { font-family:var(--mono); font-size:10px; color:var(--faint); font-weight:400; }
.plan-h-hint { margin-left:auto; font-size:10.5px; color:var(--faint); font-weight:400; }
.plan-h-hint.is-warn { color:var(--warn); }

.plan-fields { display:grid; grid-template-columns:64px minmax(0,1fr); gap:7px 14px; margin:0; font-size:12.5px; }
.plan-fields dt { color:var(--muted); font-size:11.5px; line-height:1.7; }
.plan-fields dd { margin:0; color:var(--ink-2); line-height:1.7; word-break:break-word; }
.plan-style-note { margin:10px 0 0; color:var(--muted); font-size:11.5px; line-height:1.75; }
.plan-empty { margin:0 0 10px; color:var(--muted); font-size:12px; line-height:1.75; }

/* 目标与边界 */
.plan-goal { margin:0 0 12px; color:var(--ink-2); font-size:13px; line-height:1.8; }
.plan-notdoing { display:flex; gap:10px; padding:9px 11px; border-radius:8px; background:var(--bg-sunken); }
.plan-notdoing-title { flex:none; color:var(--muted); font-size:11.5px; line-height:1.75; }
.plan-notdoing-list { margin:0; padding-left:16px; color:var(--ink-2); font-size:12px; line-height:1.8; }

/* 改动清单：新建/覆盖/按需更新三档，覆盖已有文件时用 warn 色提醒 */
.plan-filelist { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:6px; }
.plan-file {
  display:flex; align-items:flex-start; gap:9px; padding:8px 10px;
  border:1px solid var(--line-faint); border-radius:8px; background:var(--bg-card);
}
.plan-file-state {
  flex:none; min-width:46px; padding:1px 6px; border-radius:5px;
  font-size:10.5px; line-height:1.7; text-align:center; white-space:nowrap;
}
.plan-file-state.is-create { color:var(--ok); background:var(--ok-soft); }
.plan-file-state.is-overwrite { color:var(--warn); background:rgba(180,83,9,.12); }
.plan-file-state.is-update { color:var(--accent-ink); background:var(--accent-soft); }
.plan-file-body { flex:1; min-width:0; display:flex; flex-direction:column; gap:2px; }
.plan-file-path { font-family:var(--mono); font-size:11.5px; color:var(--ink); word-break:break-all; }
.plan-file-why { color:var(--muted); font-size:11px; line-height:1.6; }
.plan-file-actual { flex:none; font-size:10.5px; color:var(--ok); white-space:nowrap; }
.plan-file-actual.is-missing { color:var(--warn); }
.plan-file-actual.is-unchanged { color:var(--muted); }
.plan-file-hint { margin:8px 0 0; color:var(--faint); font-size:11px; line-height:1.7; }

/* 验收命令：命令本身要能一眼复制走 */
.plan-cmd {
  margin-bottom:10px; padding:9px 11px;
  border:1px solid var(--line-faint); border-radius:8px; background:var(--bg-sunken);
}
.plan-cmd-head { display:flex; align-items:center; gap:8px; margin-bottom:5px; }
.plan-cmd-label { color:var(--ink-2); font-size:11.5px; font-weight:600; }
.plan-cmd-copy {
  margin-left:auto; padding:1px 7px; border:1px solid var(--line-faint); border-radius:5px;
  background:var(--bg-card); color:var(--muted); font-size:10.5px; cursor:pointer;
}
.plan-cmd-copy:hover { color:var(--accent-ink); border-color:var(--accent-line); }
.plan-cmd-text {
  display:block; padding:6px 8px; border-radius:6px; background:var(--bg-card);
  font-family:var(--mono); font-size:11.5px; color:var(--ink);
  white-space:pre-wrap; word-break:break-all;
}
.plan-cmd-note { margin-top:5px; color:var(--muted); font-size:11px; line-height:1.6; }

.plan-steplist { list-style:none; margin:0; padding:0; border-top:1px solid var(--line-faint); }
.plan-steplist-item {
  display:flex; align-items:flex-start; gap:12px; padding:10px 4px;
  border-bottom:1px solid var(--line-faint);
}
.plan-steplist-no {
  flex:none; width:22px; font-family:var(--mono); font-size:10.5px;
  color:var(--faint); line-height:1.9; font-variant-numeric:tabular-nums;
}
.plan-steplist-text { flex:1; min-width:0; font-size:12.5px; line-height:1.7; color:var(--ink-2); }
.plan-step-flag {
  margin-left:6px; padding:1px 5px; border-radius:4px;
  background:var(--accent-soft); color:var(--accent-ink); font-size:10px;
}
.plan-step-note-badge {
  flex:none; width:18px; height:18px; margin-top:3px; padding:0; border:0; border-radius:50%;
  background:var(--accent); color:#fff; font-size:10px; line-height:18px; cursor:pointer;
  font-variant-numeric:tabular-nums;
}

.plan-risklist { list-style:none; margin:0; padding:0; }
.plan-risklist li {
  display:flex; gap:8px; padding:6px 0; font-size:12.5px; line-height:1.7; color:var(--ink-2);
}
.plan-riskdot { flex:none; width:5px; height:5px; margin-top:8px; border-radius:50%; background:var(--warn); }
.plan-riskdot.is-plain { background:var(--faint); }
.plan-need-reason { color:var(--muted); }

.plan-notelist { list-style:none; margin:0 0 10px; padding:0; display:flex; flex-direction:column; gap:8px; }
.plan-notecard {
  padding:9px 11px; border:1px solid var(--line-soft); border-radius:9px;
  background:var(--bg-card); transition:background .2s ease, border-color .2s ease;
}
.plan-notecard.is-flash { background:var(--accent-soft); border-color:var(--accent-line); }
.plan-notecard-head { display:flex; align-items:center; gap:8px; margin-bottom:5px; }
.plan-note-anchor {
  padding:1px 5px; border-radius:4px; background:var(--accent-soft);
  color:var(--accent-ink); font-size:10px;
}
.plan-note-del {
  margin-left:auto; padding:0; border:0; background:none;
  color:var(--faint); font-size:11px; cursor:pointer;
}
.plan-note-del:hover { color:var(--danger); }
.plan-add-note {
  padding:0; border:0; background:none; color:var(--accent-ink);
  font-family:var(--sans); font-size:11.5px; cursor:pointer;
}
.plan-add-note:hover { text-decoration:underline; }

/* 页脚决策条：读到第几步都能直接执行。 */
.plan-doc-foot {
  flex:none; padding:10px 16px 12px;
  border-top:1px solid var(--line-soft); background:var(--bg-card);
}
.plan-suggest-bar {
  display:flex; align-items:center; gap:10px; margin-bottom:9px; padding:7px 10px;
  border:1px solid var(--warn-line); border-radius:8px; background:var(--warn-soft);
  color:var(--warn); font-size:11.5px;
}
.plan-suggest-bar > span { flex:1; min-width:0; }
/* 规划进度：贴在决策条上方。任务书是全屏浮层，左侧面板那根进度条看不见，
   这里给出阶段、百分比、已用时间与三段步骤（对应后端 prepare / planning / done）。 */
.plan-run-progress { padding:7px 14px 9px; border-bottom:1px solid var(--line-faint); }
/* 错误块里那块不带底边：它下面紧接着就是「重试规划 / 关掉」按钮 */
.plan-run-progress.is-in-error { padding:0; border:0; margin:2px 0 12px; }
.plan-run-head { display:flex; align-items:center; gap:8px; margin-bottom:7px; }
.plan-run-label {
  flex:1; min-width:0; font-size:12px; color:var(--ink-2);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
}
.plan-run-pct {
  flex:none; font-size:12px; font-weight:600; color:var(--accent-ink);
  font-variant-numeric:tabular-nums;
}
.plan-run-time { flex:none; font-size:11px; color:var(--faint); font-variant-numeric:tabular-nums; }
.plan-run-cancel {
  flex:none; border:0; background:none; padding:0 2px; font:inherit;
  font-size:11.5px; color:var(--muted); cursor:pointer;
}
.plan-run-cancel:hover { color:var(--accent); }
/* 自绘细条：4px，颜色跟主题的强调蓝走，不依赖 Element 的进度条主题 */
.plan-run-track { height:4px; border-radius:2px; background:var(--bg-sunken); overflow:hidden; }
.plan-run-fill {
  height:100%; border-radius:2px; background:var(--accent);
  transition:width .3s ease;
}
.plan-run-steps {
  display:flex; align-items:center; gap:6px; margin-top:8px;
  font-size:11px; color:var(--faint);
}
.plan-run-step { display:inline-flex; align-items:center; gap:5px; }
.plan-run-step + .plan-run-step::before { content:'›'; margin-right:1px; color:var(--faint); }
.plan-run-dot { width:5px; height:5px; border-radius:50%; background:currentColor; opacity:.45; }
.plan-run-step.is-on { color:var(--accent-ink); }
.plan-run-step.is-on .plan-run-dot { background:var(--accent); opacity:1; }
.plan-run-step.is-done { color:var(--ok); }
.plan-run-step.is-done .plan-run-dot { background:var(--ok); opacity:1; }

.plan-foot-row { display:flex; align-items:center; gap:14px; flex-wrap:wrap; }
.plan-foot-target { display:flex; align-items:center; gap:8px; flex:1; min-width:0; }
.plan-foot-label { flex:none; color:var(--muted); font-size:10.5px; }
.plan-foot-path {
  flex:1; min-width:0; display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  padding:0; background:none; font-family:var(--mono); font-size:11px; color:var(--ink-2);
}
.plan-foot-pick {
  flex:none; display:inline-flex; align-items:center; gap:4px;
  height:22px; padding:0 8px; border-radius:6px;
  border:1px solid var(--line-soft); background:none;
  font:inherit; font-size:10.5px; color:var(--muted); cursor:pointer;
  transition:background .14s ease, color .14s ease, border-color .14s ease;
}
.plan-foot-pick:hover:not(:disabled) {
  color:var(--accent); border-color:var(--accent-line); background:var(--accent-soft);
}
.plan-foot-pick:disabled { color:var(--faint); cursor:default; }
.plan-foot-pick:focus-visible { outline:2px solid var(--focus-ring); outline-offset:1px; }
.plan-foot-actions { display:flex; align-items:center; gap:8px; flex:none; }
.plan-foot-hint { color:var(--muted); font-size:10.5px; }
.plan-foot-reason { margin-top:6px; color:var(--muted); font-size:10.5px; line-height:1.6; }

/* 浮层顶部的失败横幅：只在「重新规划失败、上一版任务书还在」时出现，
   所以它必须让位给正文——一条窄条就够，不要占掉半屏。 */
.plan-sheet-error { flex:none; padding:12px 20px; background:var(--bg-card); border-bottom:1px solid var(--line-soft); }
.plan-error-card {
  width:100%; height:max-content; padding:12px 14px;
  border:1px solid var(--line-soft); border-radius:12px; background:var(--bg-sunken);
}
.plan-error-head { display:flex; align-items:center; gap:9px; }
.plan-error-mark {
  flex:none; width:16px; height:16px; border-radius:50%; display:flex;
  align-items:center; justify-content:center; background:var(--danger-soft);
  color:var(--danger); font-size:11px; font-weight:800;
}
.plan-error-title { color:var(--danger); font-size:12.5px; font-weight:600; }
.plan-error-why { margin:7px 0 0; color:var(--ink-2); font-size:12px; line-height:1.65; word-break:break-word; }
.plan-error-list {
  margin:7px 0 0; padding-left:16px; max-height:76px; overflow-y:auto;
  color:var(--muted); font-size:11.5px; line-height:1.65;
}
.plan-error-acts { display:flex; justify-content:flex-end; gap:8px; margin-top:10px; }

/* ---- 失败详情对话框 ----
   这个壳只回答一件事：这次为什么没生成出任务书。
   结构：标题（说状态）→ 主因（整屏唯一的大字 + 一条 3px 竖线）→ 明细 → 下一步 → 按钮。
   红色只给竖线和感叹号；原因、明细都用正文色，失败说明才读得进去。
   按钮规范靠挂 ui-buttons 类继承 styles/buttons.css（浮层被 teleport，不在页面容器里）。 */
.fail-dialog {
  display:flex; flex-direction:column; width:min(520px,94vw); max-height:min(660px,88vh);
  overflow:hidden; background:var(--bg-raised);
  border:1px solid var(--line-card-soft); border-radius:var(--radius-card);
  box-shadow:var(--shadow-dialog);
}
.fail-head { flex:none; display:flex; align-items:center; padding:15px 14px 11px 20px; }
.fail-head-title { font-size:14px; font-weight:600; color:var(--ink); }
.fail-close {
  margin-left:auto; width:26px; height:26px; padding:0; border:0; border-radius:7px;
  background:none; color:var(--muted); font-size:13px; line-height:1; cursor:pointer;
  transition:background .14s ease, color .14s ease;
}
.fail-close:hover { background:var(--bg-hover); color:var(--ink); }
.fail-body { flex:1; min-height:0; overflow-y:auto; padding:2px 20px 6px; }

/* 主因：一条 3px 竖线贴着三行文字，是整屏唯一的红。
   线用伪元素而不用子元素——子元素会被 flex 拉成整块高度，一直落到分隔线上。 */
.fail-cause { position:relative; padding:1px 0 18px 15px; border-bottom:1px solid var(--line-faint); }
.fail-cause::before {
  content:''; position:absolute; left:0; top:3px; bottom:21px;
  width:3px; border-radius:2px; background:var(--danger);
}
.fail-cause-text { margin:0; font-size:16px; font-weight:600; line-height:1.5; color:var(--ink); word-break:break-word; }
.fail-cause-meta {
  margin:8px 0 0; font-family:var(--mono); font-size:11px; line-height:1.6;
  color:var(--muted); word-break:break-all;
}

.fail-block { padding-top:16px; }
.fail-label { font-size:11px; color:var(--muted); }
.fail-detail-list { margin:8px 0 0; padding:0; list-style:none; max-height:130px; overflow-y:auto; }
.fail-detail-list li {
  padding:7px 10px; border-radius:8px; background:var(--bg-sunken);
  color:var(--ink-2); font-family:var(--mono); font-size:11.5px; line-height:1.6;
  word-break:break-all;
}
.fail-detail-list li + li { margin-top:6px; }
.fail-tips { margin:7px 0 0; padding:0; list-style:none; }
.fail-tips li { position:relative; padding-left:13px; color:var(--ink-2); font-size:12.5px; line-height:1.8; }
.fail-tips li::before { content:'·'; position:absolute; left:3px; color:var(--faint); }

.fail-run {
  display:flex; align-items:center; gap:9px; margin-top:14px; padding:9px 11px;
  border-radius:8px; background:var(--bg-sunken); font-size:11.5px; color:var(--ink-2);
}
.fail-run-track { flex:1; height:3px; border-radius:2px; background:var(--line-soft); overflow:hidden; }
.fail-run-fill { display:block; height:100%; background:var(--accent); transition:width .4s ease; }
.fail-run-pct { font-family:var(--mono); color:var(--muted); }
.fail-run-cancel { padding:0; border:0; background:none; color:var(--accent-ink); font:inherit; cursor:pointer; }

.fail-foot {
  flex:none; display:flex; align-items:center; gap:8px;
  padding:13px 16px 14px 20px; border-top:1px solid var(--line-faint);
}
.fail-foot-hint { margin-right:auto; font-size:11px; color:var(--muted); }

.plan-sheet code, .plan-doc-foot code, .plan-suggest-bar code {
  padding:1px 5px; border-radius:4px; background:var(--bg-sunken);
  color:var(--ink-2); font-size:11px; word-break:break-all;
}
.plan-path-badge {
  flex:none; padding:1px 6px; border-radius:4px; background:var(--accent-soft);
  color:var(--accent); font-size:10.5px; font-weight:500;
}
.plan-target-error { margin-top:5px; color:var(--danger); font-size:11.5px; }
.plan-target-changed {
  margin-top:6px; padding:6px 9px; border:1px solid var(--warn-line); border-radius:7px;
  background:var(--warn-soft); color:var(--warn); font-size:11.5px; line-height:1.6;
}
.plan-reuse { margin:0; padding:0; list-style:none; }
.plan-reuse li { padding:6px 0; border-top:1px solid var(--line-faint); font-size:12px; }
.plan-reuse li:first-child { border-top:0; padding-top:0; }
.plan-reuse-file { margin-left:6px; color:var(--muted); font-size:11px; }
.plan-reuse-use {
  display:block; margin-top:3px; color:var(--muted); font-size:11px;
  line-height:1.6; white-space:pre-wrap; word-break:break-all;
}
.plan-quote {
  margin-bottom:5px; padding-left:7px; border-left:2px solid var(--line-field);
  color:var(--muted); font-size:11.5px; line-height:1.6; word-break:break-all;
}
.plan-note-body { color:var(--ink-2); font-size:12px; line-height:1.65; white-space:pre-wrap; }
.plan-actions { display:flex; justify-content:flex-end; gap:8px; margin-top:12px; }
.plan-stale {
  max-width:700px; margin:0 auto 12px; padding:8px 10px; border:1px solid var(--danger-line);
  border-radius:8px; background:var(--danger-soft); color:var(--danger); font-size:12px; line-height:1.6;
}

/* 窗口不够宽（嵌入 / 被并排挤窄）时收起目录，正文占满。 */
@media (max-width: 900px) {
  .plan-sheet-mask { padding:10px; }
  .plan-sheet { width:96vw; height:96vh; border-radius:12px; }
  .plan-sheet-body { grid-template-columns:1fr; }
  .plan-outline { display:none; }
  .plan-doc { padding:18px 20px 28px; }
  .plan-sheet-tip { display:none; }
  .plan-sheet-head { padding:10px 12px; }
  .plan-foot-hint { display:none; }
}

/* ---- 选文意见气泡 ---- */
.note-pop {
  position:fixed; z-index:3100; width:340px; border-radius:12px;
  background:var(--bg-card); border:1px solid var(--line-soft);
  box-shadow:0 18px 44px -14px rgba(16,24,40,.32);
}
.note-pop::before {
  content:''; position:absolute; left:34px; top:-6px; width:11px; height:11px;
  background:var(--bg-card); border-left:1px solid var(--line-soft);
  border-top:1px solid var(--line-soft); transform:rotate(45deg);
}
.note-pop.is-above::before {
  top:auto; bottom:-6px; border-left:0; border-top:0;
  border-right:1px solid var(--line-soft); border-bottom:1px solid var(--line-soft);
}
.note-pop-head { position:relative; display:flex; align-items:center; gap:8px; padding:10px 12px 0; }
.note-pop-title { color:var(--ink); font-size:11.5px; font-weight:600; }
.note-pop-close {
  margin-left:auto; padding:0; border:0; background:none;
  color:var(--faint); font-size:11px; cursor:pointer;
}
.note-pop-close:hover { color:var(--ink-2); }
.note-pop-quote {
  position:relative; max-height:34px; overflow:hidden; margin:8px 12px 0; padding-left:8px;
  border-left:2px solid var(--accent-line); color:var(--muted); font-size:11px; line-height:1.6;
}
.note-pop-input {
  /* 必须 border-box：这里没有全局盒模型重置，content-box 下 calc 出来的宽度不含 padding
     和边框，输入框会从卡片右侧探出 7px（连聚焦光圈一起露出卡片外）。 */
  position:relative; display:block; box-sizing:border-box;
  width:calc(100% - 24px); height:94px; margin:8px 12px 0;
  padding:7px 9px; border:1px solid var(--line-field); border-radius:8px;
  background:var(--bg-card); color:var(--ink-2); font-family:var(--sans);
  font-size:12px; line-height:1.6; resize:none;
}
.note-pop-input:focus { outline:none; border-color:var(--accent-line); box-shadow:0 0 0 3px rgba(0,113,227,.08); }
.note-pop-input::placeholder { color:var(--faint); }
.note-pop-foot { position:relative; display:flex; align-items:center; gap:6px; padding:8px 12px 10px; }
.note-pop-count { margin-right:auto; color:var(--faint); font-size:10px; font-variant-numeric:tabular-nums; }

/* ---- 执行进度弹窗 ---- */
.emit-modal-mask {
  position:fixed; inset:0; z-index:3200; display:flex; align-items:center; justify-content:center;
  padding:22px; background:rgba(16,24,40,.44);
}
.emit-modal {
  display:flex; flex-direction:column; width:min(640px, calc(100vw - 24px));
  max-height:min(86vh, 760px); overflow:hidden; border-radius:16px;
  background:var(--bg-card); box-shadow:0 24px 64px rgba(16,24,40,.26);
}
.emit-modal-head { flex:none; display:flex; align-items:center; gap:10px; padding:15px 18px 4px; }
.emit-modal-title { color:var(--ink); font-size:15px; font-weight:650; }
.emit-modal-meta {
  margin-left:auto; color:var(--muted); font-size:11.5px; font-variant-numeric:tabular-nums;
}
.emit-modal-close {
  flex:none; width:26px; height:26px; padding:0; border:0; border-radius:7px;
  background:transparent; color:var(--muted); font-size:12px; cursor:pointer;
}
.emit-modal-close:hover { background:var(--bg-sunken); color:var(--ink); }
.emit-modal-sub {
  flex:none; padding:0 18px 12px; border-bottom:1px solid var(--line-faint);
  color:var(--muted); font-size:11.5px; line-height:1.6; word-break:break-all;
}
.emit-modal-sep { margin:0 6px; color:var(--faint); }
.emit-modal-body { flex:1; min-height:0; overflow-y:auto; padding:12px 18px 4px; }

.emit-flow { list-style:none; margin:0; padding:0; }
.emit-stage { display:flex; align-items:flex-start; gap:11px; padding:8px 0; }
.emit-stage-dot {
  flex:none; width:19px; height:19px; margin-top:1px; border-radius:50%;
  border:1px solid var(--line-field); background:var(--bg-card); color:var(--faint);
  font-size:10px; display:flex; align-items:center; justify-content:center;
}
.emit-stage.is-done .emit-stage-dot { background:var(--ok-soft); border-color:var(--ok-line); color:var(--ok); }
.emit-stage.is-running .emit-stage-dot { border-color:var(--accent); }
.emit-stage.is-failed .emit-stage-dot { background:var(--danger-soft); border-color:var(--danger); color:var(--danger); }
.emit-stage.is-pending { opacity:.55; }
.emit-stage-main { flex:1; min-width:0; }
.emit-stage-title { color:var(--ink-2); font-size:12.5px; line-height:1.6; }
.emit-stage.is-running .emit-stage-title { color:var(--ink); font-weight:600; }
.emit-stage.is-done .emit-stage-title { color:var(--muted); }
.emit-stage.is-failed .emit-stage-title { color:var(--danger); font-weight:600; }
.emit-stage-log {
  margin-top:2px; color:var(--muted); font-family:var(--mono); font-size:11px;
  line-height:1.6; word-break:break-all;
}
.emit-stage.is-pending .emit-stage-log { color:var(--faint); }
.emit-stage-live {
  flex:none; padding-top:2px; color:var(--accent); font-family:var(--mono);
  font-size:10px; font-variant-numeric:tabular-nums;
}
.emit-stage-rail { height:2px; margin:7px 0 2px; border-radius:2px; background:var(--bg-sunken); overflow:hidden; }
.emit-stage-rail i {
  display:block; width:38%; height:100%; border-radius:2px;
  background:linear-gradient(90deg, transparent, var(--accent), transparent);
  animation:emit-rail 1.3s ease-in-out infinite;
}
@keyframes emit-rail { 0% { transform:translateX(-90%); } 100% { transform:translateX(320%); } }
.emit-spin {
  display:block; width:9px; height:9px; border-radius:50%;
  border:2px solid var(--accent-line); border-top-color:var(--accent);
  animation:emit-spin .8s linear infinite;
}
@keyframes emit-spin { to { transform:rotate(360deg); } }

.emit-error {
  margin:0 0 12px; padding:10px 12px; border:1px solid var(--danger-line);
  border-radius:9px; background:var(--danger-soft);
}
.emit-error-title { color:var(--danger); font-size:12px; font-weight:600; line-height:1.6; }
.emit-error-list { margin:6px 0 0; padding-left:16px; color:var(--ink-2); font-size:11.5px; line-height:1.75; }
.emit-result {
  margin:0 0 12px; padding:10px 12px; border:1px solid var(--ok-line);
  border-radius:9px; background:var(--ok-soft);
}
.emit-result-title { color:var(--ok); font-size:12px; font-weight:600; }
.emit-result-text { margin-top:4px; color:var(--ink-2); font-size:11.5px; line-height:1.7; }
/* 结果之后只推一件事：去执行测试。这里只做说明，按钮放在页脚，避免两个入口打架。 */
.emit-next {
  margin:0 0 12px; padding:9px 12px 10px; border:1px solid var(--accent-line);
  border-radius:9px; background:var(--accent-soft);
}
.emit-next-head { display:flex; align-items:baseline; gap:8px; }
.emit-next-title { color:var(--accent); font-size:12px; font-weight:600; }
.emit-next-meta { margin-left:auto; color:var(--accent); font-size:10.5px; }
.emit-next-text { margin-top:3px; color:var(--ink-2); font-size:11.5px; line-height:1.7; }
.emit-modal-foot {
  flex:none; display:flex; align-items:center; gap:10px;
  padding:12px 18px 14px; border-top:1px solid var(--line-faint);
}
.emit-foot-hint { margin-left:auto; color:var(--muted); font-size:10.5px; line-height:1.5; }
.emit-foot-warn { flex:1; min-width:0; color:var(--danger); font-size:11.5px; line-height:1.5; }

@media (max-height: 620px) {
  .recording-page:not(.is-panel):not(.is-embed) { height:auto; }
}

@media (max-width: 1100px) {
  /* 单列后左右并排的一屏约束就不成立了：解除固定高度，否则步骤卡会被 minmax(0,1fr) 压扁。 */
  .recording-page:not(.is-panel):not(.is-embed) { height:auto; }
  .recording-body { grid-template-columns:1fr; grid-template-rows:auto; }
  .recording-page:not(.is-panel):not(.is-embed) .main-layout { grid-template-columns:1fr; grid-template-rows:auto; height:auto; }
  .recording-page:not(.is-panel):not(.is-embed) .side-rail { height:auto; }
  .rail-scroll { overflow:visible; }
  .recording-body .config-card { overflow:visible; }
  .form-grid { grid-template-columns:1fr; }
}
/* 系统开了「减弱动态效果」就全部瞬时完成 */
@media (prefers-reduced-motion: reduce) {
  .is-embed .page-col,
  .step,
  .toolbar { transition:none !important; }
  .toolbar :deep(.el-button) { animation:none !important; }
}

/* ==================== 封装 / 动作库 ==================== */
/* 多选态：编号位置换成勾选圈，行内按钮整组隐藏，点整行即可勾选 */
.step.is-selecting { cursor:pointer; }
.step.is-selecting:hover { border-color:var(--line-ctl-hover); }
/* 选中态只换底色：左边那条 3px 现在归分组的脊用，这里不再改边框色，
   否则选中的段内步骤会把脊截断一段。 */
.step.is-picked { background:var(--accent-soft); }
/* margin-left 2.5：勾选圈比编号圈窄 5px（20 vs 25），不补的话圆心比时间轴偏左 2.5px，
   多选态下整列圈看起来像被线穿偏了一边。补的是 (25-20)/2，两种模式都成立。 */
.step-check { flex:none; width:20px; height:20px; margin-top:2px; margin-left:2.5px; border-radius:50%; border:1.5px solid var(--line-ctl); display:flex; align-items:center; justify-content:center; transition:background .15s ease, border-color .15s ease; }
.step-check.is-on { background:var(--accent); border-color:var(--accent); }
.step-check-mark { width:8px; height:4px; border-left:1.6px solid #fff; border-bottom:1.6px solid #fff; transform:rotate(-45deg) translate(1px, -1px); }

.select-bar { position:sticky; bottom:0; z-index:2; margin-top:12px; padding:9px 12px; border:1px solid var(--accent-line); border-radius:11px; background:var(--bg-card); box-shadow:0 -10px 22px -16px rgba(0, 0, 0, .4); display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.select-info { display:flex; flex-direction:column; gap:1px; min-width:0; }
.select-count { font-size:12.5px; font-weight:600; color:var(--ink); }
.select-all { margin-left:6px; padding:0; border:0; background:none; cursor:pointer;
  font-size:11.5px; font-weight:400; color:var(--accent, #4c7cf3); }
.select-all:hover { text-decoration:underline; }
.select-hint { font-size:11.5px; color:var(--muted); }
.select-hint.is-bad { color:var(--danger); }
.select-actions { margin-left:auto; display:flex; gap:6px; flex:0 1 auto; flex-wrap:wrap; justify-content:flex-end; }
/* 窄面板：信息一行、按钮一行。五个按钮挤在一行时最后一个会被裁掉（实测 420 宽），
   字号已经压到最小，只能改成两行。 */
.select-bar.is-compact { flex-direction:column; align-items:stretch; gap:8px; }
.select-bar.is-compact .select-actions { margin-left:0; }
.select-bar.is-compact .select-info { flex-direction:row; align-items:baseline; gap:8px; }
.select-bar.is-compact .select-actions .el-button + .el-button { margin-left:0; }
/* AI 验证的 tab：和下面的表单隔开一点，别贴在一起 */
.verify-seg { margin:0 0 10px; }

/* 后置处理卡：虚线框 + 冷色，和实线步骤行区分开——它不在流程里按顺序执行。
   放列表末尾是因为它在整个流程之后跑，视觉位置就是执行位置。 */
.teardown-card { margin-top:12px; padding:9px 11px 8px; border:1px dashed var(--accent-line); border-radius:11px; background:var(--bg-soft, rgba(127,127,127,.05)); }
.td-head { display:flex; align-items:center; gap:7px; min-width:0; }
.td-tag { flex:none; padding:1px 6px; border-radius:5px; font-size:10.5px; font-weight:600; color:var(--call, #6d4bd8); background:var(--call-soft, rgba(109,75,216,.10)); }
.td-name { font-size:12.5px; font-weight:600; color:var(--ink); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.td-count { flex:none; font-size:11px; color:var(--muted); }
.td-warn { flex:none; font-size:11px; color:var(--danger); }
.td-actions { margin-left:auto; display:flex; flex:none; }
.td-args { display:flex; flex-wrap:wrap; gap:5px; margin-top:5px; }
.td-arg { padding:1px 6px; border-radius:5px; font-size:11px; color:var(--muted); background:var(--bg-card); }
.td-steps { list-style:none; margin:6px 0 0; padding:0; display:flex; flex-direction:column; gap:2px; }
.td-steps li { display:flex; gap:6px; align-items:baseline; font-size:11.5px; color:var(--muted); min-width:0; }
.td-no { flex:none; width:14px; text-align:right; font-variant-numeric:tabular-nums; opacity:.7; }
.td-text { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.td-hint { margin:6px 0 0; font-size:10.5px; color:var(--muted); opacity:.85; }

/* 调用卡：紫色系。它不是一种操作，而是「一串操作的入口」，
   和任何一种原子步骤共色都会被读成「又是一步点击」。 */
/* 动作行不再铺底色：时间轴的紫色节点已经说明类型了，再叠一层底色像被选中。
   变量留着——动作标签和实参 chips 还在用 --call / --call-soft。 */
.step.is-call { --call:#6d4bd8; --call-soft:rgba(109, 75, 216, .10); }
[data-theme="dark"] .step.is-call { --call:#a78bfa; --call-soft:rgba(167, 139, 250, .15); }
.kind-action { background:var(--call-soft); color:var(--call); }
.call-args { display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin-top:6px; }
.call-arg { display:inline-flex; align-items:center; gap:4px; max-width:100%; padding:1px 7px; border-radius:5px; background:var(--call-soft); font-size:11.5px; line-height:1.7; }
/* chip 是 button：去掉原生边框/底色，只保留上面那套外观。 */
button.call-arg { border:0; font-family:inherit; text-align:left; color:inherit; }
.call-arg.is-editable { cursor:text; }
.call-arg.is-editable:hover { box-shadow:inset 0 0 0 1px var(--call); }
/* 没填的参数是「待办」，不是普通值：虚线框 + 高亮字，别让它混在一排灰字里被忽略。
   生成时这里会原样落成空字符串，用户必须自己发现，所以得主动喊一声。 */
.call-arg.is-missing { background:transparent; border:1px dashed var(--call); }
.call-arg.is-missing .call-arg-value { color:var(--call); font-weight:600; }
/* 编辑态不要那层内边距：输入框自己带，chip 再撑一圈会显得比行高还高。 */
.call-arg.is-editing { padding:0; background:transparent; }
.call-arg-input { width:170px; }
.call-arg-input :deep(.el-input__wrapper) { min-height:22px; padding:0 6px; }
.call-arg-key { color:var(--call); font-weight:600; }
.call-arg-value { color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:190px; }

/* ---- 动作卡展开编辑 ---- */
/* 箭头放在 step-main 左侧：编辑态右侧操作区整块收起，但收起入口必须一直在。 */
.call-expand { flex:none; width:18px; height:18px; padding:0; margin-left:-2px; color:var(--muted); }
.call-expand:hover { color:var(--ink); background:transparent; }
.call-expand.is-disabled { color:var(--faint); }
.draft-out-tag {
  flex:none; font-size:10.5px; line-height:1.6; padding:0 5px; border-radius:4px;
  color:var(--warn); background:color-mix(in srgb, var(--warn) 10%, transparent);
  border:1px solid var(--warn-line);
}
.step.is-draft-out { outline:1px dashed var(--warn-line); outline-offset:-1px; }
.ui-ctx-tag {
  flex:none; font-size:10.5px; line-height:1.6; padding:0 5px; border-radius:4px;
  color:var(--muted); background:var(--bg-sunken); border:1px solid var(--line-soft);
}
.step.is-tied-step .step-no { cursor:not-allowed; }
.action-editor {
  margin-top:8px; padding:8px 9px 9px;
  border:1px solid var(--line-soft); border-radius:9px; background:var(--bg-sunken);
}
.ae-head { display:flex; align-items:center; gap:7px; flex-wrap:wrap; margin-bottom:6px; }
.ae-title { font-size:11.5px; font-weight:600; color:var(--ink-2); }
.ae-count { font-size:11px; color:var(--muted); font-variant-numeric:tabular-nums; }
.ae-warn {
  font-size:11px; line-height:1.6; padding:0 7px; border-radius:999px;
  color:var(--warn); background:color-mix(in srgb, var(--warn) 10%, transparent);
  border:1px solid var(--warn-line);
}
.ae-dirty { font-size:10.5px; color:var(--warn); }
.ae-empty { font-size:11.5px; color:var(--muted); padding:4px 1px; }
.action-steps { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:3px; }
.action-steps.is-empty { padding:4px 0; }
.action-step {
  display:flex; align-items:center; gap:6px; min-width:0; flex-wrap:wrap; row-gap:2px;
  padding:3px 4px; border-radius:6px; background:var(--bg-card); border:1px solid transparent;
}
.action-step:hover { border-color:var(--line-soft); }
.action-step-no {
  flex:none; width:17px; height:17px; display:inline-flex; align-items:center; justify-content:center;
  border-radius:50%; background:var(--bg-sunken); color:var(--muted);
  font-size:10px; cursor:grab; font-variant-numeric:tabular-nums;
}
.action-step-no:active { cursor:grabbing; }
.action-step .kind-tag { flex:none; font-size:10.5px; padding:0 5px; line-height:1.6; }
.action-step-text {
  flex:1 1 120px; min-width:0; font-size:12px; color:var(--ink-2);
  line-height:1.45; overflow-wrap:anywhere;
}
/* 参数名和删除按钮绑在一组：窄面板里文字可以折行，但这组不能被拆散到看不见。 */
.action-step-tail {
  display:flex; align-items:center; gap:4px; flex:0 0 auto; margin-left:auto;
  flex-wrap:wrap; justify-content:flex-end;
}
.ae-from, .ae-param { flex:none; font-size:10.5px; line-height:1.6; padding:0 5px; border-radius:4px; }
.ae-from { color:var(--muted); background:var(--bg-sunken); border:1px solid var(--line-soft); }
.ae-param { color:var(--call); background:var(--call-soft); font-family:var(--mono); }
.action-step-del { flex:none; width:20px; height:20px; padding:2px; color:var(--faint); }
.action-step-del:hover { color:var(--danger); }
.action-step-edit { flex:none; width:20px; height:20px; padding:2px; color:var(--faint); }
.action-step-edit:hover { color:var(--accent); }
.action-empty-drop {
  padding:10px 6px; border:1px dashed var(--line-soft); border-radius:7px;
  text-align:center; font-size:11.5px; color:var(--muted);
}
.ae-foot { display:flex; align-items:center; gap:7px; flex-wrap:wrap; margin-top:8px; }
.ae-hint { flex:1 1 160px; min-width:0; font-size:11px; color:var(--muted); line-height:1.5; }
.action-step-ghost { opacity:.35; }
.action-step-chosen { box-shadow:0 0 0 1px var(--focus-ring); }
/* 面板窄：说明文字让位给按钮，保存/取消不能被挤到看不见。 */
.is-panel .ae-hint { display:none; }

.call-noarg { font-size:11.5px; color:var(--faint); }
.call-missing { font-size:11.5px; color:var(--danger); }

.lib-count { margin-left:4px; padding:0 4px; border-radius:8px; background:var(--accent-soft); color:var(--accent); font-size:10.5px; }
.lib-head { display:flex; align-items:center; gap:6px; margin-bottom:8px; }
.lib-title { font-size:12.5px; font-weight:600; color:var(--ink); }
.lib-warn { margin-left:auto; font-size:11px; color:var(--warn); }
.lib-empty { font-size:12px; color:var(--muted); line-height:1.6; }
.lib-list { display:flex; flex-direction:column; gap:6px; max-height:300px; overflow:auto; }
.lib-item { display:flex; align-items:center; gap:6px; padding:7px 8px; border:1px solid var(--line-soft); border-radius:8px; }
.lib-item :deep(.el-button) { flex:none; }
/* 浮层被 teleport 到 body，不在 .ui-buttons 容器里，primary+plain 会退化成蓝底蓝字。
   全站那份兜底规则够不到这里，只能就地再给一次。 */
.lib-item :deep(.el-button--primary.is-plain) { background:var(--accent-soft); border-color:var(--accent-line); color:var(--accent); box-shadow:none; }
.lib-item-main { flex:1; min-width:0; }
.lib-name { font-size:12.5px; font-weight:600; color:var(--ink); display:flex; align-items:center; gap:6px; min-width:0; }
.lib-name-btn { cursor:pointer; border-radius:4px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.lib-name-btn:hover { color:var(--accent); }
/* 「局部」= 只收拢步骤、没进动作库。换个录制就看不到它了，必须在列表里说清。 */
.lib-tag-local { flex:none; padding:0 5px; border:1px solid var(--line); border-radius:4px; font-size:10px; font-weight:500; color:var(--muted); line-height:15px; }
.lib-meta { margin-top:2px; font-size:11px; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }

.gd-body { display:flex; flex-direction:column; }
.gd-field { display:flex; align-items:center; gap:10px; margin-bottom:10px; }
/* 带说明的字段：说明另起一行。挤在输入框右边时，一句完整的话只剩十几列宽，
   会被折成四五行的窄条（参数引用那条提示尤其长）。 */
.gd-field.has-hint { flex-wrap:wrap; align-items:flex-start; }
.gd-field.has-hint .field-hint { flex:0 0 calc(100% - 62px); margin:2px 0 0 62px; }
.gd-field.has-hint .el-input,
.gd-field.has-hint .el-select { flex:1; min-width:0; }
.gd-label { flex:none; width:52px; text-align:right; font-size:12.5px; color:var(--muted); }
/* 名字栏右侧挂一颗「AI 起名」：按钮要跟着输入框一起收紧，不能被挤到换行。 */
.gd-name-row { flex:1; min-width:0; display:flex; align-items:center; gap:8px; }
.gd-name-row .el-input { flex:1; min-width:0; }
.gd-name-row .el-button { flex:none; }
.gd-store { flex:1; min-width:0; display:flex; flex-direction:column; gap:2px; }
.gd-hint { font-size:11px; color:var(--faint); line-height:1.5; }
.lib-promote { height:auto !important; padding:0 4px !important; margin-left:4px !important; font-size:11px !important; color:var(--accent) !important; }
.gd-section { display:flex; align-items:baseline; gap:8px; margin:14px 0 7px; font-size:12.5px; font-weight:600; color:var(--ink); }
.gd-sub { font-size:11.5px; font-weight:400; color:var(--faint); }
.gd-empty { padding:10px 12px; border:1px dashed var(--line-field); border-radius:8px; font-size:12px; color:var(--muted); }
.gd-params { border:1px solid var(--line-soft); border-radius:9px; overflow:hidden; }
.gd-param { display:grid; grid-template-columns:24px minmax(0, 1fr) minmax(0, 1.1fr) 58px; align-items:center; gap:8px; padding:6px 9px; border-bottom:1px solid var(--line-faint); font-size:12px; }
.gd-param:last-child { border-bottom:0; }
.gd-param.is-head { padding:5px 9px; background:var(--bg-sunken); color:var(--faint); font-size:11px; }
.gd-value { font-size:11.5px; color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.gd-from { font-size:11px; color:var(--faint); text-align:right; }
.gd-preview { margin-top:10px; font-size:11.5px; color:var(--muted); }

/* ---- AI 自动分组 ---- */
.ag-body { min-height:0; }
/* 等待态只有两行，别给它撑出半屏空白——弹窗一空，反而像卡住了。 */
.ag-loading { display:flex; align-items:flex-start; gap:10px; padding:10px 4px 6px; color:var(--muted); }
.ag-loading-text { font-size:13px; color:var(--ink); }
.ag-loading-hint { margin-top:4px; font-size:11.5px; color:var(--faint); }
.ag-head { display:flex; align-items:baseline; gap:8px; margin-bottom:8px; font-size:12.5px; color:var(--ink); }
.ag-sub { font-size:11px; color:var(--faint); }
.ag-list { display:flex; flex-direction:column; gap:6px; max-height:min(52vh, 420px); overflow:auto; padding-right:2px; }
.ag-row { display:flex; align-items:flex-start; gap:8px; padding:7px 8px; border:1px solid var(--line); border-radius:9px; }
.ag-row.is-off { opacity:.55; }
.ag-range { flex:none; width:64px; font-size:11.5px; color:var(--muted); text-align:right;
  padding-top:5px; font-variant-numeric:tabular-nums; }
/* 步数和步号必须分行：挤在一行会读成「10–123 步」。 */
.ag-count { display:block; color:var(--faint); }
.ag-main { flex:1; min-width:0; }
.ag-desc { margin-top:3px; font-size:11px; color:var(--faint); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.ag-dup { flex:none; margin-top:5px; padding:0 5px; border-radius:4px; font-size:10px; line-height:15px;
  color:#b45309; background:rgba(245,158,11,.12); border:1px solid rgba(245,158,11,.35); }
.ag-store { margin-top:12px; }
.ag-empty { padding:18px 4px 8px; font-size:12.5px; color:var(--muted); line-height:1.6; }

/* 停止弹窗：确认态和转圈态共用同一个框，切换只做一次轻微上浮淡入。
   弹窗是 append-to-body 的，Element 自己的 header/body 内边距要用全局选择器压。 */
:global(.stop-dialog) {
  border-radius:12px;
  border:1px solid var(--line-ctl);
  box-shadow:0 18px 48px rgba(0, 0, 0, .28);
}
:global(.stop-dialog .el-dialog__header) { display:none; }
:global(.stop-dialog .el-dialog__body) { padding:20px 22px 4px; }
:global(.stop-dialog .el-dialog__footer) { padding:0 22px 18px; }
.stop-copy, .stop-loading { animation:stop-swap .16s ease-out; }
@keyframes stop-swap {
  from { opacity:0; transform:translateY(3px); }
  to { opacity:1; transform:none; }
}
.stop-title { margin:0; font-size:15px; font-weight:500; color:var(--ink); }
.stop-text { margin:6px 0 0; font-size:12.5px; line-height:1.65; color:var(--muted); }
.stop-loading { display:flex; align-items:center; gap:12px; }
.stop-ring {
  width:22px; height:22px; flex:none; border-radius:50%;
  border:2px solid var(--line-ctl); border-top-color:var(--accent);
  animation:closing-spin .75s linear infinite;
}
.stop-loading-copy { min-width:0; }
.stop-foot { font-size:12px; color:var(--faint); text-align:right; }

@keyframes closing-spin { to { transform:rotate(360deg); } }

/* AI 执行用例弹窗 */
:global(.ai-op-dialog) {
  border-radius:12px;
  border:1px solid var(--line-ctl);
  box-shadow:0 18px 48px rgba(0, 0, 0, .28);
}
:global(.ai-op-dialog .el-dialog__header) { padding:16px 20px 0; margin-right:0; }
:global(.ai-op-dialog .el-dialog__body) { padding:14px 20px 4px; max-height:min(72vh, 720px); overflow-y:auto; }
:global(.ai-op-dialog .el-dialog__footer) { padding:0 20px 16px; }
.aiop-head { display:flex; align-items:baseline; gap:10px; }
.aiop-title { font-size:16px; font-weight:600; color:var(--ink); }
.aiop-sub { font-size:11.5px; color:var(--faint); }
.aiop-body { display:flex; flex-direction:column; gap:12px; }
.aiop-form { display:flex; flex-direction:column; gap:10px; }
.aiop-mode { display:inline-flex; align-self:flex-start; gap:2px; padding:2px; border:1px solid var(--line-soft); border-radius:8px; background:var(--bg-sunken); }
.aiop-mode-btn { height:26px; padding:0 12px; border:0; border-radius:6px; background:transparent; color:var(--muted); font:inherit; font-size:12px; cursor:pointer; }
.aiop-mode-btn:hover:not(:disabled) { color:var(--ink-2); }
.aiop-mode-btn.is-on { background:var(--bg-card); color:var(--ink); font-weight:600; box-shadow:0 1px 2px rgba(0,0,0,.12); }
.aiop-mode-btn:disabled { opacity:.55; cursor:not-allowed; }
.aiop-field { display:flex; flex-direction:column; gap:5px; min-width:0; }
.aiop-label { font-size:12px; color:var(--muted); font-weight:600; }
.aiop-req { color:var(--danger); margin-left:2px; }
.aiop-save-hint { font-size:11px; color:var(--faint); line-height:1.5; }
.aiop-select { width:100%; }
.aiop-option { display:flex; flex-direction:column; gap:2px; line-height:1.35; padding:2px 0; }
.aiop-option-title { font-size:13px; color:var(--ink); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:520px; }
.aiop-option-meta { font-size:11px; color:var(--faint); }
.aiop-case { padding:10px 12px; border:1px solid var(--line-soft); border-radius:10px; background:var(--bg-sunken); display:flex; flex-direction:column; gap:6px; max-height:190px; overflow:auto; }
.aiop-case.is-editing { max-height:none; overflow:visible; gap:9px; }
.aiop-case-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.aiop-case-title { font-size:11.5px; font-weight:600; color:var(--faint); }
.aiop-case-edit-btn {
  flex:none; display:inline-flex; align-items:center; gap:4px; height:22px; padding:0 7px;
  border:1px solid var(--line-ctl); border-radius:6px; background:transparent;
  color:var(--muted); font:inherit; font-size:11.5px; font-weight:500; line-height:1; cursor:pointer;
  transition:color .15s ease, border-color .15s ease, background .15s ease;
}
.aiop-case-edit-btn:hover:not(:disabled) { color:var(--accent); border-color:var(--accent-line); background:var(--accent-soft); }
.aiop-case-edit-btn:disabled { opacity:.45; cursor:not-allowed; }
.aiop-case-edit-btn :deep(.el-icon) { font-size:12px; }
.aiop-case-actions { display:flex; justify-content:flex-end; gap:8px; padding-top:2px; }
.aiop-case-row { display:grid; grid-template-columns:34px 1fr; gap:8px; font-size:12px; line-height:1.6; color:var(--ink-2); }
.aiop-case-row > span { color:var(--faint); font-weight:600; }
.aiop-case-row p { margin:0; white-space:pre-wrap; }
.aiop-case-row ol { margin:0; padding-left:18px; display:flex; flex-direction:column; gap:2px; }
.aiop-grid { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.aiop-static { min-height:32px; display:flex; align-items:center; padding:0 10px; border:1px solid var(--line-soft); border-radius:8px; background:var(--bg-sunken); font-size:12.5px; color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.aiop-static.is-empty { color:var(--muted); }
.aiop-error { font-size:12px; color:#dc2626; line-height:1.5; }
.aiop-error-box { padding:8px 10px; border:1px solid rgba(220,38,38,.3); border-radius:8px; background:rgba(220,38,38,.06); }
.aiop-run { border:1px solid var(--line-soft); border-radius:10px; overflow:hidden; background:var(--bg-card); }
.aiop-run-head { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:9px 12px; border-bottom:1px solid var(--line-soft); background:var(--bg-sunken); }
.aiop-run-status { display:flex; align-items:center; gap:7px; font-size:12.5px; font-weight:600; color:var(--ink); min-width:0; }
.aiop-run-meta { font-weight:400; color:var(--faint); font-size:11.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.aiop-dot { width:8px; height:8px; border-radius:50%; flex:none; background:var(--muted); }
.aiop-dot.is-run { background:#f59e0b; box-shadow:0 0 0 3px rgba(245,158,11,.16); animation:aiop-pulse 1.1s ease-in-out infinite; }
.aiop-dot.is-ok { background:#16a34a; }
.aiop-dot.is-bad { background:#dc2626; }
.aiop-dot.is-muted { background:var(--faint); }
@keyframes aiop-pulse { 50% { opacity:.35; } }
.aiop-result { margin:12px 12px 0; padding:10px 12px; border:1px solid var(--line-soft); border-radius:9px; background:var(--bg-sunken); }
.aiop-result.is-ok { border-color:rgba(22,163,74,.32); background:rgba(22,163,74,.07); }
.aiop-result.is-bad { border-color:rgba(220,38,38,.3); background:rgba(220,38,38,.05); }
.aiop-result-head { display:flex; align-items:center; gap:7px; font-size:13px; font-weight:600; color:var(--ink); }
.aiop-result-mark { display:inline-flex; align-items:center; justify-content:center; width:18px; height:18px; border-radius:50%; color:#fff; background:#16a34a; font-size:12px; font-weight:700; flex:none; }
.aiop-result.is-bad .aiop-result-mark { background:#dc2626; }
.aiop-result-summary { margin:6px 0 0; font-size:12.5px; line-height:1.65; color:var(--ink-2); white-space:pre-wrap; }
.aiop-result-error { margin:5px 0 0; font-size:12px; line-height:1.6; color:#b91c1c; white-space:pre-wrap; }
.aiop-steps { margin-top:9px; display:flex; flex-direction:column; gap:6px; }
.aiop-step { display:flex; align-items:flex-start; gap:7px; padding-top:6px; border-top:1px dashed var(--line-soft); }
.aiop-step:first-child { border-top:0; padding-top:0; }
.aiop-step-tag { flex:none; font-size:10.5px; line-height:17px; padding:0 6px; border-radius:4px; border:1px solid var(--line-soft); color:var(--muted); background:var(--bg-card); white-space:nowrap; }
.aiop-step-tag.is-passed { color:#15803d; border-color:rgba(22,163,74,.35); background:rgba(22,163,74,.08); }
.aiop-step-tag.is-failed { color:#b91c1c; border-color:rgba(220,38,38,.35); background:rgba(220,38,38,.07); }
.aiop-step-tag.is-skipped { color:#b45309; border-color:rgba(245,158,11,.35); background:rgba(245,158,11,.08); }
.aiop-step-main { min-width:0; font-size:12px; line-height:1.55; }
.aiop-step-text { color:var(--ink-2); }
.aiop-step-actual { color:var(--muted); font-size:11.5px; margin-top:2px; white-space:pre-wrap; }
.aiop-final { margin:12px 12px 0; padding:10px 12px; border:1px solid var(--line-soft); border-radius:9px; background:var(--bg-sunken); font-size:12px; line-height:1.6; color:var(--ink-2); white-space:pre-wrap; max-height:180px; overflow:auto; }
.aiop-timeline { margin-top:12px; }
.aiop-timeline-head { display:flex; justify-content:space-between; align-items:center; padding:0 12px 6px; font-size:12px; font-weight:600; color:var(--muted); }
.aiop-timeline-count { font-weight:400; color:var(--faint); font-size:11.5px; }
.aiop-events { max-height:300px; overflow:auto; border-top:1px solid var(--line-soft); padding:6px 12px 10px; display:flex; flex-direction:column; gap:5px; }
.aiop-empty { padding:4px 12px 12px; font-size:12px; color:var(--muted); }
.aiop-event { font-size:12px; line-height:1.55; }
.aiop-event-head { display:flex; align-items:center; gap:6px; min-width:0; }
.aiop-event-status { width:6px; height:6px; border-radius:50%; flex:none; background:var(--faint); }
.aiop-event-status.is-running { background:#f59e0b; animation:aiop-pulse 1.1s ease-in-out infinite; }
.aiop-event-status.is-completed { background:#16a34a; }
.aiop-event-status.is-error { background:#dc2626; }
.aiop-event-tool { flex:none; font-size:11px; color:var(--ink-2); background:var(--bg-sunken); border:1px solid var(--line-soft); border-radius:4px; padding:0 5px; line-height:17px; }
.aiop-event-title { color:var(--ink-2); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.aiop-event-output { margin:3px 0 0 12px; padding:5px 7px; border-left:2px solid var(--line-soft); color:var(--faint); font-size:11px; line-height:1.5; white-space:pre-wrap; word-break:break-word; max-height:80px; overflow:auto; }
.aiop-event-text { margin:2px 0; padding:5px 8px; border-radius:6px; background:var(--bg-sunken); color:var(--ink-2); white-space:pre-wrap; }
.aiop-foot { display:flex; align-items:center; justify-content:space-between; gap:10px; }
.aiop-foot-hint { font-size:11.5px; color:var(--faint); }
.aiop-foot-actions { display:flex; gap:8px; flex:none; }
@media (max-width: 560px) { .aiop-grid { grid-template-columns:1fr; } }
</style>

<style>
/* ElMessageBox 是 Teleport 到 body 的，scoped 样式到不了它；
   用自定义类名限定范围，别污染全局。正文里有「变化：…」这一行，按 \n 换行。 */
.unsaved-draft-box .el-message-box__message p { white-space:pre-line; line-height:1.65; }

/* 插入菜单（行内的 +、工具栏的「插入 ▾」）是受控 popover：内容自带 padding，
   壳子只负责边框和定位。overflow 不能裁——二级悬浮是绝对定位，要能探出边界。 */
.step-insert-popper.el-popover.el-popper { padding:0; border-radius:9px; overflow:visible; }
</style>
