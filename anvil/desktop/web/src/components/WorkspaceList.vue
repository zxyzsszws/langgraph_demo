<template>
  <div id="ws-section">
    <div class="ws-head">
      <span>工作区</span>
      <el-button text size="small" class="act" title="添加工作区" @click="$emit('add')">
        +
      </el-button>
    </div>

    <!--
      id 必须放在内层 div 上，不能放在 <el-scrollbar> 上。

      Vue 会把没声明的 attr 穿透到组件的**根元素**；而 el-scrollbar 的
      根元素渲染出来是 `.el-scrollbar__view` —— 内容是它的子节点。
      所以 `#ws-list { overflow-y: auto; flex: 1 }` 会全部落在 view 上，
      于是 view 自己滚一遍、wrap 再滚一遍，出现两条嵌套滚动条，
      内容也被 flex 拉成自然高度（实测 2278px）撑破侧栏。

      滚动只应该由 el-scrollbar 做。
    -->
    <el-scrollbar class="ws-scroll">
      <div id="ws-list">
      <div v-if="!workspaces.length" class="ws-empty">
        还没有工作区。点 + 选一个目录，之后所有会话都在它下面创建。
      </div>

      <!--
        每个 workspace 是一棵可折叠的树: 会话**属于**工作区, 不是可以
        挂在任何工作区上的独立东西。所以会话列表嵌在工作区里面, 而不是
        两个平级的列表。

        折叠状态交给 el-collapse（它维护 activeNames），不再自己管一个
        Set —— 少一份状态就少一处不一致。
      -->

      <!--
        未绑定工作区的会话。

        这是一个真实存在的问题: workspace 功能上线前创建的会话没有
        ``workspace_id``, 而外面这层分包是按 workspace 遍历的 —— 它们
        在任何组里都找不到, 于是在侧栏**完全不可见**。

        后果比"少显示几行"严重得多: 用户看不到就没法删, 于是以为
        "所有会话都删光了", 但它仍然占着位置。如果它正好是上次打开的
        那个 (前端会恢复), 进页面就会看到一百多条消息。

        丢到最后单独一组, 并明确标出"未绑定", 比默默隐藏诚实。
      -->
      <div v-if="orphanSessions.length" class="ws-orphan">
        <div class="ws-orphan-head">
          <span class="ws-name">未绑定工作区</span>
          <el-tag size="small" type="info" effect="plain">{{ orphanSessions.length }}</el-tag>
        </div>
        <div class="ws-path">早期创建的会话，可以删除</div>
        <div class="ws-sessions">
          <SessionList
            :sessions="orphanSessions"
            :active-id="activeId"
            :show-search="false"
            @open="$emit('open-session', $event)"
            @rename="$emit('rename-session', $event)"
            @remove="$emit('remove-session', $event)"
            @archive="(id, flag) => $emit('archive-session', id, flag)"
          />
        </div>
      </div>

      <el-collapse v-model="openNames">
        <el-collapse-item
          v-for="w in workspaces"
          :key="w.workspace_id"
          :name="w.workspace_id"
        >
          <template #title>
            <div class="ws" :class="{ on: w.workspace_id === activeId }">
              <span class="ws-name" :title="w.path">{{ w.name }}</span>
              <el-tag v-if="countOf(w.workspace_id)" size="small" effect="plain">
                {{ countOf(w.workspace_id) }}
              </el-tag>
              <span class="spacer" />
              <el-button
                text
                size="small"
                class="ws-new"
                title="在这个工作区新建会话"
                @click.stop="$emit('new-session', w.workspace_id)"
              >
                +
              </el-button>
              <el-button
                text
                size="small"
                class="ws-del"
                title="删除工作区（下面的会话会一并删除）"
                @click.stop="$emit('remove', w.workspace_id)"
              >
                ✕
              </el-button>
            </div>
          </template>

          <div class="ws-path" :title="w.path">{{ w.path }}</div>

          <div class="ws-sessions">
            <SessionList
              :sessions="sessionsOf(w.workspace_id)"
              :active-id="activeId"
              :show-search="false"
              @open="$emit('open-session', $event)"
              @rename="$emit('rename-session', $event)"
              @remove="$emit('remove-session', $event)"
              @archive="(id, flag) => $emit('archive-session', id, flag)"
            />
            <div v-if="!sessionsOf(w.workspace_id).length" class="ws-sess-empty">
              这个工作区还没有会话
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>
      </div>
    </el-scrollbar>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import SessionList from './SessionList.vue'

const props = defineProps({
  workspaces: { type: Array, default: () => [] },
  sessions: { type: Array, default: () => [] },
  activeId: { type: String, default: '' },
})
defineEmits([
  'add',
  'remove',
  'new-session',
  'open-session',
  'rename-session',
  'remove-session',
  'archive-session',
])

/**
 * 默认全部展开。
 *
 * 全关着会让会话列表整个藏起来；只展开一个又会让用户找不到自己刚建的。
 * 所以初始就是「所有工作区都开着」，之后由用户自己收。不持久化 ——
 * 一个过期的持久化状态比每次重新点一下更烦人。
 */
const openNames = ref(props.workspaces.map((w) => w.workspace_id))

// 新增工作区时要自动展开它 —— 否则新建完看不到。
watch(
  () => props.workspaces.map((w) => w.workspace_id).join(','),
  () => {
    const known = new Set(openNames.value)
    for (const w of props.workspaces) {
      if (!known.has(w.workspace_id)) openNames.value.push(w.workspace_id)
    }
  }
)

/** Sessions grouped by workspace id, computed once instead of per row. */
const byWorkspace = computed(() => {
  const map = {}
  for (const s of props.sessions) {
    const key = s.workspace_id || ''
    ;(map[key] || (map[key] = [])).push(s)
  }
  return map
})

const sessionsOf = (id) => byWorkspace.value[id] || []
const countOf = (id) => sessionsOf(id).length

/**
 * 没有 ``workspace_id`` 的会话。
 *
 * 它们是 workspace 功能上线前遗留的。以前这里直接丢掉 (因为渲染循环
 * 按 workspaces 遍历), 结果是“库里还在、接口还返回、侧栏看不到” ——
 * 用户以为自己删干净了。
 */
const orphanSessions = computed(() => byWorkspace.value[''] || [])

// 新建/切到某会话后自动展开它所在的工作区
watch(
  () => props.activeId,
  (id) => {
    if (!id) return
    const sess = props.sessions.find((s) => s.thread_id === id)
    const ws = sess?.workspace_id
    if (ws && !openNames.value.includes(ws)) openNames.value.push(ws)
  }
)
</script>

<style scoped>
#ws-section {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px 6px;
  font-size: 11px;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  flex: 0 0 auto;
}

/* 三层嵌套都要 min-height: 0，否则 flex 子项会被内容撑开而不滚动 */
#ws-list {
  flex: 1;
  min-height: 0;
}

.ws-empty {
  color: var(--dim);
  font-size: 12px;
  padding: 12px 10px;
  line-height: 1.7;
}

.ws {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding-right: 6px;
}

.ws-name {
  font-size: 13px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws .spacer {
  flex: 1;
}

.ws.on .ws-name {
  color: var(--accent);
}

/* 操作按钮平时隐身，hover 才出现 */
/*
 * 操作按钮 hover 才显示。
 *
 * 必须同时把 `pointer-events` 关掉。只用 `opacity: 0` 的话按钮**仍然
 * 可点**，只是看不见 —— 用户在标题栏空白处点一下，以为没反应，
 * 实际上已经触发了“删除工作区”。浏览器实测就撞到过这个：想新建
 * 会话，弹出的却是删除确认框。
 */
.ws-new,
.ws-del {
  opacity: 0;
  pointer-events: none;
}

.el-collapse-item__header:hover .ws-new,
.el-collapse-item__header:hover .ws-del {
  opacity: 1;
  pointer-events: auto;
}

.ws-new:hover {
  color: var(--ok);
}

.ws-del:hover {
  color: var(--err);
}

.ws-path {
  font-family: var(--mono);
  font-size: 10px;
  color: var(--dim);
  padding: 0 0 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  direction: rtl;
  text-align: left;
}

/* .ws-sessions / .ws-sess-empty 的布局在 main.css —— 那里才是全局
 * 结构的真值。这里只管组件自己的东西，避免两处定义互相覆盖。 */

/*
 * 孤儿组：标出"这不是正常的分组"。
 *
 * 原来用的是四边虚线框。问题是它里面还套着 .ws-sessions 的左侧树线
 * 和每个 .sess 自己的边框 —— 三层框叠在一起，虚线和实线互相干扰，
 * 反而不如没有框清楚。
 *
 * 现在只靠两样东西区分：左侧树线用 --warn 而不是 --border（颜色不同），
 * 标题用斜体。正好和普通工作区形成对比，又不多画一道线。
 */
.ws-orphan {
  padding: 2px 0 8px;
}

.ws-orphan-head {
  display: flex;
  align-items: center;
  gap: 6px;
}

.ws-orphan .ws-name {
  color: var(--dim);
  font-style: italic;
}

/* 树线换个颜色就是最轻量的"这里不一样"信号，不用再加一层框。
 * 缩进和间距沿用 main.css 的 .ws-sessions，这里只改颜色。 */
.ws-orphan .ws-sessions {
  border-left-color: var(--warn);
}
</style>
