<script setup>
import { ref, computed, onMounted } from 'vue'
import { message } from 'ant-design-vue'
import { getSkills, getSkillFavorites, setSkillFavorite, getSkillsCheatsheet } from '@/api'
import SkillDialog from '@/components/SkillDialog.vue'
import { copyToClipboard } from '@/utils/clipboard'

const skills = ref([])
const summary = ref({})
const skillsLoading = ref(false)
const skillFilter = ref('')
const sourceFilter = ref('all')
const categoryFilter = ref('all')
const quickOnly = ref(false)
const skillDialog = ref({ visible: false, skill: null })
const favs = ref([])
const favLoading = ref(false)
const exporting = ref(false)

function favKey(s) {
  return `${s.slug}__${s.source}`
}
function isFav(s) {
  return favs.value.includes(favKey(s))
}

async function loadFavs() {
  try {
    const d = await getSkillFavorites()
    favs.value = d.favorites || []
  }
  catch { /* 收藏加载失败不阻塞 */ }
}

async function toggleFav(s, e) {
  e.stopPropagation()
  const key = favKey(s)
  const willFav = !isFav(s)
  favLoading.value = true
  try {
    const d = await setSkillFavorite({ key, favorite: willFav })
    favs.value = d.favorites || []
    message.success(willFav ? `已收藏 ${s.name}` : `已取消收藏 ${s.name}`)
  }
  catch (err) {
    message.error('收藏操作失败: ' + (err?.message || err))
  }
  finally {
    favLoading.value = false
  }
}

async function loadSkills() {
  skillsLoading.value = true
  try {
    const d = await getSkills()
    skills.value = d.skills || []
    summary.value = d.summary || {}
  }
  catch (e) {
    message.error('加载技能失败: ' + (e?.message || e))
  }
  finally {
    skillsLoading.value = false
  }
}

/** 选中代码块里的命令（复制被浏览器拒绝时的兜底：用户按 ⌘C 即可） */
function selectCmdText(ev) {
  const box = ev?.target?.closest?.('.wb-cmd')?.querySelector('.wb-cmd-code')
  if (!box)
    return false
  const range = document.createRange()
  range.selectNodeContents(box)
  const sel = window.getSelection()
  sel.removeAllRanges()
  sel.addRange(range)
  return true
}

/** 复制一行命令到剪贴板；两层兜底：execCommand → 自动选中让用户 ⌘C */
async function copyText(text, tip = '已复制', ev = null) {
  if (await copyToClipboard(text)) {
    message.success(tip)
    return
  }
  if (selectCmdText(ev))
    message.info('浏览器拒绝了剪贴板，已帮你选中命令 —— 按 ⌘C / Ctrl+C 即可')
  else
    message.warning('复制失败，请手动选中命令')
}

/** 导出速查表：落一份 .md 下载；剪贴板可用时顺便复制全文 */
async function exportCheatsheet() {
  exporting.value = true
  try {
    const md = await getSkillsCheatsheet()
    const copied = await copyToClipboard(md)
    message.success(copied
      ? `速查表已复制到剪贴板并下载（${md.split('\n').length} 行）`
      : '速查表已下载（剪贴板被浏览器拒绝，用下载的 .md 即可）')
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'hermes-skills-cheatsheet.md'
    a.click()
    URL.revokeObjectURL(a.href)
  }
  catch (e) {
    message.error('导出失败: ' + (e?.message || e))
  }
  finally {
    exporting.value = false
  }
}

const countBySource = computed(() => {
  const c = { hermes: 0, builtin: 0, claude: 0 }
  skills.value.forEach((s) => { c[s.source] = (c[s.source] || 0) + 1 })
  return c
})

const favCount = computed(() => skills.value.filter(s => isFav(s)).length)
const quickCount = computed(() => skills.value.filter(s => s.has_quick).length)

/* ---- 使用统计（后端扫 Hermes session 历史得出） ---- */
const usedCount = computed(() => summary.value.used_skills || 0)
const useTotal = computed(() => summary.value.usage_total || 0)
const archivedUsed = computed(() => summary.value.archived_used || [])
/* 归档告警里排除「已保留」的（它们单独在保留行里说明，避免重复出现） */
const archivedOthers = computed(() => archivedUsed.value.filter(a => !a.reserved))
/* 「保留但暂不启用」—— 留着但不占优先位（配置在 backend/skill_reserved.json） */
const reservedUsed = computed(() => summary.value.reserved_used || [])
const reservedCount = computed(() => summary.value.reserved || reservedUsed.value.length)
const scoreRule = computed(() => summary.value.score_rule || {})

/* 排序口径：综合（次数 × 最近）/ 按次数 / 按最近 —— 后台默认给综合分 */
const hotSort = ref('score')
const topUsed = computed(() => {
  const rows = [...(summary.value.top_used || [])]
  if (hotSort.value === 'count')
    return rows.sort((a, b) => b.interactive - a.interactive || b.last_ts - a.last_ts)
  if (hotSort.value === 'recent')
    return rows.sort((a, b) => b.last_ts - a.last_ts || b.interactive - a.interactive)
  return rows // 后端已按 score 排好
})

/** 「最近」显示成 25 分钟前 / 3 小时前 / 5 天前 */
function lastAgo(str) {
  if (!str)
    return ''
  const t = new Date(str.replace(/-/g, '/')).getTime()
  if (!t)
    return str.slice(0, 10)
  const diff = (Date.now() - t) / 1000
  if (diff < 3600)
    return `${Math.max(1, Math.round(diff / 60))} 分钟前`
  if (diff < 86400)
    return `${Math.round(diff / 3600)} 小时前`
  if (diff < 86400 * 30)
    return `${Math.round(diff / 86400)} 天前`
  return str.slice(0, 10)
}

/** 点「最近用过」的名字：还在库里就开详情；归档/保留的就说明情况 */
function openHot(row) {
  const s = skills.value.find(x => x.slug === row.slug || x.name === row.slug)
  if (s) {
    openSkill(s)
    return
  }
  if (row.reserved) {
    message.info(`${row.slug}：${row.reserved_note || '保留但暂不启用'}｜历史被加载 ${row.count} 次，最近 ${row.last}`)
    return
  }
  message.info(`${row.slug} 已归档（不在活跃技能库里），历史被加载过 ${row.count} 次`)
}

/** 保留项（含仍在被哪些定时任务加载）的完整说明 */
function reservedTip(row) {
  const parts = [`${row.slug}`, row.reserved_note || '保留但暂不启用']
  if (row.reserved_by && row.reserved_by.length)
    parts.push(`仍在被调用：${row.reserved_by.join('；')}`)
  return parts.join('｜')
}

const categoryOptions = computed(() => {
  const c = {}
  skills.value.forEach((s) => { c[s.category_label] = (c[s.category_label] || 0) + 1 })
  return Object.entries(c).sort((a, b) => b[1] - a[1])
})

const filteredSkills = computed(() => {
  const q = skillFilter.value.trim().toLowerCase()
  let list = skills.value
  if (sourceFilter.value !== 'all')
    list = list.filter(s => s.source === sourceFilter.value)
  if (categoryFilter.value !== 'all')
    list = list.filter(s => s.category_label === categoryFilter.value)
  if (quickOnly.value)
    list = list.filter(s => s.has_quick)
  if (q) {
    list = list.filter(s =>
      s.name.toLowerCase().includes(q)
      || (s.slug || '').toLowerCase().includes(q)
      || s.description.toLowerCase().includes(q)
      || (s.keywords || []).some(k => k.toLowerCase().includes(q))
      || (s.commands || []).some(c => (c.cmd || '').toLowerCase().includes(q)),
    )
  }
  return list
})

/** ⚡ 常用命令区：只在没有搜索词时按原顺序展示（有命令的都排在最前） */
const quickSkills = computed(() => {
  if (skillFilter.value.trim())
    return filteredSkills.value.filter(s => s.has_quick)
  return filteredSkills.value.filter(s => s.has_quick)
})

/** 其余技能按分类分组 */
const groupedSkills = computed(() => {
  const groups = {}
  filteredSkills.value.filter(s => !s.has_quick).forEach((s) => {
    (groups[s.category_label] = groups[s.category_label] || []).push(s)
  })
  return Object.entries(groups)
    .sort((a, b) => b[1].length - a[1].length)
    .map(([label, list]) => ({ label, list }))
})

function sourceChar(s) {
  return s.source === 'hermes' ? '我' : (s.source === 'builtin' ? '内' : 'C')
}

function openSkill(skill) {
  skillDialog.value = { visible: true, skill }
}

function onCardCopy(s, e) {
  e.stopPropagation()
  copyText(s.commands[0].cmd, `已复制命令：${s.commands[0].label}`)
}

onMounted(() => {
  loadSkills()
  loadFavs()
})
</script>

<template>
  <div class="wb-skills">
    <!-- Header Bar -->
    <div class="wb-skills-header">
      <div class="wb-skills-header-left">
        <h2 class="wb-page-title">🧩 Skill 目录</h2>
        <a-tag color="blue">{{ skillsLoading ? '…' : skills.length }} 个</a-tag>
        <a-tag v-if="quickCount" color="gold">⚡ {{ quickCount }} 个带常用命令</a-tag>
        <a-tag v-if="usedCount" color="red">🔥 {{ usedCount }} 个用过 · {{ useTotal }} 次</a-tag>
        <a-tag v-if="reservedCount" color="default" title="留着但不占优先位，后续有对应节点（如上线）再复用">🅿️ {{ reservedCount }} 个保留</a-tag>
        <a-tag v-if="favCount" color="orange">⭐ {{ favCount }} 收藏</a-tag>
        <span class="wb-page-hint">我的 {{ countBySource.hermes }} · 自带 {{ countBySource.builtin }} · Claude {{ countBySource.claude }}｜点卡片看用途与命令</span>
      </div>
      <div class="wb-skills-header-right">
        <a-button size="small" :loading="exporting" @click="exportCheatsheet">
          导出速查表
        </a-button>
        <a-button size="small" @click="loadSkills">刷新</a-button>
      </div>
    </div>

    <!-- Toolbar -->
    <div class="wb-skills-toolbar">
      <a-input
        v-model:value="skillFilter"
        placeholder="搜能力 / 用途 / 触发词 / 命令…"
        allow-clear
        style="width: 300px"
        size="small"
      />
      <a-select v-model:value="sourceFilter" style="width: 140px" size="small">
        <a-select-option value="all">全部来源</a-select-option>
        <a-select-option value="hermes">我的技能 ({{ countBySource.hermes }})</a-select-option>
        <a-select-option value="builtin">Hermes 自带 ({{ countBySource.builtin }})</a-select-option>
        <a-select-option value="claude">Claude 技能 ({{ countBySource.claude }})</a-select-option>
      </a-select>
      <a-select v-model:value="categoryFilter" style="width: 170px" size="small">
        <a-select-option value="all">全部分类</a-select-option>
        <a-select-option v-for="[label, n] in categoryOptions" :key="label" :value="label">
          {{ label }} ({{ n }})
        </a-select-option>
      </a-select>
      <a-checkbox v-model:checked="quickOnly" style="font-size: 12px">只看带命令的</a-checkbox>
      <span class="wb-toolbar-count">命中 {{ filteredSkills.length }}</span>
    </div>

    <a-skeleton :loading="skillsLoading" active>
      <!-- 🕘 最近用过（扫 Hermes session 历史得出：次数 × 最近使用时间 复合排序） -->
      <section v-if="topUsed.length && !skillFilter.trim()" class="wb-hot">
        <div class="wb-section-title">
          <span>🕘 最近用过</span>
          <span class="wb-section-hint">
            综合排序 = 次数 × 最近使用时间（每 {{ scoreRule.half_life_days || 30 }} 天权重折半）· 共 {{ useTotal }} 次加载 / {{ usedCount }} 个用过 · 点名字看详情与命令
          </span>
        </div>
        <div class="wb-hot-bar">
          <a-radio-group v-model:value="hotSort" size="small" button-style="solid" class="wb-hot-sort">
            <a-radio-button value="score">
              综合
            </a-radio-button>
            <a-radio-button value="count">
              按次数
            </a-radio-button>
            <a-radio-button value="recent">
              按最近
            </a-radio-button>
          </a-radio-group>
        </div>
        <div class="wb-hot-list">
          <div
            v-for="(row, i) in topUsed"
            :key="'h' + row.slug"
            class="wb-hot-chip"
            :class="{ 'wb-hot-chip-out': !row.in_library, 'wb-hot-chip-res': row.reserved }"
            :title="`${row.name}｜交互 ${row.interactive} 次 · 自动 ${row.cron} 次｜最近 ${row.last}｜评分 ${row.score}`"
            @click="openHot(row)"
          >
            <span class="wb-hot-rank">{{ i + 1 }}</span>
            <span class="wb-hot-name">{{ row.name }}</span>
            <span class="wb-hot-num">🔥 {{ row.interactive }}</span>
            <span class="wb-hot-last">{{ lastAgo(row.last) }}</span>
            <span class="wb-hot-score">{{ row.score }}</span>
            <span v-if="row.reserved" class="wb-hot-tag">保留</span>
          </div>
        </div>
        <!-- 保留但暂不启用：留着手头，不占优先位（backend/skill_reserved.json） -->
        <div v-if="reservedUsed.length" class="wb-hot-reserved">
          🅿️ 保留但暂不启用（东西留着，后续有对应节点再复用）：
          <span
            v-for="r in reservedUsed"
            :key="'r' + r.slug"
            class="wb-hot-res"
            :title="reservedTip(r)"
            @click="openHot(r)"
          >
            {{ r.slug }}<template v-if="r.reserved_by && r.reserved_by.length"> · 仍被 {{ r.reserved_by.length }} 个定时任务加载</template>
          </span>
        </div>
        <div v-if="archivedOthers.length" class="wb-hot-archived">
          ⚠️ 这些已归档（不在活跃库里），但历史仍在被调用：
          <span
            v-for="a in archivedOthers.slice(0, 6)"
            :key="'a' + a.slug"
            class="wb-hot-arch"
            :title="`交互 ${a.interactive} 次 / 自动 ${a.cron} 次｜最近 ${a.last}`"
            @click="openHot(a)"
          >
            {{ a.slug }} ×{{ a.count }}
          </span>
        </div>
      </section>

      <!-- ⚡ 常用命令（免记） -->
      <section v-if="quickSkills.length" class="wb-quick">
        <div class="wb-section-title">
          <span>⚡ 常用命令</span>
          <span class="wb-section-hint">点「复制」直接粘到终端；命令原文存在 backend/skill_commands.json</span>
        </div>
        <div class="wb-quick-list">
          <div v-for="s in quickSkills" :key="'q' + favKey(s)" class="wb-quick-card">
            <div class="wb-quick-head">
              <b class="wb-quick-name">{{ s.name }}</b>
              <a-tag :color="s.source === 'hermes' ? 'blue' : 'purple'" style="font-size: 11px; margin: 0">
                {{ s.category_label }}
              </a-tag>
              <span
                v-if="s.usage"
                class="wb-quick-used"
                :title="`交互 ${s.usage.interactive} 次 · 自动 ${s.usage.cron} 次 · 最近 ${s.usage.last}`"
              >🔥 {{ s.usage.count }}</span>
              <span
                class="wb-skill-star"
                :class="{ active: isFav(s) }"
                :title="isFav(s) ? '取消收藏' : '收藏置顶'"
                @click="toggleFav(s, $event)"
              >⭐</span>
              <a class="wb-quick-more" @click="openSkill(s)">详情 ›</a>
            </div>
            <p class="wb-quick-desc">{{ s.description }}</p>
            <div v-for="(c, i) in s.commands" :key="i" class="wb-cmd">
              <div class="wb-cmd-top">
                <span class="wb-cmd-label">{{ c.label }}</span>
                <a-button size="small" type="link" style="padding: 0 4px" @click="copyText(c.cmd, '已复制', $event)">复制</a-button>
              </div>
              <pre class="wb-cmd-code">{{ c.cmd }}</pre>
              <div v-if="c.cwd" class="wb-cmd-note">目录：{{ c.cwd }}</div>
              <div v-if="c.note" class="wb-cmd-note">{{ c.note }}</div>
            </div>
          </div>
        </div>
      </section>

      <!-- 全部技能 -->
      <section v-for="g in groupedSkills" :key="g.label" class="wb-group">
        <div class="wb-section-title">
          <span>{{ g.label }}</span>
          <span class="wb-section-hint">{{ g.list.length }} 个</span>
        </div>
        <div class="wb-skill-grid">
          <div
            v-for="s in g.list"
            :key="favKey(s)"
            class="wb-skill-card"
            :class="{ 'wb-skill-card-fav': isFav(s) }"
            @click="openSkill(s)"
          >
            <div class="wb-skill-content">
              <div class="wb-skill-top">
                <span class="wb-skill-name">{{ s.name }}</span>
                <div class="wb-skill-badges">
                  <span
                    class="wb-skill-source"
                    :class="`wb-source-${s.source}`"
                    :title="s.source_label"
                  >{{ sourceChar(s) }}</span>
                  <span
                    class="wb-skill-star"
                    :class="{ active: isFav(s) }"
                    :title="isFav(s) ? '取消收藏' : '收藏置顶'"
                    @click="toggleFav(s, $event)"
                  >⭐</span>
                </div>
              </div>
              <p class="wb-skill-desc">{{ s.description }}</p>
              <div class="wb-skill-foot">
                <span
                  v-if="s.keywords && s.keywords.length"
                  class="wb-skill-kw"
                  :title="s.keywords.join('、')"
                >触发：{{ s.keywords.slice(0, 3).join('、') }}</span>
                <span v-else />
                <span class="wb-skill-meta">
                  <span
                    v-if="s.usage"
                    class="wb-skill-used"
                    :title="`交互 ${s.usage.interactive} 次 · 自动 ${s.usage.cron} 次 · 最近 ${s.usage.last}`"
                  >🔥 {{ s.usage.count }}</span>
                  <span
                    v-if="s.reserved"
                    class="wb-skill-res"
                    :title="reservedTip({ slug: s.slug, reserved_note: s.reserved_note, reserved_by: s.reserved_by })"
                  >🅿️ 保留</span>
                  <a v-if="s.has_quick" class="wb-mini-btn" @click="onCardCopy(s, $event)">复制命令</a>
                  <template v-else-if="s.scripts">📜 {{ s.scripts }}</template>
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <a-empty v-if="!skillsLoading && !filteredSkills.length" description="没匹配到技能" style="padding: 60px 0" />
    </a-skeleton>

    <SkillDialog v-model:visible="skillDialog.visible" :skill="skillDialog.skill" />
  </div>
</template>

<style scoped>
.wb-skills {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.wb-skills-header,
.wb-skills-header-left,
.wb-skills-header-right,
.wb-skills-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wb-skills-header {
  justify-content: space-between;
}
.wb-page-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.3px;
  color: var(--wb-text-primary);
}
.wb-page-hint {
  font-size: 12px;
  color: var(--wb-text-tertiary);
}
.wb-skills-toolbar {
  padding: 10px 12px;
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-md);
}
.wb-toolbar-count {
  margin-left: auto;
  font-size: 12px;
  color: var(--wb-text-tertiary);
  font-family: var(--wb-font-mono);
}

.wb-section-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin: 4px 0 10px;
  font-size: 14px;
  font-weight: 600;
  color: var(--wb-text-primary);
}
.wb-section-hint {
  font-size: 12px;
  font-weight: 400;
  color: var(--wb-text-tertiary);
}

/* ---- 🕘 最近用过 ---- */
.wb-hot {
  margin-bottom: 10px;
}
.wb-hot-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.wb-hot-chip {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 5px 10px 5px 6px;
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: 999px;
  cursor: pointer;
  transition: all var(--wb-transition);
}
.wb-hot-chip:hover {
  border-color: var(--wb-accent);
  box-shadow: var(--wb-shadow-sm);
  transform: translateY(-1px);
}
.wb-hot-chip-out {
  opacity: 0.62;
  border-style: dashed;
}
.wb-hot-rank {
  width: 18px;
  height: 18px;
  flex: none;
  border-radius: 50%;
  background: var(--wb-bg-secondary);
  color: var(--wb-text-tertiary);
  font-size: 10px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--wb-font-mono);
}
.wb-hot-chip:nth-child(1) .wb-hot-rank {
  background: rgba(239, 68, 68, 0.14);
  color: #c2410c;
}
.wb-hot-chip:nth-child(2) .wb-hot-rank,
.wb-hot-chip:nth-child(3) .wb-hot-rank {
  background: rgba(245, 158, 11, 0.16);
  color: #a16207;
}
.wb-hot-name {
  font-size: 12.5px;
  font-family: var(--wb-font-mono);
  color: var(--wb-text-primary);
}
.wb-hot-num {
  font-size: 11.5px;
  font-family: var(--wb-font-mono);
  color: var(--wb-danger);
}
.wb-hot-last {
  font-size: 11px;
  color: var(--wb-text-quaternary);
}
.wb-hot-bar {
  margin: 0 0 8px;
}
.wb-hot-score {
  font-size: 10.5px;
  font-family: var(--wb-font-mono);
  color: var(--wb-text-quaternary);
  padding-left: 6px;
  border-left: 1px solid var(--wb-border);
}
.wb-hot-chip-res {
  border-style: dashed;
}
.wb-hot-tag {
  font-size: 10px;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--wb-bg-secondary);
  color: var(--wb-text-tertiary);
}
.wb-hot-reserved {
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
  line-height: 1.9;
}
.wb-hot-res {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 8px;
  background: var(--wb-bg-secondary);
  border: 1px dashed var(--wb-border);
  border-radius: 999px;
  font-family: var(--wb-font-mono);
  font-size: 11px;
  cursor: pointer;
}
.wb-hot-res:hover {
  border-color: var(--wb-accent);
  color: var(--wb-text-primary);
}
.wb-skill-res {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--wb-bg-secondary);
  color: var(--wb-text-tertiary);
  border: 1px dashed var(--wb-border);
}
.wb-hot-archived {
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
  line-height: 1.9;
}
.wb-hot-arch {
  display: inline-block;
  margin-left: 6px;
  cursor: pointer;
  padding: 1px 7px;
  background: var(--wb-bg-secondary);
  border: 1px dashed var(--wb-border);
  border-radius: 999px;
  font-family: var(--wb-font-mono);
  font-size: 11px;
}

/* ---- ⚡ 常用命令 ---- */
.wb-quick {
  margin-bottom: 8px;
}
.wb-quick-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(460px, 1fr));
  gap: 12px;
}
.wb-quick-card {
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-left: 3px solid var(--wb-accent);
  border-radius: var(--wb-radius-md);
  padding: 12px 14px;
  box-shadow: var(--wb-shadow-xs);
}
.wb-quick-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.wb-quick-name {
  font-size: 14px;
  font-family: var(--wb-font-mono);
  color: var(--wb-text-primary);
}
.wb-quick-more {
  margin-left: auto;
  font-size: 12px;
  color: var(--wb-accent);
}
.wb-quick-desc {
  font-size: 12px;
  color: var(--wb-text-tertiary);
  margin: 6px 0 10px;
  line-height: 1.55;
}
.wb-cmd + .wb-cmd {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--wb-border);
}
.wb-cmd-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.wb-cmd-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--wb-text-secondary);
}
.wb-cmd-code {
  margin: 4px 0 0;
  padding: 8px 10px;
  background: var(--wb-bg-secondary);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-sm);
  font-family: var(--wb-font-mono);
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--wb-text-secondary);
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 96px;
  overflow: auto;
}
.wb-cmd-note {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
}

/* ---- 全部技能 ---- */
.wb-group {
  margin-bottom: 14px;
}
.wb-skill-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
  gap: 10px;
}
.wb-skill-card {
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-md);
  cursor: pointer;
  transition: all var(--wb-transition);
  position: relative;
}
.wb-skill-card:hover {
  box-shadow: var(--wb-shadow-md);
  border-color: var(--wb-border-focus);
  transform: translateY(-1px);
}
.wb-skill-card-fav {
  border-color: rgba(245, 166, 35, 0.35);
  box-shadow: 0 0 0 1px rgba(245, 166, 35, 0.12);
}
.wb-skill-content {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  height: 100%;
}
.wb-skill-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}
.wb-skill-name {
  font-weight: 600;
  font-size: 13.5px;
  font-family: var(--wb-font-mono);
  color: var(--wb-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wb-skill-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
.wb-skill-source {
  width: 18px;
  height: 18px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  font-weight: 700;
}
.wb-source-hermes {
  background: rgba(94, 106, 210, 0.14);
  color: #5e63d5;
}
.wb-source-builtin {
  background: rgba(34, 197, 94, 0.14);
  color: #15803d;
}
.wb-source-claude {
  background: rgba(124, 58, 237, 0.12);
  color: #7c3aed;
}
.wb-skill-star {
  font-size: 13px;
  cursor: pointer;
  user-select: none;
  opacity: 0.28;
  filter: grayscale(1);
  transition: all var(--wb-transition);
}
.wb-skill-star.active {
  opacity: 1;
  filter: none;
}
.wb-skill-star:hover {
  opacity: 1;
  filter: none;
  transform: scale(1.15);
}
.wb-skill-desc {
  font-size: 12px;
  color: var(--wb-text-tertiary);
  margin: 0 0 8px;
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 54px;
}
.wb-skill-foot {
  margin-top: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: var(--wb-text-quaternary);
}
.wb-skill-kw {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wb-skill-meta {
  flex: none;
  font-family: var(--wb-font-mono);
}
.wb-mini-btn {
  color: var(--wb-accent);
}
.wb-quick-used,
.wb-skill-used {
  margin-right: 6px;
  font-size: 11px;
  font-family: var(--wb-font-mono);
  color: var(--wb-danger);
  opacity: 0.85;
}
</style>
