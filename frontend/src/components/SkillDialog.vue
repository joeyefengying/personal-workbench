<script setup>
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { openSkill } from '@/api'
import { copyToClipboard } from '@/utils/clipboard'

const props = defineProps({
  skill: { type: Object, default: null },
  visible: { type: Boolean, default: false },
})
const emit = defineEmits(['update:visible'])

const opening = ref(false)

function close() {
  emit('update:visible', false)
}

async function launch() {
  opening.value = true
  try {
    const r = await openSkill({ slug: props.skill.slug })
    if (r.ok)
      message.success(r.msg || '已在 Terminal 打开对话')
    else
      message.error(r.error || '启动失败')
    close()
  }
  catch (e) {
    message.error(e?.message || '启动失败')
  }
  finally {
    opening.value = false
  }
}

async function copyCmd(cmd, label, ev = null) {
  if (await copyToClipboard(cmd)) {
    message.success(`已复制：${label || '命令'}`)
    return
  }
  const box = ev?.target?.closest?.('.sd-cmd')?.querySelector('.sd-cmd-code')
  if (box) {
    const range = document.createRange()
    range.selectNodeContents(box)
    const sel = window.getSelection()
    sel.removeAllRanges()
    sel.addRange(range)
    message.info('浏览器拒绝了剪贴板，已帮你选中命令 —— 按 ⌘C / Ctrl+C 即可')
  }
  else {
    message.warning('复制失败，请手动选中命令')
  }
}
</script>

<template>
  <a-modal
    :visible="visible"
    :title="skill ? `${skill.source === 'hermes' ? '🧩' : (skill.source === 'builtin' ? '📦' : '📚')} ${skill.name}` : ''"
    :footer="null"
    width="680px"
    @cancel="close"
  >
    <template v-if="skill">
      <div class="sd-head">
        <div class="sd-icon" :class="`sd-icon-${skill.source}`">
          {{ skill.source === 'hermes' ? '🧩' : (skill.source === 'builtin' ? '📦' : '📚') }}
        </div>
        <div style="flex:1">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <b style="font-size:15px;font-family:var(--wb-font-mono)">{{ skill.name }}</b>
            <a-tag :color="skill.source === 'hermes' ? 'blue' : (skill.source === 'builtin' ? 'green' : 'purple')" style="font-size:11px">
              {{ skill.source_label || skill.source }}
            </a-tag>
            <a-tag style="font-size:11px">{{ skill.category_label || skill.category }}</a-tag>
            <a-tag v-if="skill.scripts" style="font-size:11px">📜 {{ skill.scripts }} 个脚本</a-tag>
            <a-tag v-if="skill.refs" style="font-size:11px">📄 {{ skill.refs }} 篇参考</a-tag>
          </div>
          <p class="sd-desc">{{ skill.description }}</p>
        </div>
      </div>

      <div v-if="skill.keywords && skill.keywords.length" class="sd-block">
        <div class="sd-block-title">触发词</div>
        <div class="sd-kw">
          <a-tag v-for="k in skill.keywords" :key="k" style="font-size:11px">{{ k }}</a-tag>
        </div>
      </div>

      <div class="sd-block">
        <div class="sd-block-title">怎么用（复制即用）</div>
        <div v-for="(c, i) in skill.commands" :key="i" class="sd-cmd">
          <div class="sd-cmd-top">
            <span class="sd-cmd-label">{{ c.label }}</span>
            <a-button size="small" type="link" style="padding:0 4px" @click="copyCmd(c.cmd, c.label, $event)">复制</a-button>
          </div>
          <pre class="sd-cmd-code">{{ c.cmd }}</pre>
          <div v-if="c.cwd" class="sd-cmd-note">目录：{{ c.cwd }}</div>
          <div v-if="c.note" class="sd-cmd-note">{{ c.note }}</div>
        </div>
      </div>

      <div class="sd-block">
        <div class="sd-block-title">装在哪</div>
        <code class="sd-path">{{ skill.path }}</code>
      </div>

      <div class="sd-actions">
        <a-button @click="copyCmd(skill.path, '路径', $event)">复制路径</a-button>
        <a-button @click="close">关闭</a-button>
        <a-button type="primary" :loading="opening" @click="launch">
          打开对话（hermes chat --skills {{ skill.slug }}）
        </a-button>
      </div>
    </template>
  </a-modal>
</template>

<style scoped>
.sd-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.sd-icon {
  width: 46px;
  height: 46px;
  border-radius: 10px;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
}
.sd-icon-hermes { background: linear-gradient(135deg, #5e63d5, #7170ff); }
.sd-icon-builtin { background: linear-gradient(135deg, #15803d, #22c55e); }
.sd-icon-claude { background: linear-gradient(135deg, #7c3aed, #a855f7); }

.sd-desc {
  font-size: 13px;
  color: var(--wb-text-secondary);
  margin: 8px 0 0;
  line-height: 1.6;
}
.sd-block {
  margin-top: 16px;
}
.sd-block-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--wb-text-secondary);
  margin-bottom: 6px;
}
.sd-kw {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.sd-cmd + .sd-cmd {
  margin-top: 10px;
}
.sd-cmd-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sd-cmd-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--wb-text-secondary);
}
.sd-cmd-code {
  margin: 4px 0 0;
  padding: 9px 11px;
  background: var(--wb-bg-secondary);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-sm);
  font-family: var(--wb-font-mono);
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--wb-text-secondary);
  white-space: pre-wrap;
  word-break: break-all;
}
.sd-cmd-note {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
}
.sd-path {
  display: block;
  padding: 8px 10px;
  background: var(--wb-bg-secondary);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-sm);
  font-family: var(--wb-font-mono);
  font-size: 11px;
  color: var(--wb-text-tertiary);
  word-break: break-all;
}
.sd-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}
</style>
