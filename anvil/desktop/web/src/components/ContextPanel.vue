<template>
  <div v-if="visible">
    <div class="overlay" @click="$emit('close')" />
    <div class="ctx-panel">
      <div class="ctx-head">
        <span class="title">上下文</span>
        <label class="toggle" title="拉取 system prompt 全文与最近消息（内容较多）">
          <input :checked="debug" type="checkbox" @change="toggleDebug($event)" />
          debug
        </label>
        <span class="spacer" />
        <button class="icon-btn ctx-close" title="关闭 (Esc)" @click="$emit('close')">✕</button>
      </div>

      <div class="ctx-stats">
        <template v-if="data">
          <div class="stat total">
            <div class="k">total</div>
            <div class="v">~{{ fmt(data.total_tokens) }}</div>
            <div class="sub">tokens</div>
          </div>
          <div class="stat">
            <div class="k">system</div>
            <div class="v">~{{ fmt(data.system_tokens) }}</div>
            <div class="sub">{{ fmt(data.system_chars) }} 字符</div>
          </div>
          <div class="stat">
            <div class="k">tools</div>
            <div class="v">~{{ fmt(data.tools_tokens) }}</div>
            <div class="sub">schemas</div>
          </div>
          <div class="stat">
            <div class="k">messages</div>
            <div class="v">~{{ fmt(data.messages_tokens) }}</div>
            <div class="sub">{{ data.message_count }} 条</div>
          </div>
          <div class="stat">
            <div class="k">mode</div>
            <div class="v">{{ data.mode }}</div>
            <div class="sub">{{ data.model }}</div>
          </div>
        </template>
        <div v-else class="ctx-note">{{ error || '读取中…' }}</div>
      </div>

      <div class="ctx-body">
        <template v-if="data">
          <template v-if="!debug">
            <div class="ctx-note">
              勾选上方的 <b>debug</b> 可展开 system prompt 全文与最近
              {{ msgLimit }} 条消息。
              <br />
              token 为本地估算（tiktoken <code>cl100k_base</code>），与实际计费存在偏差，只看量级即可。
            </div>
          </template>

          <template v-else>
            <section v-if="sectionRows.length">
              <h4>system prompt 分段</h4>
              <pre class="ctx-pre"><div v-for="[k, v] in sectionRows" :key="k">{{ k }}: <b>{{ v }}</b> 字符</div></pre>
            </section>

            <section v-if="data.tools && data.tools.length">
              <h4>工具（声明顺序）</h4>
              <pre class="ctx-pre">{{ data.tools.join(' → ') }}</pre>
            </section>

            <section v-if="data.system_prompt">
              <h4>
                system prompt
                <span class="cnt">{{ data.system_prompt.length }} 字符</span>
              </h4>
              <pre class="ctx-pre ctx-prompt">{{ data.system_prompt }}</pre>
            </section>

            <section>
              <h4 v-if="data.messages && data.messages.length">
                最近消息
                <span class="cnt">{{ data.messages.length }} / {{ data.message_count }}</span>
              </h4>
              <h4 v-else>最近消息</h4>

              <div v-if="!data.messages || !data.messages.length" class="ctx-note">
                这个会话还没有消息。
              </div>
              <div v-for="m in data.messages" :key="m.index" class="ctx-msg">
                <div class="mh">
                  <span class="role" :class="m.role">{{ m.role }}</span>
                  <span v-if="m.name" class="meta">{{ m.name }}</span>
                  <span class="spacer" />
                  <span class="meta">
                    #{{ m.index }} · {{ m.chars }} 字符 · ~{{ m.tokens }} tok
                  </span>
                </div>
                <div class="mbody">{{ m.content }}</div>
              </div>
            </section>
          </template>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  data: { type: Object, default: null },
  error: { type: String, default: '' },
  debug: { type: Boolean, default: false },
  msgLimit: { type: Number, default: 8 },
})
const emit = defineEmits(['close', 'update:debug'])

const fmt = (n) => (n || 0).toLocaleString()

const sectionRows = computed(() =>
  Object.entries(props.data?.system_sections || {})
)

function toggleDebug(e) {
  emit('update:debug', e.target.checked)
}
</script>
