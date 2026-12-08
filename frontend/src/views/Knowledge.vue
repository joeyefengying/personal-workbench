<script setup>
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { getKnowledgeLedger } from '@/api'
import { copyToClipboard } from '@/utils/clipboard'

const loading = ref(false)
const data = ref(null)
const staleDays = ref(90)
const tab = ref('todo')

// 各表自己的搜索 / 筛选
const todoGroup = ref('接口·入参待确认')
const apiQ = ref('')
const apiSvc = ref('all')
const apiStatus = ref('all')
const knowQ = ref('')
const taskQ = ref('')

async function load(refresh = false) {
  loading.value = true
  try {
    data.value = await getKnowledgeLedger({ days: staleDays.value, refresh: refresh ? 1 : 0 })
    if (data.value?.error)
      message.error(`索引构建失败：${data.value.error}`)
  }
  catch (e) {
    message.error(`加载知识台账失败：${e?.message || e}`)
  }
  finally {
    loading.value = false
  }
}
onMounted(() => load())

const stats = computed(() => data.value?.stats || {})
const l1 = computed(() => data.value?.l1 || {})
const l2 = computed(() => data.value?.l2 || {})
const l3 = computed(() => data.value?.l3 || {})
const todo = computed(() => data.value?.todo || {})
const todoKeys = computed(() => Object.keys(todo.value))

const kpi = computed(() => {
  const s = stats.value
  return [
    { key: 'l1', label: 'L1 任务台账', value: s.l1?.tasks ?? 0, hint: `待办 ${s.l1?.todo_total ?? 0} 条` },
    { key: 'l2', label: 'L2 接口台账', value: s.l2?.total ?? 0, hint: `已验证 ${s.l2?.verified ?? 0} · 待确认 ${s.l2?.recorded ?? 0}` },
    { key: 'l3', label: 'L3 知识台账', value: `${s.l3?.skills_live ?? 0} 个 skill`, hint: `${s.l3?.references ?? 0} 篇 reference · ${s.l3?.scripts ?? 0} 个脚本` },
    { key: 'todo', label: '待复验 / 待补', value: s.todo_total ?? 0, hint: `超 ${staleDays.value} 天算该复验` },
  ]
})

// ── 待复验 ──
const todoRows = computed(() => todo.value[todoGroup.value] || [])
const todoColumns = computed(() => {
  if (todoGroup.value === '接口·已失效（别浪费时间）')
    return [
      { title: '接口路径', dataIndex: 'path', key: 'path', width: '30%' },
      { title: '含义', dataIndex: 'name', key: 'name', width: '18%' },
      { title: '为什么失效 / 别再试', dataIndex: 'pitfall', key: 'pitfall' },
    ]
  if (todoGroup.value === '接口·入参待确认')
    return [
      { title: '接口路径', dataIndex: 'path', key: 'path', width: '30%' },
      { title: '含义', dataIndex: 'name', key: 'name', width: '22%' },
      { title: '所属服务', dataIndex: 'service', key: 'service', width: '14%' },
      { title: '出处', dataIndex: 'src', key: 'src' },
    ]
  return [
    { title: '名称 / 路径', dataIndex: 'path', key: 'path', width: '40%' },
    { title: '说明', dataIndex: 'name', key: 'name', width: '24%' },
    { title: '分类 / 出处', dataIndex: 'src', key: 'src' },
  ]
})

// ── 接口台账 ──
const apiServices = computed(() => ['all', ...Object.keys(l2.value.services || {})])
const apiRows = computed(() => {
  const q = apiQ.value.trim().toLowerCase()
  return (l2.value.rows || []).filter((r) => {
    if (apiSvc.value !== 'all' && r.service !== apiSvc.value) return false
    if (apiStatus.value !== 'all' && r.status !== apiStatus.value) return false
    if (!q) return true
    return [r.path, r.name, r.params, r.pitfall, r.verified, r.used, r.src]
      .join(' ').toLowerCase().includes(q)
  })
})
const apiColumns = [
  { title: '状态', dataIndex: 'status', key: 'status', width: 74, fixed: 'left' },
  { title: '方法', dataIndex: 'method', key: 'method', width: 78 },
  { title: '接口路径', dataIndex: 'path', key: 'path', width: 260, ellipsis: true },
  { title: '含义', dataIndex: 'name', key: 'name', width: 200, ellipsis: true },
  { title: '入参', dataIndex: 'params', key: 'params', width: 280, ellipsis: true },
  { title: '坑 / 错误码', dataIndex: 'pitfall', key: 'pitfall', width: 300, ellipsis: true },
  { title: '实测', dataIndex: 'verified', key: 'verified', width: 220, ellipsis: true },
  { title: '复验', key: 'replay', width: 88 },
]
function statusColor(s) {
  return { 已验证: 'green', 已记录: 'gold', 已失效: 'red' }[s] || 'default'
}
async function copyReplay(r) {
  if (!r.replay || r.replay.startsWith('—') || r.replay.startsWith('【')) {
    message.warning('这一条没有可执行的复验命令')
    return
  }
  const ok = await copyToClipboard(r.replay)
  message[ok ? 'success' : 'warning'](ok ? '复验命令已复制到剪贴板' : '复制被浏览器拒绝，请手动选中')
}

// ── 知识台账 ──
const knowRows = computed(() => {
  const q = knowQ.value.trim().toLowerCase()
  const rows = l3.value.skills || []
  if (!q) return rows
  return rows.filter(r => [r.slug, r.category, r.summary, (r.triggers || []).join(' ')].join(' ').toLowerCase().includes(q))
})
const knowColumns = [
  { title: '分类', dataIndex: 'category', key: 'category', width: 170 },
  { title: 'Skill', dataIndex: 'name', key: 'name', width: 220, ellipsis: true },
  { title: '一句话', dataIndex: 'summary', key: 'summary', ellipsis: true },
  { title: 'reference', dataIndex: 'n_ref', key: 'n_ref', width: 96, align: 'right' },
  { title: '脚本', dataIndex: 'n_script', key: 'n_script', width: 74, align: 'right' },
  { title: '最后更新', dataIndex: 'last_touched', key: 'last_touched', width: 132 },
  { title: '距今', dataIndex: 'last_days_ago', key: 'last_days_ago', width: 82, align: 'right' },
]
function daysColor(d) {
  if (d == null) return 'default'
  if (d <= 7) return 'green'
  if (d <= 30) return 'blue'
  if (d <= staleDays.value) return 'gold'
  return 'red'
}

// ── 任务台账 ──
const taskRows = computed(() => {
  const q = taskQ.value.trim().toLowerCase()
  const rows = l1.value.tasks || []
  if (!q) return rows
  return rows.filter(r => [r.title, r.product, r.type, r.conclusion, r.scope].join(' ').toLowerCase().includes(q))
})
const taskColumns = [
  { title: '产品', dataIndex: 'product', key: 'product', width: 116 },
  { title: '任务', dataIndex: 'title', key: 'title', width: 300, ellipsis: true },
  { title: '类型', dataIndex: 'type', key: 'type', width: 96 },
  { title: '日期', dataIndex: 'date', key: 'date', width: 104 },
  { title: '状态', dataIndex: 'status', key: 'status', width: 88 },
  { title: '待办', dataIndex: 'todo_count', key: 'todo_count', width: 66, align: 'right' },
  { title: '结论', dataIndex: 'conclusion', key: 'conclusion', ellipsis: true },
]

const sources = computed(() => data.value?.sources || {})
</script>

<template>
  <div class="wb-know">
    <div class="wb-know-header">
      <div class="wb-know-header-left">
        <h2 class="wb-page-title">🧠 知识台账</h2>
        <a-tag color="blue">{{ stats.l1?.tasks ?? 0 }} 任务</a-tag>
        <a-tag color="geekblue">{{ stats.l2?.total ?? 0 }} 接口</a-tag>
        <a-tag color="purple">{{ stats.l3?.skills_live ?? 0 }} skill · {{ stats.l3?.references ?? 0 }} 篇</a-tag>
        <a-tag color="orange">待复验 {{ stats.todo_total ?? 0 }}</a-tag>
        <span class="wb-page-hint">收集了什么 · 新不新鲜 · 哪条该重跑</span>
      </div>
      <div class="wb-know-header-right">
        <a-select v-model:value="staleDays" size="small" style="width: 132px" @change="load(false)">
          <a-select-option :value="30">超 30 天该复验</a-select-option>
          <a-select-option :value="90">超 90 天该复验</a-select-option>
          <a-select-option :value="180">超 180 天该复验</a-select-option>
        </a-select>
        <a-button size="small" :loading="loading" @click="load(true)">
          重扫
        </a-button>
      </div>
    </div>

    <a-skeleton :loading="loading && !data" active>
      <!-- KPI -->
      <div class="wb-kpi-row">
        <div v-for="k in kpi" :key="k.key" class="wb-kpi">
          <div class="wb-kpi-label">{{ k.label }}</div>
          <div class="wb-kpi-value">{{ k.value }}</div>
          <div class="wb-kpi-hint">{{ k.hint }}</div>
        </div>
      </div>

      <a-tabs v-model:activeKey="tab" size="small">
        <!-- ① 待复验 -->
        <a-tab-pane key="todo" :tab="`⏳ 待复验 / 待补（${stats.todo_total ?? 0}）`">
          <div class="wb-know-toolbar">
            <a-radio-group v-model:value="todoGroup" size="small" button-style="solid">
              <a-radio-button v-for="k in todoKeys" :key="k" :value="k">
                {{ k.replace('（别浪费时间）', '') }} ({{ (todo[k] || []).length }})
              </a-radio-button>
            </a-radio-group>
          </div>
          <a-table
            :columns="todoColumns"
            :data-source="todoRows"
            :pagination="{ pageSize: 15, size: 'small', showSizeChanger: false }"
            size="small"
            :scroll="{ x: 1000 }"
            row-key="path"
          />
        </a-tab-pane>

        <!-- ② 接口台账 -->
        <a-tab-pane key="api" :tab="`🔌 接口台账（${stats.l2?.total ?? 0}）`">
          <div class="wb-know-toolbar">
            <a-input v-model:value="apiQ" placeholder="搜路径 / 含义 / 入参 / 坑…" allow-clear size="small" style="width: 300px" />
            <a-select v-model:value="apiSvc" size="small" style="width: 190px">
              <a-select-option v-for="s in apiServices" :key="s" :value="s">
                {{ s === 'all' ? '全部服务' : s }}
              </a-select-option>
            </a-select>
            <a-select v-model:value="apiStatus" size="small" style="width: 150px">
              <a-select-option value="all">全部状态</a-select-option>
              <a-select-option value="已验证">✅ 已验证</a-select-option>
              <a-select-option value="已记录">🟡 待确认</a-select-option>
              <a-select-option value="已失效">❌ 已失效</a-select-option>
            </a-select>
            <span class="wb-toolbar-count">命中 {{ apiRows.length }}</span>
            <span class="wb-page-hint">源 {{ l2.path || '—' }} · 更新 {{ l2.last_updated || '—' }}</span>
          </div>
          <a-table
            :columns="apiColumns"
            :data-source="apiRows"
            :pagination="{ pageSize: 20, size: 'small', showSizeChanger: false }"
            size="small"
            :scroll="{ x: 1600 }"
            row-key="path"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'status'">
                <a-tag :color="statusColor(record.status)">{{ record.status }}</a-tag>
              </template>
              <template v-else-if="column.key === 'replay'">
                <a-button size="small" type="link" @click="copyReplay(record)">复制</a-button>
              </template>
            </template>
          </a-table>
        </a-tab-pane>

        <!-- ③ 知识台账 -->
        <a-tab-pane key="know" :tab="`📚 知识台账（${stats.l3?.skills_live ?? 0}）`">
          <div class="wb-know-toolbar">
            <a-input v-model:value="knowQ" placeholder="搜 skill / 分类 / 用途…" allow-clear size="small" style="width: 300px" />
            <span class="wb-toolbar-count">命中 {{ knowRows.length }}</span>
            <span class="wb-page-hint">
              近 7 天动过 {{ stats.l3?.recent_7d ?? 0 }} 个 · 超 {{ staleDays }} 天没动 {{ stats.l3?.stale ?? 0 }} 个 · 扫 {{ sources.skills_root }}
            </span>
          </div>
          <a-table
            :columns="knowColumns"
            :data-source="knowRows"
            :pagination="{ pageSize: 20, size: 'small', showSizeChanger: false }"
            size="small"
            row-key="slug"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'last_days_ago'">
                <a-tag :color="daysColor(record.last_days_ago)">{{ record.last_days_ago }} 天</a-tag>
              </template>
            </template>
          </a-table>
        </a-tab-pane>

        <!-- ④ 任务台账 -->
        <a-tab-pane key="task" :tab="`📋 任务台账（${stats.l1?.tasks ?? 0}）`">
          <div class="wb-know-toolbar">
            <a-input v-model:value="taskQ" placeholder="搜任务 / 产品 / 结论…" allow-clear size="small" style="width: 300px" />
            <span class="wb-toolbar-count">命中 {{ taskRows.length }}</span>
            <span class="wb-page-hint">按状态：{{ JSON.stringify(stats.l1?.by_status || {}) }} · 源 {{ l1.path || '—' }}</span>
          </div>
          <a-table
            :columns="taskColumns"
            :data-source="taskRows"
            :pagination="{ pageSize: 20, size: 'small', showSizeChanger: false }"
            size="small"
            row-key="id"
          />
        </a-tab-pane>
      </a-tabs>

      <div class="wb-know-footer">
        <span>生成时间：{{ data?.generated_at || '—' }}</span>
        <span>·</span>
        <span>L1 {{ sources.l1_file || '—' }}</span>
        <span>·</span>
        <span>L2 {{ sources.l2_file || '—' }}</span>
        <span>·</span>
        <span>L3 {{ sources.skills_root || '—' }}（现场扫描，缓存 3 分钟）</span>
      </div>
    </a-skeleton>
  </div>
</template>

<style scoped>
.wb-know {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.wb-know-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.wb-know-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wb-know-header-right {
  display: flex;
  gap: 8px;
  align-items: center;
}
.wb-kpi-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin-bottom: 4px;
}
.wb-kpi {
  border: 1px solid var(--wb-border, #e5e7eb);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--wb-bg-elev, #fff);
}
.wb-kpi-label {
  font-size: 12px;
  color: #6b7280;
  margin-bottom: 4px;
}
.wb-kpi-value {
  font-size: 22px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: -0.02em;
}
.wb-kpi-hint {
  font-size: 11px;
  color: #9ca3af;
  margin-top: 4px;
}
.wb-know-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.wb-toolbar-count {
  font-size: 12px;
  color: #6b7280;
}
.wb-know-footer {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px dashed var(--wb-border, #e5e7eb);
  font-size: 11px;
  color: #9ca3af;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
</style>
