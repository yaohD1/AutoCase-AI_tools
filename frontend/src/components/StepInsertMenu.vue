<template>
  <div ref="root" class="si-menu" @keydown.esc.stop="emit('close')">
    <!-- 唯一的二级入口：把「插入什么步骤」收进一层，一级只留四种意图。
         悬停 120ms 才展开（快速划过不闪），移开 180ms 才收（斜着划向子项不会掉）。 -->
    <div
      class="si-row"
      @mouseenter="hoverOpen"
      @mouseleave="hoverLeave"
    >
      <button type="button" class="si-item is-parent" :disabled="!canEdit"
              @click="toggleOpen">
        <span class="si-text">插入步骤</span>
        <span class="si-chev" aria-hidden="true">›</span>
      </button>
      <div
        v-if="open"
        class="si-flyout"
        :class="'is-' + flySide"
        @mouseenter="cancelLeave"
        @mouseleave="hoverLeave"
      >
        <button v-for="item in insertItems" :key="item.cmd" type="button"
                class="si-item" :disabled="!canEdit" :title="item.hint"
                @click="pick(item.cmd)">
          <span class="si-text">{{ item.label }}</span>
        </button>
      </div>
    </div>

    <!-- 高频、单步就能定的三个动作：提到一级，省掉一次悬停。 -->
    <button type="button" class="si-item" :disabled="!canEdit" :title="gotoHint"
            @click="pick('goto')">
      <span class="si-text">页面重定向</span>
    </button>
    <button type="button" class="si-item" :disabled="!canEdit" @click="pick('reload')"
            :title="isRecording ? '插入刷新步骤，并实际刷新浏览器' : '插入刷新步骤（已停止录制，不会真刷新）'">
      <span class="si-text">刷新页面</span>
    </button>
    <button type="button" class="si-item" :disabled="!canEdit" title="无条件等待指定秒数"
            @click="pick('sleep')">
      <span class="si-text">固定等待</span>
    </button>

    <template v-if="scope === 'row'">
      <div class="si-sep"></div>
      <button type="button" class="si-item" :disabled="!canEdit || !canDuplicate"
              :title="canDuplicate ? '把这一步原样复制一份，插在它后面'
                : '这一步（收尾 / 标签页切换）不适合复制'"
              @click="pick('duplicate')">
        <span class="si-text">复制这一步</span>
      </button>

      <div class="si-sep"></div>
      <button type="button" class="si-item" :disabled="!canEdit || !isRecording"
              :title="isRecording
                ? '接下来录到的步骤落在这一步之后'
                : '只在录制中可用：停止后要在中间补一步，用上面的插入'"
              @click="pick('anchor')">
        <span class="si-text">从这一步之后继续录制</span>
        <span v-if="anchored" class="si-flag">已在此处</span>
      </button>
      <button v-if="anchored" type="button" class="si-item" @click="pick('anchorOff')">
        <span class="si-text">结束就地续录，回到末尾</span>
      </button>
      <button type="button" class="si-item"
              :disabled="!canReplayHere || replayRunning || replayStopping"
              :title="canReplayHere
                ? '浏览器保持当前页面，从这一步往后跑；需要它已经是上一步跑完的样子'
                : '需要录制中且浏览器开着'"
              @click="pick('replayFrom')">
        <span class="si-text">从这一步开始回放</span>
      </button>
    </template>

    <template v-else>
      <div class="si-sep"></div>
      <!-- 关浏览器只在工具栏出现：一条用例只需要一个收尾，行内菜单里没有它 -->
      <button type="button" class="si-item" :disabled="!canEdit"
              title="插入关闭浏览器步骤：生成的脚本走到这里结束浏览器；录制中的浏览器不会被关掉"
              @click="pick('close')">
        <span class="si-text">关闭浏览器</span>
      </button>
    </template>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  // row：步骤行里的「+」；toolbar：工具栏的「插入 ▾」。两者只差末尾几项。
  scope: { type: String, default: 'row' },
  canEdit: { type: Boolean, default: true },
  isRecording: { type: Boolean, default: false },
  anchored: { type: Boolean, default: false },
  canDuplicate: { type: Boolean, default: true },
  canReplayHere: { type: Boolean, default: false },
  replayRunning: { type: Boolean, default: false },
  replayStopping: { type: Boolean, default: false },
  // 菜单每次打开都从「二级收起」的状态开始。popover 会缓存内容（persistent），
  // 组件不重新挂载，光靠初始值管不住——上一次展开过的二级会跟着带到下一次。
  active: { type: Boolean, default: false },
})
const emit = defineEmits(['command', 'close'])

// 子项只留「造一步新动作」的四个。固定等待 / 刷新已经提到一级——
// 它们原来在子菜单里，是子菜单看着长的直接原因。
const insertItems = [
  { cmd: 'click', label: '点击（拾取元素）', hint: '拾取页面元素，在末尾补一步点击' },
  { cmd: 'fill', label: '输入（拾取输入框）', hint: '拾取输入框并填好内容' },
  { cmd: 'assert', label: '断言', hint: '判断页面状态是否成立；可设「等到成立」' },
  { cmd: 'api', label: '接口请求', hint: '校验状态码 / JSON 字段 / 响应文本，把返回值存成变量' },
]

const gotoHint = computed(() => props.isRecording
  ? '插入「页面重定向」并真的打开这个地址，后面的操作落在新页上'
  : '插入「页面重定向」步骤（已停止录制，不会真跳）')

const root = ref(null)
const open = ref(false)
const flySide = ref('left')
let hoverTimer = 0
let leaveTimer = 0

// 子菜单往哪边展开：靠右边缘的（步骤行的「+」）只能往左，工具栏那个往右。
// 不看配置、按实际位置算——面板宽度是可拖的，写死一边迟早会溢出。
function openSub() {
  const box = root.value ? root.value.getBoundingClientRect() : null
  flySide.value = box && box.left > 300 ? 'left' : 'right'
  open.value = true
}

function hoverOpen() {
  clearTimeout(leaveTimer)
  if (open.value) return
  clearTimeout(hoverTimer)
  hoverTimer = setTimeout(openSub, 120)
}

function hoverLeave() {
  clearTimeout(hoverTimer)
  leaveTimer = setTimeout(() => { open.value = false }, 180)
}

function cancelLeave() {
  clearTimeout(leaveTimer)
  clearTimeout(hoverTimer)
}

function toggleOpen() {
  cancelLeave()
  if (open.value) { open.value = false; return }
  openSub()
}

function pick(cmd) {
  cancelLeave()
  open.value = false
  emit('command', cmd)
  emit('close')
}

// 打开（或被重新打开）时回到收起态：二级只活在一次打开的时间窗里。
watch(() => props.active, (on) => {
  if (!on) return
  clearTimeout(hoverTimer)
  clearTimeout(leaveTimer)
  open.value = false
})
</script>

<style scoped>
/* 面板里的菜单是「静物」那套：1px 线、6px 圆角、12.5px 字。
   行高 30px 是 12.5px 文字 + 8px 上下留白，比 el-dropdown 的 36px 紧一档——
   这一版的目标就是让这张卡片矮下来。 */
.si-menu { min-width: 176px; padding: 3px; }

.si-row { position: relative; }

.si-item {
  display: flex; align-items: center; gap: 8px;
  width: 100%; height: 30px; padding: 0 9px;
  border: 0; border-radius: 6px; background: transparent;
  color: var(--ink-2); font-size: 12.5px; font-weight: 500;
  text-align: left; cursor: pointer; white-space: nowrap;
}
.si-item:hover:not(:disabled) { background: var(--bg-sunken); color: var(--ink); }
.si-item:disabled { color: var(--muted); opacity: .55; cursor: default; }
.si-item.is-parent { justify-content: space-between; }
.si-row:hover .si-item.is-parent:not(:disabled) { background: var(--bg-sunken); color: var(--ink); }

.si-text { overflow: hidden; text-overflow: ellipsis; }
.si-chev { flex: none; color: var(--muted); font-size: 12px; line-height: 1; }
.si-flag {
  margin-left: auto; flex: none;
  font-size: 10.5px; color: var(--accent);
  background: var(--accent-soft); border-radius: 4px; padding: 1px 5px;
}

.si-sep { height: 1px; margin: 4px 7px; background: var(--line-soft); }

.si-flyout {
  position: absolute; top: -4px; min-width: 186px; padding: 3px;
  border-radius: 8px; border: 1px solid var(--line);
  background: var(--bg-card);
  box-shadow: 0 10px 26px rgba(0, 0, 0, .38);
  z-index: 3;
}
/* 留 2px 缝而不是贴死：鼠标斜着划过去时中间那点空隙也算在元素外，
   但子项的 180ms 延时足够跨过去，不会抖。 */
.si-flyout.is-left { right: 100%; margin-right: 2px; }
.si-flyout.is-right { left: 100%; margin-left: 2px; }
</style>
