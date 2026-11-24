<script setup>
import { ref, computed, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useWorkbenchStore } from '@/store/workbench'
import { openProjectChat, getServicesSummary, scanServices, applyScannedServices } from '@/api'

const store = useWorkbenchStore()
const activeTab = ref('')
const summary = ref(null)
const busy = ref({})          // serviceId -> true  (启停中)
const expanded = ref({})      // projId -> true

const tabs = computed(() => store.categories.map(c => ({ key: c.key, name: c.name })))

watch(
  () => store.categories,
  (cats) => {
    if (cats.length && !activeTab.value)
      activeTab.value = cats[0].key
  },
  { immediate: true },
)

const tabMap = computed(() => {
  const m = {}
  store.categories.forEach(c => { m[c.key] = c })
  return m
})

const KIND_META = {
  web: { label: '页面服务', color: 'blue', icon: '🌐', canOpen: true },
  app: { label: '本地应用', color: 'purple', icon: '🖥️', canOpen: false },
  api: { label: '接口服务', color: 'geekblue', icon: '🔌', canOpen: true },
  static: { label: '静态站', color: 'green', icon: '📄', canOpen: true },
  cli: { label: '命令', color: 'default', icon: '⚡', canOpen: false },
}
function kindOf(s) {
  return KIND_META[s.kind] || KIND_META.web
}

function servicesOf(proj) {
  return proj.services || []
}
function visibleServices(proj) {
  const list = servicesOf(proj)
  if (expanded.value[proj.id] || list.length <= 2)
    return list
  return list.slice(0, 2)
}
function hiddenCount(proj) {
  const list = servicesOf(proj)
  return expanded.value[proj.id] ? 0 : Math.max(0, list.length - 2)
}
function toggleExpand(proj) {
  expanded.value = { ...expanded.value, [proj.id]: !expanded.value[proj.id] }
}

async function loadSummary() {
  try {
    summary.value = await getServicesSummary()
  }
  catch {
    summary.value = null
  }
}
loadSummary()

/* ---------- 服务级动作 ---------- */

/** 后端已算好统一打开地址: openUrl > 零进程挂载点 > 服务 url */
function openTarget(svc) {
  return svc.openTarget || svc.url || ''
}

async function svcStart(svc) {
  busy.value = { ...busy.value, [svc.id]: true }
  try {
    const r = await store.start(svc.id)
    if (r.ok) {
      message.success(r.msg || `${svc.name} 已启动`)
      // 有端口的服务: 等就绪后自动开页面
      if (svc.url && svc.kind !== 'api') {
        for (let i = 0; i < 20; i++) {
          const st = await store.status(svc.id).catch(() => ({ active: false }))
          if (st.active) {
            window.open(svc.url, '_blank')
            break
          }
          await new Promise(res => setTimeout(res, 1200))
        }
      }
    }
    else {
      message.error(r.error || '启动失败')
    }
  }
  finally {
    busy.value = { ...busy.value, [svc.id]: false }
    await store.refresh()
    loadSummary()
  }
}

async function svcStop(svc) {
  busy.value = { ...busy.value, [svc.id]: true }
  try {
    const r = await store.stop(svc.id)
    message.info(r.msg || `${svc.name} 已停止`)
  }
  finally {
    busy.value = { ...busy.value, [svc.id]: false }
    await store.refresh()
    loadSummary()
  }
}

function svcOpen(svc) {
  const url = openTarget(svc)
  if (!url)
    return
  window.open(url, '_blank')
}

async function doOpen(proj) {
  const r = await store.open(proj.id)
  if (r.ok)
    message.success(r.msg || '已打开目录')
  else
    message.error(r.error || '打开失败')
}

async function doChat(proj) {
  const r = await openProjectChat({ proj_id: proj.id })
  if (r.ok)
    message.success(r.msg || '已打开对话')
  else
    message.error(r.error || '打开对话失败')
  store.refresh()
}

/* ---------- 服务扫描 ---------- */

const scanOpen = ref(false)
const scanning = ref(false)
const scanResult = ref(null)
const applying = ref('')
const onlyScan = ref('')

async function doScan() {
  scanning.value = true
  scanOpen.value = true
  try {
    const r = await scanServices(onlyScan.value)
    if (r.ok === false)
      message.error(r.error || '扫描失败')
    else
      scanResult.value = r
  }
  catch (e) {
    message.error(`扫描失败: ${e.message || e}`)
  }
  finally {
    scanning.value = false
  }
}

async function doApply(pj, item) {
  applying.value = item.id
  try {
    const r = await applyScannedServices(pj.id, [item])
    if (r.ok) {
      message.success(r.msg || '已登记')
      await doScan()
      await loadSummary()
      await store.refresh()
    }
    else {
      message.error(r.error || '登记失败')
    }
  }
  catch (e) {
    message.error(`登记失败: ${e.message || e}`)
  }
  finally {
    applying.value = ''
  }
}

/* ---------- 展示辅助 ---------- */

function shortPath(p) {
  return (p || '').replace('/Users/zhanghao/', '~/')
}

function gitTag(proj) {
  const g = proj.git
  if (!g?.isGit)
    return null
  return {
    branch: g.branch || '-',
    dirty: g.dirty,
    remote: g.remote || '本地',
    last: g.lastCommit,
  }
}

function runText(proj) {
  const list = servicesOf(proj)
  if (!list.length)
    return '无服务'
  const n = proj.activeCount || 0
  return n ? `运行中 ${n}/${list.length}` : `未启动 0/${list.length}`
}
</script>

<template>
  <div class="wb-projects">
    <!-- 顶部服务总览 -->
    <div v-if="summary" class="wb-svc-summary">
      <div class="wb-svc-summary-item">
        <span class="wb-svc-summary-num">{{ summary.total }}</span>
        <span class="wb-svc-summary-label">服务总数</span>
      </div>
      <div class="wb-svc-summary-item">
        <span class="wb-svc-summary-num on">{{ summary.running }}</span>
        <span class="wb-svc-summary-label">运行中 / 可用</span>
      </div>
      <div class="wb-svc-summary-item">
        <span class="wb-svc-summary-num">{{ summary.staticInline ?? 0 }}</span>
        <span class="wb-svc-summary-label">零进程静态站</span>
      </div>
      <div class="wb-svc-summary-item">
        <span class="wb-svc-summary-num">{{ summary.staticPort ?? 0 }}</span>
        <span class="wb-svc-summary-label">独立端口静态站</span>
      </div>
      <div class="wb-svc-summary-kinds">
        <a-tag v-for="(n, k) in summary.by_kind" :key="k" :color="(KIND_META[k] || {}).color || 'default'" style="font-size: 11px; margin: 0">
          {{ (KIND_META[k] || {}).icon }} {{ (KIND_META[k] || {}).label || k }} · {{ n }}
        </a-tag>
      </div>
      <a-button size="small" type="text" :loading="scanning" @click="doScan">
        🔍 扫描未登记入口
      </a-button>
      <a-button size="small" type="text" @click="loadSummary(); store.refresh()">
        ↻ 刷新
      </a-button>
    </div>

    <!-- 扫描结果: 磁盘上有哪些入口没登记 -->
    <a-drawer
      v-model:open="scanOpen"
      title="服务扫描 · 磁盘上的入口 vs 已登记"
      placement="right"
      :width="620"
      :body-style="{ padding: '16px 20px' }"
    >
      <div v-if="scanResult">
        <div class="wb-scan-bar">
          <span>{{ scanResult.summary.scanned }} 个入口</span>
          <a-tag color="error">{{ scanResult.summary.missing }} 个未登记</a-tag>
          <a-tag color="orange">{{ scanResult.summary.stale }} 个失效</a-tag>
        </div>
        <p class="wb-scan-hint">
          扫描器按 workspace（pnpm-workspace.yaml / workspaces）展开各子包，识别 dev/serve
          入口、端口与已构建产物；静态站会自动判定「零进程」还是「独立端口」挂载。
        </p>
        <div v-for="pj in scanResult.projects.filter(p => p.missing.length || p.stale.length || p.notes.length)" :key="pj.id" class="wb-scan-proj">
          <div class="wb-scan-proj-head">
            <b>{{ pj.name }}</b>
            <span class="wb-scan-meta">{{ pj.packageManager }} · {{ pj.layout }}{{ pj.isMonorepo ? ' · monorepo' : '' }}</span>
          </div>
          <div v-for="(m, i) in pj.missing" :key="'m' + i" class="wb-scan-item">
            <div class="wb-scan-item-main">
              <a-tag :color="(KIND_META[m.kind] || {}).color || 'default'">{{ (KIND_META[m.kind] || {}).icon }} {{ (KIND_META[m.kind] || {}).label || m.kind }}</a-tag>
              <span class="wb-scan-path">{{ m.staticDir || m.runDir }}</span>
              <span v-if="m.port" class="wb-scan-port">:{{ m.port }}</span>
              <span v-else-if="m.script" class="wb-scan-port">{{ m.script }}</span>
            </div>
            <div class="wb-scan-item-sub">
              {{ m.reason || m.portSource || m.cmd }}
              <template v-if="m.mountMode"> · {{ m.mountMode === 'inline' ? '零进程挂载' : '需独立端口' }}</template>
              <template v-if="m.aliases && m.aliases.length"> · 同内容别名: {{ m.aliases.join(', ') }}</template>
            </div>
            <a-button size="small" type="primary" ghost :loading="applying === m.id" @click="doApply(pj, m)">登记</a-button>
          </div>
          <div v-for="(s, i) in pj.stale" :key="'s' + i" class="wb-scan-item wb-scan-stale">
            <div class="wb-scan-item-main">
              <a-tag color="orange">失效</a-tag>
              <span class="wb-scan-path">{{ s.dir || s.staticDir }}</span>
              <span class="wb-scan-port">{{ s.name || s.id }}</span>
            </div>
            <div class="wb-scan-item-sub">登记的这个目录在磁盘上不存在（项目挪走了或产物已删）</div>
          </div>
          <div v-for="(n, i) in pj.notes" :key="'n' + i" class="wb-scan-note">· {{ n }}</div>
        </div>
      </div>
      <a-spin v-else-if="scanning" />
    </a-drawer>

    <a-skeleton :loading="store.loading" active>
      <a-tabs v-model:activeKey="activeTab" type="card" class="wb-proj-tabs">
        <a-tab-pane v-for="t in tabs" :key="t.key" :tab="`${t.name} (${tabMap[t.key].projects.length})`">
          <div class="wb-proj-grid">
            <div
              v-for="proj in tabMap[t.key].projects"
              :key="proj.id"
              class="wb-proj-card"
            >
              <!-- 卡片头 -->
              <div class="wb-proj-card-head">
                <div class="wb-proj-card-title">
                  <span
                    v-if="servicesOf(proj).length"
                    class="wb-proj-status-dot"
                    :class="{ active: proj.activeCount > 0 }"
                  ></span>
                  {{ proj.name }}
                </div>
                <a-tag
                  v-if="servicesOf(proj).length"
                  :color="proj.activeCount > 0 ? 'success' : 'default'"
                  style="margin: 0; font-size: 11px"
                >
                  {{ runText(proj) }}
                </a-tag>
              </div>

              <div class="wb-proj-card-badges">
                <a-tooltip v-if="proj.hasSession" title="已有项目对话，将续接不重复新建">
                  <a-tag color="cyan" style="margin: 0; font-size: 11px">💬 已建会话</a-tag>
                </a-tooltip>
                <a-tag :color="proj.type === 'doc' ? 'default' : 'blue'" style="margin: 0; font-size: 11px">
                  {{ proj.type === 'doc' ? '文档型' : '可运行' }}
                </a-tag>
              </div>

              <p class="wb-proj-desc">{{ proj.desc }}</p>

              <!-- 服务列表 -->
              <div v-if="servicesOf(proj).length" class="wb-svc-list">
                <div class="wb-svc-list-head">
                  <span>服务 ({{ servicesOf(proj).length }})</span>
                </div>
                <div
                  v-for="svc in visibleServices(proj)"
                  :key="svc.id"
                  class="wb-svc-row"
                  :class="{ busy: busy[svc.id] }"
                >
                  <div class="wb-svc-row-main">
                    <span class="wb-svc-dot" :class="{ active: svc.active, stale: svc.health === 'no-response' }"></span>
                    <span class="wb-svc-name">{{ svc.name }}</span>
                    <a-tag :color="kindOf(svc).color" style="font-size: 10px; margin: 0; line-height: 16px">
                      {{ kindOf(svc).icon }} {{ kindOf(svc).label }}
                    </a-tag>
                    <a-tag v-if="svc.port" color="default" style="font-size: 10px; margin: 0; line-height: 16px">
                      :{{ svc.port }}
                    </a-tag>
                    <a-tag v-if="svc.kind === 'static' && !svc.ready" color="orange" style="font-size: 10px; margin: 0; line-height: 16px">
                      未构建
                    </a-tag>
                    <a-tag v-else-if="svc.kind === 'static' && svc.mountMode === 'port' && !svc.servePort" color="orange" style="font-size: 10px; margin: 0; line-height: 16px">
                      未配 servePort
                    </a-tag>
                    <a-tag v-else-if="svc.kind === 'static' && svc.mountMode === 'inline'" color="green" style="font-size: 10px; margin: 0; line-height: 16px">
                      零进程
                    </a-tag>
                    <a-tag v-if="svc.health === 'no-response'" color="error" style="font-size: 10px; margin: 0; line-height: 16px">
                      端口被占但无响应
                    </a-tag>
                  </div>
                  <div class="wb-svc-row-desc">{{ svc.desc }}</div>
                  <div v-if="svc.note" class="wb-svc-row-hint">⚠️ {{ svc.note }}</div>
                  <div class="wb-svc-row-actions">
                    <a-button
                      v-if="svc.canStart && !svc.active"
                      size="small"
                      type="primary"
                      ghost
                      :loading="busy[svc.id]"
                      @click="svcStart(svc)"
                    >
                      {{ svc.health === 'no-response' ? '重启' : '启动' }}
                    </a-button>
                    <a-button
                      v-if="svc.canStart && svc.active"
                      size="small"
                      danger
                      :loading="busy[svc.id]"
                      @click="svcStop(svc)"
                    >
                      停止
                    </a-button>
                    <a-button
                      v-if="kindOf(svc).canOpen && openTarget(svc)"
                      size="small"
                      @click="svcOpen(svc)"
                    >
                      {{ svc.kind === 'static' ? '📄 打开文档站' : '打开页面' }}
                    </a-button>
                    <span v-if="!svc.canStart && svc.kind === 'static' && svc.mountMode === 'inline'" class="wb-svc-note">
                      零进程，随时可看
                    </span>
                    <span v-if="svc.kind === 'static' && svc.mountMode === 'port'" class="wb-svc-note">
                      站点 base=/，需独立端口（子路径挂载会让站内跳转 404）
                    </span>
                  </div>
                </div>
                <div v-if="hiddenCount(proj)" class="wb-svc-more" @click="toggleExpand(proj)">
                  展开其余 {{ hiddenCount(proj) }} 个服务 ▾
                </div>
                <div v-else-if="expanded[proj.id] && servicesOf(proj).length > 2" class="wb-svc-more" @click="toggleExpand(proj)">
                  收起 ▴
                </div>
              </div>
              <div v-else class="wb-svc-empty">该项目暂无登记服务（文档型 / 纯资料目录）</div>

              <!-- Git -->
              <div v-if="gitTag(proj)" class="wb-proj-git">
                <div class="wb-proj-git-row">
                  <a-tag color="blue" style="font-size: 11px">{{ gitTag(proj).branch }}</a-tag>
                  <a-tag v-if="gitTag(proj).dirty > 0" color="orange" style="font-size: 11px">{{ gitTag(proj).dirty }} 改动</a-tag>
                  <a-tag v-else color="green" style="font-size: 11px">干净</a-tag>
                </div>
                <div class="wb-proj-git-remote">{{ gitTag(proj).remote }}</div>
                <div v-if="gitTag(proj).last" class="wb-proj-git-last">
                  {{ gitTag(proj).last }}
                </div>
              </div>

              <div class="wb-proj-path">{{ shortPath(proj.path) }}</div>

              <div class="wb-proj-actions">
                <a-button size="small" @click="doChat(proj)"> 💬 对话 </a-button>
                <a-button size="small" @click="doOpen(proj)"> 📁 打开目录 </a-button>
              </div>
            </div>
          </div>
        </a-tab-pane>
      </a-tabs>
    </a-skeleton>
  </div>
</template>

<style scoped>
.wb-projects {
  display: flex;
  flex-direction: column;
}

/* ---- 顶部总览 ---- */
/* ---------- 服务扫描抽屉 ---------- */
.wb-scan-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  margin-bottom: 6px;
}
.wb-scan-hint {
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
  line-height: 1.6;
  margin: 0 0 14px;
}
.wb-scan-proj {
  border-top: 1px solid var(--wb-border);
  padding: 12px 0 4px;
}
.wb-scan-proj-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}
.wb-scan-meta {
  font-size: 11px;
  color: var(--wb-text-tertiary);
  font-family: var(--wb-font-mono);
}
.wb-scan-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 0;
  border-bottom: 1px dashed var(--wb-border);
}
.wb-scan-item:last-child { border-bottom: none; }
.wb-scan-item-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.wb-scan-path {
  font-family: var(--wb-font-mono);
  font-size: 12px;
  color: var(--wb-text);
}
.wb-scan-port {
  font-family: var(--wb-font-mono);
  font-size: 11px;
  color: var(--wb-accent);
}
.wb-scan-item-sub {
  flex-basis: 100%;
  font-size: 11px;
  color: var(--wb-text-tertiary);
  line-height: 1.5;
  padding-left: 2px;
}
.wb-scan-stale { opacity: 0.75; }
.wb-scan-note {
  font-size: 11px;
  color: var(--wb-text-tertiary);
  padding: 3px 0;
}

.wb-svc-summary {
  display: flex;
  align-items: center;
  gap: 22px;
  flex-wrap: wrap;
  padding: 12px 16px;
  margin-bottom: 14px;
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-md);
}
.wb-svc-summary-item {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}
.wb-svc-summary-num {
  font-size: 19px;
  font-weight: 700;
  color: var(--wb-text);
  font-variant-numeric: tabular-nums;
}
.wb-svc-summary-num.on {
  color: #27a644;
}
.wb-svc-summary-label {
  font-size: 11px;
  color: var(--wb-text-tertiary);
}
.wb-svc-summary-kinds {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-left: auto;
}

.wb-proj-tabs :deep(.ant-tabs-nav) {
  margin-bottom: 16px;
}

.wb-proj-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
  gap: 16px;
}

.wb-proj-card {
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-md);
  padding: 18px;
  transition: all var(--wb-transition);
  display: flex;
  flex-direction: column;
}
.wb-proj-card:hover {
  box-shadow: var(--wb-shadow-md);
  border-color: var(--wb-border-light);
}

.wb-proj-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.wb-proj-card-title {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.2px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.wb-proj-card-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.wb-proj-status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #d1d5db;
  flex-shrink: 0;
}
.wb-proj-status-dot.active {
  background: #27a644;
  box-shadow: 0 0 0 3px rgba(39, 166, 68, 0.12);
}

.wb-proj-desc {
  min-height: 34px;
  color: var(--wb-text-secondary);
  font-size: 12.5px;
  margin-bottom: 12px;
  line-height: 1.5;
}

/* ---- 服务列表 ---- */
.wb-svc-list {
  background: var(--wb-bg);
  border-radius: var(--wb-radius-sm);
  padding: 10px;
  margin-bottom: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.wb-svc-list-head {
  font-size: 11px;
  color: var(--wb-text-tertiary);
  letter-spacing: 0.4px;
  text-transform: uppercase;
}
.wb-svc-row {
  border: 1px solid var(--wb-border);
  border-radius: 6px;
  padding: 8px 10px;
  background: var(--wb-bg-elevated);
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition: border-color var(--wb-transition);
}
.wb-svc-row:hover {
  border-color: var(--wb-border-light);
}
.wb-svc-row.busy {
  opacity: 0.65;
}
.wb-svc-row-main {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.wb-svc-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #d1d5db;
  flex-shrink: 0;
}
.wb-svc-dot.active {
  background: #27a644;
  box-shadow: 0 0 0 3px rgba(39, 166, 68, 0.12);
}
/* 端口被占用但服务器不作答: 不是"运行中", 也不是"已停止" —— 需要重启 */
.wb-svc-dot.stale {
  background: #fa8c16;
  box-shadow: 0 0 0 3px rgba(250, 140, 22, 0.15);
}
.wb-svc-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--wb-text);
}
.wb-svc-row-desc {
  font-size: 11px;
  color: var(--wb-text-tertiary);
  line-height: 1.45;
  padding-left: 13px;
}
.wb-svc-row-hint {
  font-size: 11px;
  color: #fa8c16;
  line-height: 1.45;
  padding-left: 13px;
  margin-top: 2px;
}
.wb-svc-row-actions {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
  padding-left: 13px;
  margin-top: 2px;
}
.wb-svc-note {
  font-size: 11px;
  color: var(--wb-text-tertiary);
}
.wb-svc-more {
  font-size: 11.5px;
  color: var(--wb-accent, #5e6ad2);
  cursor: pointer;
  padding: 2px 4px;
  user-select: none;
}
.wb-svc-more:hover {
  text-decoration: underline;
}
.wb-svc-empty {
  font-size: 11.5px;
  color: var(--wb-text-tertiary);
  background: var(--wb-bg);
  border-radius: var(--wb-radius-sm);
  padding: 10px 12px;
  margin-bottom: 12px;
}

/* ---- Git / 路径 ---- */
.wb-proj-git {
  font-size: 12px;
  background: var(--wb-bg);
  border-radius: var(--wb-radius-sm);
  padding: 10px 12px;
  margin-bottom: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wb-proj-git-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.wb-proj-git-remote {
  color: var(--wb-text-tertiary);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wb-proj-git-last {
  color: var(--wb-text-tertiary);
  margin-top: 6px;
  background: rgba(0, 0, 0, 0.03);
  padding: 4px 8px;
  border-radius: 4px;
  font-family: var(--wb-font-mono);
  font-size: 11px;
}

.wb-proj-path {
  font-size: 11px;
  color: var(--wb-text-tertiary);
  margin-bottom: 12px;
  font-family: var(--wb-font-mono);
}

.wb-proj-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: auto;
  padding-top: 12px;
}
</style>
