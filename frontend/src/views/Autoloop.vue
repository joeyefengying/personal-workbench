<script setup>
/**
 * 自动化中台 (agent-autoloop)
 *
 * 官方 SKILL.md 原话:「这里没有网页。用户想要一个页面看全局, 就替他写一个:
 * 读 GET /v1/state, 密钥是 config.json 的 owner」。这个页面就是这么来的 ——
 * owner 密钥留在后端 (backend/server.py 的 /api/autoloop/*), 页面只拿数据。
 * 字段口径和 `agent-autoloop status --json` 完全一致, 不另造一套。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { getAutoloopState, answerAutoloopCard, resolveAutoloopCard, controlAutoloopRule, runAutoloopDoctor } from '@/api'

const state = ref(null)
const loading = ref(false)
const error = ref('')
const busy = ref('')          // 正在提交的操作标记, 防重复点
const doctorModal = ref({ visible: false, loading: false, text: '', version: '' })
const resolveModal = ref({ visible: false, card: null, reason: '', submitting: false })
let timer = null

const CARD_STATE = { open: '等你决定', decided: '已回答', done: '已完成', closed: '已结案' }
const RUN_STATE = { queued: '排队中', claimed: '正在做', unknown: '跑丢了', done: '做完了', nothing: '没事可做', cancelled: '已停掉' }

async function load(silent = false) {
  if (!silent)
    loading.value = true
  try {
    const d = await getAutoloopState()
    if (!d.ok) {
      error.value = d.error || '读不到中台状态'
      state.value = null
    }
    else {
      error.value = ''
      state.value = d.state
    }
  }
  catch (e) {
    error.value = '读不到中台状态: ' + (e?.message || e)
  }
  finally {
    loading.value = false
  }
}

/** 秒级时间戳 → 本地 HH:MM:SS */
function clock(ts) {
  if (!ts)
    return '-'
  const d = new Date(typeof ts === 'number' ? ts : ts)
  if (Number.isNaN(d.getTime()))
    return '-'
  return d.toLocaleTimeString('zh-CN', { hour12: false })
}

/** 距今多久, 用于「已跑 N 分钟」 */
function since(ts) {
  if (!ts)
    return ''
  const ms = Date.now() - new Date(ts).getTime()
  if (Number.isNaN(ms) || ms < 0)
    return ''
  const min = Math.floor(ms / 60000)
  if (min < 1)
    return '刚开始'
  if (min < 60)
    return '已跑 %d 分钟'.replace('%d', min)
  const h = Math.floor(min / 60)
  return '已跑 %d 小时 %d 分'.replace('%d', h).replace('%d', min % 60)
}

const wanted = computed(() => (state.value?.cards || []))
const activeRuns = computed(() => (state.value?.runs || []).filter(r => r.state === 'queued' || r.state === 'claimed' || r.state === 'unknown'))
const doneRuns = computed(() => (state.value?.runs || []).filter(r => r.state !== 'queued' && r.state !== 'claimed' && r.state !== 'unknown'))
const lines = computed(() => (state.value?.lines || []))
const agents = computed(() => (state.value?.agents || []))
const channels = computed(() => (state.value?.channels || []))
const recentCards = computed(() => (state.value?.recentCards || []))
const today = computed(() => state.value?.spending?.today || {})
const week = computed(() => state.value?.spending?.week || {})
const attention = computed(() => state.value?.totals?.attention || 0)

function money(v) {
  if (v === null || v === undefined || v === '')
    return '-'
  return '$' + Number(v).toFixed(2)
}

function tokens(v) {
  const n = Number(v || 0)
  if (!n)
    return '0'
  return n >= 10000 ? (n / 10000).toFixed(1) + ' 万' : String(n)
}

async function answer(card, index) {
  busy.value = 'card' + card.id + '-' + index
  try {
    const d = await answerAutoloopCard(card.id, index)
    if (d.ok)
      message.success(d.msg || '已回答')
    else
      message.error(d.error || '回答失败')
    setTimeout(() => load(true), 600)
  }
  finally {
    busy.value = ''
  }
}

function openResolve(card) {
  resolveModal.value = { visible: true, card, reason: '', submitting: false }
}

async function submitResolve() {
  const m = resolveModal.value
  const reason = (m.reason || '').trim()
  if (!reason) {
    message.warning('写一句处理结果')
    return
  }
  m.submitting = true
  try {
    const d = await resolveAutoloopCard(m.card.id, reason)
    if (d.ok) {
      message.success(d.msg || '已结案')
      resolveModal.value = { visible: false, card: null, reason: '', submitting: false }
      setTimeout(() => load(true), 600)
    }
    else {
      message.error(d.error || '结案失败')
    }
  }
  finally {
    m.submitting = false
  }
}

async function ruleAction(rule, action) {
  const label = { pause: '暂停', resume: '恢复', run: '立刻派一轮' }[action] || action
  busy.value = 'rule' + rule.name + action
  try {
    const d = await controlAutoloopRule(rule.name, action)
    if (d.ok)
      message.success('「' + rule.name + '」' + (d.msg || label))
    else
      message.error(d.error || (label + '失败'))
    setTimeout(() => load(true), 600)
  }
  finally {
    busy.value = ''
  }
}

async function doctor() {
  doctorModal.value = { visible: true, loading: true, text: '', version: '' }
  try {
    const d = await runAutoloopDoctor()
    doctorModal.value = {
      visible: true,
      loading: false,
      text: d.ok ? (d.output || '') : (d.error || d.output || '体检失败'),
      version: d.version || '',
    }
  }
  catch (e) {
    doctorModal.value = { visible: true, loading: false, text: '体检失败: ' + (e?.message || e), version: '' }
  }
}

onMounted(() => {
  load()
  // 中台一直在动: 5 秒轮一遍, 页面看不见时不轮(省得白刷)
  timer = setInterval(() => {
    if (!document.hidden)
      load(true)
  }, 5000)
})
onBeforeUnmount(() => {
  if (timer)
    clearInterval(timer)
})
</script>

<template>
  <div class="autoloop-page">
    <div class="al-header">
      <h2 class="wb-page-title">🤖 自动化中台</h2>
      <a-tag v-if="state" class="al-tag">{{ state.timezone || 'Asia/Shanghai' }}</a-tag>
      <div class="al-header-spacer"></div>
      <a-button class="wb-btn" size="small" @click="load()">刷新</a-button>
      <a-button class="wb-btn" size="small" @click="doctor">体检</a-button>
    </div>
    <div class="wb-page-hint">
      让命令行 Agent 在后台自己接活 · 遇到拿不准的才发卡片找你拍板 · 这一页读的是中台
      <code class="wb-mono">/v1/state</code>, 与 <code class="wb-mono">agent-autoloop status</code> 同一份数据
    </div>

    <!-- 没装 / 读不到 -->
    <a-alert
      v-if="error"
      type="warning"
      show-icon
      class="al-alert"
      :message="error"
      description="中台是 launchd 服务, 用 agent-autoloop doctor 看看它是不是在跑。"
    />

    <!-- 顶部概览 -->
    <div v-if="state" class="al-stats">
      <div class="wb-stat-card">
        <div class="wb-stat-icon">✋</div>
        <div class="al-stat-body">
          <div class="wb-stat-value">{{ attention }}</div>
          <div class="wb-stat-label">等你决定</div>
          <div class="wb-stat-sub">不点它就一直等着</div>
        </div>
      </div>
      <div class="wb-stat-card">
        <div class="wb-stat-icon">🏃</div>
        <div class="al-stat-body">
          <div class="wb-stat-value">{{ state.totals.running }} / {{ state.totals.queued }}</div>
          <div class="wb-stat-label">在跑 / 排队</div>
          <div class="wb-stat-sub">今天做完 {{ state.totals.doneToday }}</div>
        </div>
      </div>
      <div class="wb-stat-card">
        <div class="wb-stat-icon">💸</div>
        <div class="al-stat-body">
          <div class="wb-stat-value">{{ money(today.cost) }}</div>
          <div class="wb-stat-label">今天用量（近 7 天 {{ money(week.cost) }}）</div>
          <div class="wb-stat-sub">{{ tokens(today.tokens) }} Token · {{ today.rounds || 0 }} 轮</div>
        </div>
      </div>
      <div class="wb-stat-card">
        <div class="wb-stat-icon">🔌</div>
        <div class="al-stat-body">
          <div class="wb-stat-value">{{ agents.filter(a => a.online).length }} / {{ channels.filter(c => c.online).length }}</div>
          <div class="wb-stat-label">Agent / 通道在线</div>
          <div class="wb-stat-sub">{{ agents.map(a => a.name).join('、') || '未配置' }}</div>
        </div>
      </div>
    </div>

    <!-- 等你决定 -->
    <section v-if="wanted.length" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">✋ 等你决定</span>
        <span class="wb-section-sub">这些卡片停在这儿不花 Token, 你点了它才接着干</span>
      </div>
      <div v-for="card in wanted" :key="card.id" class="al-card al-card-open">
        <div class="al-card-head">
          <span class="al-card-id">#{{ card.id }}</span>
          <span class="al-card-title">{{ card.title }}</span>
          <a-tag color="blue" class="al-tag">等你决定</a-tag>
        </div>
        <div v-if="card.text" class="al-card-text">{{ card.text }}</div>
        <div v-if="card.about" class="al-card-meta">关于：{{ card.about }}</div>
        <div class="al-options">
          <a-button
            v-for="(opt, i) in card.options"
            :key="i"
            class="al-option-btn"
            :type="i === card.recommend ? 'primary' : 'default'"
            :loading="busy === 'card' + card.id + '-' + i"
            @click="answer(card, i)"
          >
            {{ i + 1 }}. {{ opt }}<span v-if="i === card.recommend" class="al-recommend">推荐</span>
          </a-button>
        </div>
        <div class="al-card-foot">
          <a-button type="link" size="small" @click="openResolve(card)">不用决定，直接结案…</a-button>
        </div>
      </div>
    </section>

    <!-- 正在做 -->
    <section v-if="activeRuns.length" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">🏃 正在做</span>
        <span class="wb-section-sub">{{ activeRuns.length }} 轮</span>
      </div>
      <div class="wb-card-elevated al-table-wrap">
        <table class="al-table">
          <thead>
            <tr><th>轮次</th><th>规则</th><th>Agent</th><th>状态</th><th>起手</th><th>备注</th></tr>
          </thead>
          <tbody>
            <tr v-for="run in activeRuns" :key="run.id">
              <td class="wb-mono">#{{ run.id }}</td>
              <td>{{ run.rule }}</td>
              <td>{{ run.agent }}</td>
              <td>
                <span class="al-dot" :class="run.state === 'claimed' ? 'al-dot-run' : 'al-dot-queue'"></span>
                {{ RUN_STATE[run.state] || run.state }}
                <span v-if="run.attempts > 1" class="al-retry">第 {{ run.attempts }} 次</span>
              </td>
              <td class="wb-mono">{{ clock(run.claimedAt || run.createdAt) }}</td>
              <td>{{ since(run.claimedAt || run.createdAt) || run.error || '-' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 规则 -->
    <section v-if="lines.length" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">📋 规则</span>
        <span class="wb-section-sub">{{ lines.length }} 条 · 暂停与立刻派单在这里点</span>
      </div>
      <div v-for="rule in lines" :key="rule.name" class="al-rule" :class="{ 'al-rule-paused': rule.paused }">
        <div class="al-rule-main">
          <div class="al-rule-name">
            {{ rule.name }}
            <a-tag v-if="rule.paused" color="orange" class="al-tag">已暂停</a-tag>
          </div>
          <div class="al-rule-meta">
            <span class="al-rule-kv">给 <b>{{ rule.agent }}</b></span>
            <span v-if="rule.every" class="al-rule-kv">{{ rule.every }}<template v-if="rule.next"> · 下次 {{ clock(rule.next) }}</template></span>
            <span v-else class="al-rule-kv">事件：{{ rule.source }} / {{ (rule.types || []).join('、') }}</span>
            <span class="al-rule-kv">做完 {{ rule.totals?.doneToday || 0 }} / 共 {{ rule.totals?.done || 0 }}</span>
          </div>
          <div v-if="rule.paused?.reason" class="al-rule-reason">暂停原因：{{ rule.paused.reason }}</div>
        </div>
        <div class="al-rule-actions">
          <a-button size="small" class="wb-btn" :loading="busy === 'rule' + rule.name + 'run'" @click="ruleAction(rule, 'run')">立刻派一轮</a-button>
          <a-button
            v-if="!rule.paused"
            size="small"
            class="wb-btn"
            :loading="busy === 'rule' + rule.name + 'pause'"
            @click="ruleAction(rule, 'pause')"
          >暂停</a-button>
          <a-button
            v-else
            size="small"
            type="primary"
            :loading="busy === 'rule' + rule.name + 'resume'"
            @click="ruleAction(rule, 'resume')"
          >恢复</a-button>
        </div>
      </div>
    </section>

    <!-- 最近完成 -->
    <section v-if="doneRuns.length" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">✅ 最近完成</span>
        <span class="wb-section-sub">它干完后留下的那句话就是结论</span>
      </div>
      <div class="wb-card-elevated al-table-wrap">
        <table class="al-table">
          <thead>
            <tr><th>轮次</th><th>规则</th><th>状态</th><th>完成</th><th>结论</th></tr>
          </thead>
          <tbody>
            <tr v-for="run in doneRuns" :key="run.id">
              <td class="wb-mono">#{{ run.id }}</td>
              <td>{{ run.rule }}</td>
              <td>
                <a-tag :color="run.state === 'done' ? 'green' : 'default'" class="al-tag">{{ RUN_STATE[run.state] || run.state }}</a-tag>
              </td>
              <td class="wb-mono">{{ clock(run.finishedAt) }}</td>
              <td class="al-run-summary">
                <template v-if="run.error"><span class="al-err">{{ run.error }}</span></template>
                <template v-else>{{ run.summary || '（没留结论）' }}</template>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 最近卡片 -->
    <section v-if="recentCards.length" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">🗂️ 最近卡片</span>
        <span class="wb-section-sub">已处理的也留在这儿, 方便回看当时选了什么</span>
      </div>
      <div class="wb-card-elevated al-table-wrap">
        <table class="al-table">
          <thead>
            <tr><th>卡片</th><th>状态</th><th>标题</th><th>选择</th><th>结果</th></tr>
          </thead>
          <tbody>
            <tr v-for="card in recentCards" :key="card.id">
              <td class="wb-mono">#{{ card.id }}</td>
              <td><a-tag :color="card.state === 'open' ? 'blue' : card.state === 'done' ? 'green' : 'default'" class="al-tag">{{ CARD_STATE[card.state] || card.state }}</a-tag></td>
              <td>{{ card.title }}</td>
              <td>{{ card.choice !== null && card.options ? (card.options[card.choice] || card.answer) : (card.answer || '-') }}</td>
              <td class="al-run-summary">{{ card.result || '-' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Agent / 通道 -->
    <section v-if="state" class="al-section">
      <div class="al-section-head">
        <span class="wb-section-title">🔌 接进来的人和通道</span>
      </div>
      <div class="al-agents">
        <div v-for="a in agents" :key="a.id" class="al-agent" :class="{ 'al-agent-off': !a.online }">
          <span class="al-dot" :class="a.online ? 'al-dot-ok' : 'al-dot-off'"></span>
          <b>{{ a.name }}</b>
          <span class="al-agent-meta">{{ a.worker }} · {{ a.use }}</span>
          <span class="al-agent-meta">今天 {{ a.totals?.doneToday || 0 }} 轮</span>
        </div>
        <div v-for="c in channels" :key="c.id" class="al-agent" :class="{ 'al-agent-off': !c.online }">
          <span class="al-dot" :class="c.online ? 'al-dot-ok' : 'al-dot-off'"></span>
          <b>{{ c.name }}</b>
          <span class="al-agent-meta">通道</span>
        </div>
      </div>
    </section>

    <!-- 结案弹窗 -->
    <a-modal
      v-model:open="resolveModal.visible"
      :title="resolveModal.card ? '结案 #' + resolveModal.card.id + ' · ' + resolveModal.card.title : '结案'"
      :confirm-loading="resolveModal.submitting"
      ok-text="结案"
      cancel-text="取消"
      @ok="submitResolve"
    >
      <p class="al-modal-hint">写一句怎么处理的 —— 这句会进中台的记录, 以后 <code class="wb-mono">why</code> 能查到。</p>
      <a-textarea v-model:value="resolveModal.reason" :rows="3" placeholder="比如：已回复他视频下周发；或：群发广告，不用管" />
    </a-modal>

    <!-- 体检弹窗 -->
    <a-modal v-model:open="doctorModal.visible" title="中台体检" :footer="null" width="720">
      <div v-if="doctorModal.version" class="al-doctor-version">{{ doctorModal.version }}</div>
      <a-spin :spinning="doctorModal.loading">
        <pre class="al-doctor">{{ doctorModal.text || '跑着呢…' }}</pre>
      </a-spin>
    </a-modal>
  </div>
</template>

<style scoped>
.al-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}
.al-header-spacer { flex: 1; }
.al-tag { font-size: 11px; line-height: 18px; margin: 0; }
.al-alert { margin: 12px 0 4px; }

.al-stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(236px, 1fr));
  gap: 14px;
  margin: 18px 0 26px;
}
.al-stat-body { min-width: 0; }
/* 数字和说明都别折行 —— 折了「0 / 0」会看成两个数, 说明会挤成一列竖排字 */
.al-stats .wb-stat-value { white-space: nowrap; }
.al-stats .wb-stat-sub {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.al-section { margin-bottom: 26px; }
.al-section-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}
.wb-section-sub { font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); }

/* ── 等你决定的卡片 ── */
.al-card {
  background: var(--wb-bg-elevated);
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-lg);
  padding: 14px 16px;
  margin-bottom: 10px;
}
.al-card-open { border-left: 3px solid var(--wb-accent); }
.al-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.al-card-id { font-family: var(--wb-font-mono); font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); }
.al-card-title { font-weight: var(--wb-font-semibold); font-size: var(--wb-font-size-md); }
.al-card-text { font-size: var(--wb-font-size-base); color: var(--wb-text-secondary); margin-bottom: 6px; white-space: pre-wrap; }
.al-card-meta { font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); margin-bottom: 8px; }
.al-options { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.al-option-btn { height: auto !important; padding: 6px 14px !important; white-space: normal; text-align: left; }
.al-recommend { font-size: 10px; opacity: 0.75; margin-left: 6px; }
.al-card-foot { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--wb-border); }
.al-card-foot :deep(.ant-btn-link) { padding-left: 0; font-size: var(--wb-font-size-sm); }

/* ── 表格 ── */
.al-table-wrap { padding: 4px 0; overflow-x: auto; }
.al-table { width: 100%; border-collapse: collapse; font-size: var(--wb-font-size-base); }
.al-table th {
  text-align: left;
  font-weight: var(--wb-font-medium);
  font-size: var(--wb-font-size-sm);
  color: var(--wb-text-tertiary);
  padding: 8px 14px;
  border-bottom: 1px solid var(--wb-border);
  white-space: nowrap;
}
.al-table td {
  padding: 9px 14px;
  border-bottom: 1px solid var(--wb-border-light, var(--wb-border));
  vertical-align: top;
  color: var(--wb-text-secondary);
}
.al-table tr:last-child td { border-bottom: none; }
.al-table td:first-child, .al-table td:nth-child(2) { color: var(--wb-text-primary); }
.al-run-summary { max-width: 520px; }
.al-err { color: var(--wb-danger); }
.al-retry { font-size: 11px; color: var(--wb-warning, #f59e0b); margin-left: 6px; }

/* ── 规则 ── */
.al-rule {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-lg);
  background: var(--wb-bg-elevated);
  margin-bottom: 8px;
}
.al-rule-paused { background: var(--wb-bg-secondary); opacity: 0.85; }
.al-rule-main { flex: 1; min-width: 0; }
.al-rule-name { font-weight: var(--wb-font-semibold); display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.al-rule-meta { display: flex; flex-wrap: wrap; gap: 14px; font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); }
.al-rule-reason { font-size: var(--wb-font-size-sm); color: var(--wb-warning, #f59e0b); margin-top: 4px; }
.al-rule-actions { display: flex; gap: 8px; flex-shrink: 0; }

/* ── Agent ── */
.al-agents { display: flex; flex-wrap: wrap; gap: 10px; }
.al-agent {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border: 1px solid var(--wb-border);
  border-radius: var(--wb-radius-lg);
  background: var(--wb-bg-elevated);
  font-size: var(--wb-font-size-base);
}
.al-agent-off { opacity: 0.6; }
.al-agent-meta { font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); }

.al-dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
.al-dot-ok { background: var(--wb-success, #22c55e); }
.al-dot-off { background: var(--wb-text-tertiary); }
.al-dot-run { background: var(--wb-accent); box-shadow: 0 0 0 3px var(--wb-accent-bg, rgba(94, 99, 213, 0.15)); }
.al-dot-queue { background: var(--wb-warning, #f59e0b); }

.al-modal-hint { font-size: var(--wb-font-size-base); color: var(--wb-text-secondary); }
.al-doctor-version { font-family: var(--wb-font-mono); font-size: var(--wb-font-size-sm); color: var(--wb-text-tertiary); margin-bottom: 8px; }
.al-doctor {
  font-family: var(--wb-font-mono);
  font-size: var(--wb-font-size-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-all;
  background: var(--wb-bg-secondary);
  padding: 12px;
  border-radius: var(--wb-radius-md);
  margin: 0;
  max-height: 60vh;
  overflow: auto;
}
</style>
