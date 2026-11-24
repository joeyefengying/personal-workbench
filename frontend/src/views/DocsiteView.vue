<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { message } from 'ant-design-vue'
import { getDocsiteInfo, getDocsiteDiagrams, buildDocsite } from '@/api'

/**
 * 统建架构文档站（VitePress 515 页）
 *
 * 站点由工作台后端直接 StaticFiles 挂载在 /docsite，零额外进程。
 * 沉淀链路：整体架构/data/*.json → content/*.md → gen_docs.py → docs/ → 本页 iframe
 *
 * 三个入口：
 *   ① 内嵌浏览    —— 整站铺满内容区
 *   ② 核心架构图  —— 3 张 archify 图直接预览（不用去站点里翻）
 *   ③ 站点内查看  —— 跳到引用该图的那一页
 */
const info = ref<any>({})
const diagrams = ref<any[]>([])
const loading = ref(false)
const loadingFigs = ref(false)
const building = ref(false)

/** 浮层：内嵌浏览整站 */
const embedded = ref(false)
/** 浮层：预览单张图 */
const fig = ref<any>(null)
/** 图是否用 embed 模式（只留图面，隐藏 archify 工具栏） */
const figEmbed = ref(true)
/** 站点浮层里要打开的页面（空 = 站点首页） */
const sitePath = ref('')
const reloadKey = ref(0)

const overlayOn = computed(() => embedded.value || !!fig.value)
const siteUrl = computed(() => info.value.url || '/docsite/')

const frameSrc = computed(() => {
  if (fig.value)
    return figEmbed.value ? fig.value.embed_url : fig.value.site_url
  return sitePath.value || `${siteUrl.value}?v=${reloadKey.value}`
})

const frameKey = computed(() =>
  fig.value ? `${fig.value.name}-${figEmbed.value ? 'e' : 'f'}` : `site-${reloadKey.value}-${sitePath.value}`,
)

const barTitle = computed(() =>
  fig.value ? `🏗️ ${fig.value.title}` : '🏛️ 统建架构文档站',
)

function fmtSize(b: number) {
  if (!b) return '—'
  return b > 1024 * 1024 * 1024
    ? `${(b / 1024 / 1024 / 1024).toFixed(2)} GB`
    : `${(b / 1024 / 1024).toFixed(1)} MB`
}

async function load() {
  loading.value = true
  try {
    const d = await getDocsiteInfo()
    if (d.ok) info.value = d
    else message.error(d.error || '读取文档站状态失败')
  } catch (e) {
    message.error('读取文档站状态失败')
  } finally {
    loading.value = false
  }
}

async function loadFigures() {
  loadingFigs.value = true
  try {
    const d = await getDocsiteDiagrams()
    if (d.ok) diagrams.value = d.diagrams || []
  } catch (e) {
    // 图列表失败不阻塞主流程
    console.warn('[docsite diagrams]', e)
  } finally {
    loadingFigs.value = false
  }
}

function refreshAll() {
  load()
  loadFigures()
}

async function rebuild() {
  building.value = true
  try {
    const d = await buildDocsite()
    if (d.ok) {
      message.success(`重建完成 · ${d.pages} 页 · ${fmtSize(d.size)}`)
      info.value = { ...info.value, ...d }
      reloadKey.value++
      await loadFigures()
    } else {
      const tail = d.logs?.[d.logs.length - 1]?.tail || d.error || ''
      message.error('重建失败')
      // 打印到控制台便于排查，避免长文本塞爆 toast
      console.error('[docsite build]', d.logs || d.error)
      if (tail) message.warning((tail as string).slice(-200))
    }
  } catch (e) {
    message.error('重建失败')
  } finally {
    building.value = false
  }
}

/** ② 直接预览这张图 */
function openFig(d: any) {
  embedded.value = false
  figEmbed.value = true
  fig.value = d
}

/** ③ 跳到站点里引用该图的那一页 */
function openFigPage(d: any) {
  const p = d.pages?.[0]
  if (!p) {
    openFig(d)
    return
  }
  fig.value = null
  sitePath.value = p
  embedded.value = true
}

function openSite() {
  sitePath.value = ''
  fig.value = null
  embedded.value = true
}

function closeOverlay() {
  embedded.value = false
  fig.value = null
  sitePath.value = ''
}

function openNewTab() {
  window.open(fig.value ? fig.value.site_url : siteUrl.value, '_blank')
}

/** 独立打开单张图（archify 完整交互页） */
function openRaw(d: any) {
  window.open(d.site_url, '_blank')
}

function refreshFrame() {
  reloadKey.value++
}

function pageLabel(url: string) {
  return decodeURIComponent(url.replace('/docsite/', '').replace(/\/$/, '')) || '首页'
}

onMounted(refreshAll)
</script>

<template>
  <!-- 浮层：整块覆盖内容区，留最大阅读空间 -->
  <div v-if="overlayOn" class="ds-root ds-root--full">
    <div class="ds-bar">
      <a-button size="small" @click="closeOverlay">← 返回概览</a-button>
      <span class="ds-bar-title">{{ barTitle }}</span>
      <a-tag v-if="fig" color="geekblue">{{ fig.size_kb }} KB</a-tag>
      <a-tag v-else-if="info.pages" color="purple">{{ info.pages }} 页</a-tag>
      <a-button v-if="fig" size="small" @click="figEmbed = !figEmbed">
        {{ figEmbed ? '完整模式' : '内嵌模式' }}
      </a-button>
      <div class="ds-bar-spacer" />
      <a-button v-if="!fig" size="small" @click="sitePath = ''">站点首页</a-button>
      <a-button size="small" @click="refreshFrame">刷新</a-button>
      <a-button size="small" :loading="building" @click="rebuild">重建站点</a-button>
      <a-button size="small" type="primary" @click="openNewTab">新窗口打开 ↗</a-button>
    </div>
    <iframe
      :key="frameKey"
      :src="frameSrc"
      class="ds-frame"
      :title="barTitle"
    />
  </div>

  <!-- 概览模式 -->
  <div v-else class="ds-root">
    <div class="ds-header">
      <h2 class="wb-page-title">🏛️ 统建架构文档站</h2>
      <div class="ds-header-spacer" />
      <a-button class="wb-btn" size="small" :loading="loading || loadingFigs" @click="refreshAll">刷新</a-button>
      <a-button class="wb-btn" size="small" :loading="building" @click="rebuild">重建站点</a-button>
    </div>

    <a-spin :spinning="loading">
      <a-card size="small" class="ds-card">
        <div class="ds-stats">
          <div class="ds-stat">
            <div class="ds-stat-num">{{ info.pages ?? '—' }}</div>
            <div class="ds-stat-label">页面</div>
          </div>
          <div class="ds-stat">
            <div class="ds-stat-num">{{ info.files ?? '—' }}</div>
            <div class="ds-stat-label">产物文件</div>
          </div>
          <div class="ds-stat">
            <div class="ds-stat-num">{{ fmtSize(info.size) }}</div>
            <div class="ds-stat-label">体积</div>
          </div>
          <div class="ds-stat">
            <div class="ds-stat-num">{{ diagrams.length || '—' }}</div>
            <div class="ds-stat-label">架构图</div>
          </div>
          <div class="ds-stat ds-stat--wide">
            <div class="ds-stat-num ds-stat-num--sm">{{ info.built_at || '未构建' }}</div>
            <div class="ds-stat-label">最近构建</div>
          </div>
        </div>

        <a-alert
          v-if="info.ok && info.built === false"
          type="warning" show-icon class="ds-alert"
          message="尚未构建"
          description="dist 不存在。点「重建站点」跑 gen_docs.py + vitepress build 即可。"
        />

        <div class="ds-actions">
          <a-button type="primary" :disabled="info.built === false" @click="openSite">
            📖 内嵌浏览整站
          </a-button>
          <a-button :disabled="info.built === false" @click="openNewTab">
            ↗ 新窗口打开
          </a-button>
        </div>
      </a-card>

      <a-card size="small" class="ds-card">
        <template #title>
          <span>🏗️ 核心架构图（archify 生成 · 四道闸门全过）</span>
        </template>
        <a-spin :spinning="loadingFigs">
          <div v-if="!diagrams.length" class="ds-empty">
            没读到图。dist/diagrams 为空时先点「重建站点」。
          </div>
          <div v-else class="ds-figs">
            <div v-for="d in diagrams" :key="d.name" class="ds-fig">
              <div class="ds-fig-head">
                <span class="ds-fig-title">{{ d.title }}</span>
                <span class="ds-fig-size">{{ d.size_kb }} KB</span>
              </div>
              <div class="ds-fig-actions">
                <a-button size="small" type="primary" ghost @click="openFig(d)">预览</a-button>
                <a-button v-if="d.pages?.length" size="small" @click="openFigPage(d)">
                  站点内看
                </a-button>
                <a-button size="small" type="link" @click="openRaw(d)">
                  独立打开 ↗
                </a-button>
              </div>
              <div v-if="d.pages?.length" class="ds-fig-pages">
                出现在：{{ d.pages.map(pageLabel).join(' · ') }}
              </div>
            </div>
          </div>
        </a-spin>
      </a-card>

      <a-card size="small" title="站点结构" class="ds-card">
        <div class="ds-secs">
          <div v-for="s in [
            { icon: '🧭', name: '01 概览', desc: '项目全景 · 资料盘点 · 架构总览' },
            { icon: '🏢', name: '02 业务域', desc: '20 个业务域逐一拆解（L3 业务流 / L5 活动）' },
            { icon: '🧱', name: '03 应用', desc: '18 应用组 / 87 应用（L4 服务 / L5 功能）' },
            { icon: '📄', name: '04 单据链路', desc: '457 张单据的产生与消费' },
            { icon: '🔗', name: '05 集成', desc: '内循环 2254 + 外循环 116 + 场景 1460' },
            { icon: '🗄️', name: '06 数据架构', desc: '数据标准 / 逻辑模型 / 物理模型' },
            { icon: '⚠️', name: '07 缺口与风险', desc: '没对接的 24 条与 UAT 断点' },
            { icon: '🎯', name: '08 总结', desc: '能串什么、还缺什么' },
          ]" :key="s.name" class="ds-sec">
            <span class="ds-sec-icon">{{ s.icon }}</span>
            <span class="ds-sec-name">{{ s.name }}</span>
            <span class="ds-sec-desc">{{ s.desc }}</span>
          </div>
        </div>
      </a-card>

      <a-card size="small" title="沉淀机制（数据更新后重建即可）" class="ds-card">
        <div class="ds-flow">
          <div class="ds-flow-step">
            <div class="ds-flow-t">① 数据层</div>
            <code>整体架构/data/*.json</code>
            <div class="ds-flow-d">extract_arch.py + analyze_arch.py 产出</div>
          </div>
          <span class="ds-flow-arrow">→</span>
          <div class="ds-flow-step">
            <div class="ds-flow-t">② 编排层</div>
            <code>content/*.md</code>
            <div class="ds-flow-d">手写稿件，重跑不丢</div>
          </div>
          <span class="ds-flow-arrow">→</span>
          <div class="ds-flow-step">
            <div class="ds-flow-t">③ 生成层</div>
            <code>gen_docs.py</code>
            <div class="ds-flow-d">数据 + 稿件 → Markdown</div>
          </div>
          <span class="ds-flow-arrow">→</span>
          <div class="ds-flow-step">
            <div class="ds-flow-t">④ 展示层</div>
            <code>docs/</code>
            <div class="ds-flow-d">VitePress（图用 iframe 嵌入）</div>
          </div>
        </div>
        <div class="ds-path">
          站点目录：<code>{{ info.root || '—' }}</code>
        </div>
      </a-card>
    </a-spin>
  </div>
</template>

<style scoped>
.ds-root { padding: 0; }

/* ── 浮层：固定覆盖，绕开 .wb-content 的 padding / max-width ── */
.ds-root--full {
  position: fixed;
  left: var(--wb-sidebar-width, 232px);
  top: 56px;
  right: 0;
  bottom: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
  z-index: 15;
}
.ds-bar {
  display: flex; align-items: center; gap: 8px;
  height: 44px; flex-shrink: 0;
  padding: 0 14px;
  border-bottom: 1px solid var(--wb-border);
  background: var(--wb-slate-1);
}
.ds-bar-title { font-size: 13px; font-weight: 600; color: var(--wb-text-primary); }
.ds-bar-spacer { flex: 1; }
.ds-frame { flex: 1; width: 100%; border: 0; }
@media (max-width: 992px) {
  .ds-root--full { left: 0; }
}

/* ── 概览模式 ── */
.ds-header { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.ds-header-spacer { flex: 1; }
.ds-card { margin-bottom: 16px; }
.ds-alert { margin-bottom: 16px; }

.ds-stats {
  display: flex; gap: 28px; align-items: flex-end;
  padding: 4px 0 18px; flex-wrap: wrap;
}
.ds-stat { min-width: 84px; }
.ds-stat--wide { min-width: 180px; }
.ds-stat-num {
  font-size: 26px; font-weight: 700; line-height: 1.1;
  color: var(--wb-indigo-7);
  font-family: var(--wb-font-mono, monospace);
}
.ds-stat-num--sm { font-size: 14px; font-weight: 600; color: var(--wb-slate-9); }
.ds-stat-label {
  font-size: 11px; color: var(--wb-slate-7); margin-top: 3px;
  letter-spacing: 0.02em;
}

.ds-actions { display: flex; gap: 10px; }

/* ── 核心架构图 ── */
.ds-figs { display: flex; flex-direction: column; gap: 8px; }
.ds-fig {
  padding: 10px 12px; border-radius: 6px;
  background: var(--wb-slate-1);
  border: 1px solid var(--wb-slate-3);
}
.ds-fig:hover { border-color: var(--wb-indigo-4); }
.ds-fig-head { display: flex; align-items: baseline; gap: 10px; }
.ds-fig-title { font-size: 13px; font-weight: 600; color: var(--wb-slate-10); }
.ds-fig-size {
  font-size: 11px; color: var(--wb-slate-7);
  font-family: var(--wb-font-mono, monospace);
}
.ds-fig-actions { display: flex; align-items: center; gap: 6px; margin-top: 8px; }
.ds-fig-pages { font-size: 11px; color: var(--wb-slate-8); margin-top: 6px; }
.ds-empty { font-size: 12px; color: var(--wb-slate-8); padding: 6px 0; }

.ds-secs { display: flex; flex-direction: column; gap: 2px; }
.ds-sec {
  display: flex; align-items: baseline; gap: 10px;
  padding: 6px 8px; border-radius: 5px;
}
.ds-sec:hover { background: var(--wb-slate-2); }
.ds-sec-icon { font-size: 13px; }
.ds-sec-name { font-size: 13px; font-weight: 600; color: var(--wb-slate-10); min-width: 108px; }
.ds-sec-desc { font-size: 12px; color: var(--wb-slate-8); }

.ds-flow {
  display: flex; align-items: center; gap: 10px;
  flex-wrap: wrap; padding: 4px 0 12px;
}
.ds-flow-step {
  flex: 1; min-width: 168px;
  padding: 10px 12px; border-radius: 6px;
  background: var(--wb-indigo-1);
  border: 1px solid var(--wb-indigo-2);
}
.ds-flow-t { font-size: 11px; font-weight: 600; color: var(--wb-indigo-9); margin-bottom: 5px; }
.ds-flow-step code {
  font-size: 11px; color: var(--wb-slate-10);
  background: rgba(255, 255, 255, 0.7);
  padding: 1px 5px; border-radius: 3px;
  font-family: var(--wb-font-mono, monospace);
}
.ds-flow-d { font-size: 11px; color: var(--wb-slate-8); margin-top: 5px; }
.ds-flow-arrow { color: var(--wb-indigo-4); font-size: 15px; }

.ds-path {
  font-size: 11px; color: var(--wb-slate-8);
  padding-top: 10px; border-top: 1px solid var(--wb-slate-3);
}
.ds-path code {
  font-family: var(--wb-font-mono, monospace);
  color: var(--wb-slate-10);
}
</style>
