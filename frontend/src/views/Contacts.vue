<script setup>
/**
 * 找人通讯录
 *
 * 痛点：以前定位一个问题要挨个群里问「这事找谁」，很费时间。
 * 这一页把轻推本地库（只读）里 8 万多条群消息翻了一遍，按问题分类算出
 * 「这类问题上你实际找过谁、谁真的回你、别人也认为谁管这块」，
 * 最匹配的排最前面，并把证据摊开给你看 —— 不信可以自己核对。
 *
 * 数据由 backend/contacts_build.py 生成，人工校准（置顶/隐藏/备注）存在
 * backend/contacts/contacts_overrides.json，重算不会丢。
 */
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { getContacts, searchContacts, overrideContact, rebuildContacts } from '@/api'

const doc = ref(null)
const loading = ref(false)
const error = ref('')
const activeId = ref('')
const sortMode = ref('score')        // score | direct | active
const tab = ref('byTopic')           // byTopic | byPerson | byQuery
const busy = ref('')

const q = ref('')
const searching = ref(false)
const result = ref(null)             // 搜索结果

const personQ = ref('')

// 备注弹窗（用 Ant Design Vue 的 a-modal，不用浏览器默认 prompt）
const noteModal = ref({ open: false, person: null, text: '', submitting: false })

async function load() {
  loading.value = true
  error.value = ''
  try {
    const d = await getContacts()
    if (d.ok) {
      doc.value = d
      if (!activeId.value && d.categories?.length)
        activeId.value = d.categories[0].id
    }
    else {
      error.value = d.error || '读不到通讯录'
    }
  }
  catch (e) {
    error.value = '加载失败: ' + (e?.message || e)
  }
  finally {
    loading.value = false
  }
}

onMounted(load)

const categories = computed(() => doc.value?.categories || [])
const stats = computed(() => doc.value?.stats || {})
const activeCat = computed(() => categories.value.find(c => c.id === activeId.value) || null)

const SORTERS = {
  // 综合分（默认，就是生成时排好的）
  score: p => p.score,
  // 我和他直接打过多少交道
  direct: p => (p.ask_at + p.he_replied * 2 + p.asked_me + p.answered) * 100 + p.score / 100,
  // 他在这个话题里有多活跃 / 被多少人 @
  active: p => (p.topic_msgs + p.at_by_others * 8) * 100 + p.score / 100,
}

const people = computed(() => {
  const list = [...(activeCat.value?.people || [])]
  const key = SORTERS[sortMode.value] || SORTERS.score
  list.sort((a, b) => {
    // 手动置顶的永远在最前
    if (!!a.pinned !== !!b.pinned)
      return a.pinned ? -1 : 1
    return key(b) - key(a)
  })
  return list
})

const personList = computed(() => {
  const all = doc.value?.people_index || []
  const k = personQ.value.trim()
  if (!k)
    return all.slice(0, 40)
  return all.filter(p => (p.name || '').includes(k)
    || (p.dept || '').includes(k)
    || (p.cats || []).some(c => c.name.includes(k)))
})

async function doSearch() {
  const text = q.value.trim()
  if (!text) {
    result.value = null
    tab.value = 'byTopic'
    return
  }
  searching.value = true
  try {
    const d = await searchContacts(text)
    if (d.ok) {
      result.value = d
      if (d.hits?.length) {
        activeId.value = d.hits[0].id
        tab.value = 'byTopic'
      }
    }
    else {
      message.error(d.error || '搜索失败')
    }
  }
  catch (e) {
    message.error('搜索失败: ' + (e?.message || e))
  }
  finally {
    searching.value = false
  }
}

function clearSearch() {
  q.value = ''
  result.value = null
}

async function override(person, action, note = '', okMsg = '') {
  if (!activeCat.value)
    return false
  busy.value = person.name + action
  try {
    const d = await overrideContact(activeCat.value.id, person.name, action, note)
    if (d.ok) {
      message.success(okMsg || d.msg || '已记录')
      await load()
      return true
    }
    message.error(d.error || '没记上')
    return false
  }
  finally {
    busy.value = ''
  }
}

function openNote(person) {
  noteModal.value = { open: true, person, text: person.note || '', submitting: false }
}

function closeNote() {
  noteModal.value = { open: false, person: null, text: '', submitting: false }
}

async function submitNote() {
  const m = noteModal.value
  if (!m.person)
    return
  const text = (m.text || '').trim()
  if (text.length > 120) {
    message.warning('备注最多 120 字，短一点更好认')
    return
  }
  m.submitting = true
  try {
    const ok = await override(m.person, 'note', text,
      text ? '备注记上了，重算不会丢' : '备注删掉了')
    if (ok)
      closeNote()
  }
  catch (e) {
    message.error('没记上: ' + (e?.message || e))
  }
  finally {
    m.submitting = false
  }
}

async function rebuild() {
  busy.value = 'rebuild'
  message.loading({ content: '正在重算（翻 8 万多条消息，10-20 秒）…', key: 'rb', duration: 0 })
  try {
    const d = await rebuildContacts()
    if (d.ok) {
      message.success({ content: '重算完了', key: 'rb' })
      await load()
    }
    else {
      message.error({ content: d.error || '重算失败', key: 'rb' })
    }
  }
  catch (e) {
    message.error({ content: '重算失败: ' + (e?.message || e), key: 'rb' })
  }
  finally {
    busy.value = ''
  }
}

async function copyName(name) {
  const text = '@' + name
  try {
    await navigator.clipboard.writeText(text)
    message.success('已复制 ' + text)
  }
  catch {
    const ta = document.createElement('textarea')
    ta.value = text
    document.body.appendChild(ta)
    ta.select()
    try {
      document.execCommand('copy')
      message.success('已复制 ' + text)
    }
    catch {
      message.warning('复制不了，手动记一下：' + text)
    }
    document.body.removeChild(ta)
  }
}

function goCat(id) {
  activeId.value = id
  tab.value = 'byTopic'
}

function levelText(lv) {
  return lv === 'strong' ? '证据足' : '参考'
}
</script>

<template>
  <div class="contacts-page">
    <div class="ct-header">
      <h2 class="wb-page-title">📇 找人通讯录</h2>
      <a-tag v-if="doc" class="ct-tag">{{ stats.categories }} 类 · {{ stats.people_indexed }} 人</a-tag>
      <div class="ct-header-spacer"></div>
      <a-button class="wb-btn" size="small" :loading="loading" @click="load">刷新</a-button>
      <a-button class="wb-btn" size="small" :loading="busy === 'rebuild'" @click="rebuild">重算</a-button>
    </div>
    <div class="wb-page-hint">
      数据是从轻推本地库（<span class="wb-mono">只读</span>）翻
      <b>{{ stats.groups_joined || 135 }}</b> 个群的消息算出来的，不是拍脑袋。
      每个分类下面都摊开了证据 —— <b>我@他</b>、<b>他当场回我</b>、<b>他@我</b>、<b>我提问后他接话</b>、
      <b>别人@他</b>、<b>话题发言量</b>，排在前面的人就是这几项加起来最像「对口的人」。
    </div>

    <a-alert v-if="error" type="warning" show-icon class="ct-alert" :message="error"
      description="先跑一次 backend/contacts_build.py 生成数据，或者点右上角「重算」。" />

    <!-- 一句话定位 -->
    <div class="ct-search">
      <a-input-search
        v-model:value="q"
        placeholder="描述一下你遇到的问题，比如「付款单审批流卡住了」「主数据期初回源不对」…"
        enter-button="找人"
        size="large"
        allow-clear
        :loading="searching"
        @search="doSearch"
        @change="!q && clearSearch()"
      />
      <div class="ct-quick">
        <span class="ct-quick-label">试试：</span>
        <a-tag v-for="s in ['付款单审批流卡住', '主数据期初回源', '会计引擎凭证不对', '低开页面权限', '性能卡顿', '发版热修']"
          :key="s" class="ct-quick-tag" @click="q = s; doSearch()">{{ s }}</a-tag>
      </div>
    </div>

    <!-- 搜索结果 -->
    <div v-if="result" class="ct-result">
      <div class="ct-result-head">
        <span>「{{ result.query }}」的判定</span>
        <a class="ct-link" @click="clearSearch">收起</a>
      </div>
      <template v-if="result.hits && result.hits.length">
        <div class="ct-hit" v-for="h in result.hits" :key="h.id">
          <div class="ct-hit-title">
            <span class="ct-hit-name" @click="goCat(h.id)">{{ h.emoji }} {{ h.name }}</span>
            <a-tag :color="h.level === 'strong' ? 'green' : 'orange'" class="ct-mini">{{ levelText(h.level) }}</a-tag>
            <span class="ct-dim">匹配度 {{ h.score }}</span>
          </div>
          <div class="ct-hit-people">
            <span v-for="(p, i) in h.people" :key="p.account_id" class="ct-chip"
              :class="{ 'ct-chip-first': i === 0 }" @click="goCat(h.id)">
              {{ p.name }}<em v-if="p.dept"> · {{ p.dept }}</em>
            </span>
          </div>
          <div class="ct-dim ct-hit-note">{{ h.note }}</div>
        </div>
      </template>
      <template v-else>
        <div class="ct-dim">{{ result.hint }}</div>
        <div class="ct-hit-people">
          <span v-for="p in result.fallback" :key="p.account_id" class="ct-chip">{{ p.name }}</span>
        </div>
      </template>
    </div>

    <a-tabs v-model:activeKey="tab" class="ct-tabs">
      <!-- 按问题找 -->
      <a-tab-pane key="byTopic" tab="按问题找">
        <div class="ct-cats">
          <span v-for="c in categories" :key="c.id" class="ct-cat"
            :class="{ active: c.id === activeId, weak: c.level !== 'strong' }" @click="activeId = c.id">
            {{ c.emoji }} {{ c.name }}
            <em>{{ c.people_total }}</em>
          </span>
        </div>

        <div v-if="activeCat" class="ct-detail">
          <div class="ct-detail-head">
            <div>
              <span class="ct-detail-title">{{ activeCat.emoji }} {{ activeCat.name }}</span>
              <a-tag :color="activeCat.level === 'strong' ? 'green' : 'orange'" class="ct-mini">
                {{ levelText(activeCat.level) }}
              </a-tag>
              <span class="ct-dim ct-ml">{{ activeCat.note }}</span>
            </div>
            <a-radio-group v-model:value="sortMode" size="small" button-style="solid">
              <a-radio-button value="score">综合</a-radio-button>
              <a-radio-button value="direct">联系多</a-radio-button>
              <a-radio-button value="active">群里活跃</a-radio-button>
            </a-radio-group>
          </div>

          <table class="ct-table">
            <thead>
              <tr>
                <th style="width: 150px">人</th>
                <th style="width: 60px">分数</th>
                <th style="width: 150px">为什么是他</th>
                <th style="width: 230px">证据</th>
                <th>一起在的群</th>
                <th style="width: 108px">最近</th>
                <th style="width: 124px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="p in people" :key="p.account_id" :class="{ 'ct-pinned': p.pinned }">
                <td>
                  <span class="ct-name" @click="copyName(p.name)">{{ p.name }}</span>
                  <a-tag v-if="p.pinned" color="blue" class="ct-mini">置顶</a-tag>
                  <div v-if="p.dept" class="ct-dim ct-small">{{ p.dept }}</div>
                  <div v-if="p.note" class="ct-note">{{ p.note }}</div>
                </td>
                <td class="wb-mono ct-score">{{ p.score }}</td>
                <td>
                  <a-tag v-for="b in p.basis" :key="b" class="ct-mini ct-basis">{{ b }}</a-tag>
                </td>
                <td class="ct-ev">
                  <span v-if="p.he_replied" class="ct-ev-hi">我@{{ p.ask_at }}·回{{ p.he_replied }}</span>
                  <span v-else-if="p.ask_at" class="ct-ev-hi">我@{{ p.ask_at }}</span>
                  <span v-if="p.asked_me">他@我{{ p.asked_me }}</span>
                  <span v-if="p.answered">接话{{ p.answered }}</span>
                  <span v-if="p.at_by_others">别人@{{ p.at_by_others }}</span>
                  <span v-if="p.topic_msgs">发言{{ p.topic_msgs }}</span>
                </td>
                <td class="ct-groups">
                  <span v-for="g in p.common_groups.slice(0, 2)" :key="g" class="ct-group">{{ g }}</span>
                  <span v-if="p.common_group_count > 2" class="ct-group ct-group-more"
                    :title="p.common_groups.join('、')">还有 {{ p.common_group_count - 2 }} 个</span>
                </td>
                <td class="ct-dim ct-small ct-nowrap">{{ p.last_at_str || '-' }}</td>
                <td>
                  <a class="ct-link" @click="override(p, p.pinned ? 'unpin' : 'pin')">
                    {{ p.pinned ? '取消置顶' : '置顶' }}
                  </a>
                  <a class="ct-link ct-link-mute" @click="openNote(p)">备注</a>
                  <a class="ct-link ct-link-mute" @click="override(p, 'hide')">隐藏</a>
                </td>
              </tr>
              <tr v-if="!people.length">
                <td colspan="7" class="ct-dim" style="text-align:center;padding:24px">这一类还没挖到人</td>
              </tr>
            </tbody>
          </table>
        </div>
      </a-tab-pane>

      <!-- 按人查 -->
      <a-tab-pane key="byPerson" tab="按人查（他管什么）">
        <a-input v-model:value="personQ" placeholder="输名字 / 部门 / 领域，比如「李建红」「主数据」"
          allow-clear class="ct-person-q" />
        <table class="ct-table">
          <thead>
            <tr>
              <th style="width: 160px">人</th>
              <th style="width: 120px">部门</th>
              <th>管的方向（按匹配度）</th>
              <th style="width: 96px">最近互动</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in personList" :key="p.account_id">
              <td>
                <span class="ct-name" @click="copyName(p.name)">{{ p.name }}</span>
              </td>
              <td class="ct-dim ct-small">{{ p.dept || '-' }}</td>
              <td>
                <a-tag v-for="c in p.cats" :key="c.id" class="ct-mini ct-cat-tag" @click="goCat(c.id)">
                  {{ c.emoji }} {{ c.name }}<em>{{ c.score }}</em>
                </a-tag>
              </td>
              <td class="ct-dim ct-small">{{ p.last_at_str || '-' }}</td>
            </tr>
            <tr v-if="!personList.length">
              <td colspan="4" class="ct-dim" style="text-align:center;padding:24px">没这个人</td>
            </tr>
          </tbody>
        </table>
      </a-tab-pane>
    </a-tabs>

    <div class="ct-foot">
      <div class="ct-acc">
        <b>这页能信到什么程度：</b>
        <template v-if="doc?.backtest">
          拿你自己最近 {{ doc.backtest.days }} 天里 <b>{{ doc.backtest.cases }}</b> 条真实提问回测过 ——
          「当时实际接你话的人」落在推荐 Top-1 的占 <b>{{ doc.backtest.p1 }}%</b>、
          Top-3 占 <b>{{ doc.backtest.p3 }}%</b>、Top-5 占 <b>{{ doc.backtest.p5 }}%</b>
          （{{ doc.backtest.at }} 跑）。<b>当第一参考，别当圣旨</b>：排第一的人不对口，
          用「置顶 / 隐藏 / 备注」纠正一下，下次重算还按你的来。
        </template>
        <template v-else>
          还没跑过回测。想知道准不准，跑一次
          <span class="wb-mono">backend/contacts_backtest.py</span>。
        </template>
      </div>
      <div>
        算法口径（改 <span class="wb-mono">backend/contacts_build.py</span> 顶上的权重即可）：
        我@他 {{ doc?.weights?.W_ASK_AT }} ／ 他当场回我 {{ doc?.weights?.W_REPLIED }} ／
        他@我 {{ doc?.weights?.W_ASKED_AT }} ／ 我提问后他接话 {{ doc?.weights?.W_ANSWERED }} ／
        他答完我追问 {{ doc?.weights?.W_FOLLOWUP }} ／
        别人@他 √n×{{ doc?.weights?.W_AT_BY_OTHERS }} ／ 话题发言 √n×{{ doc?.weights?.W_VOLUME }} ／
        群备注写着部门 +{{ doc?.weights?.W_DEPT }}；再看最近一次互动做时间衰减（半衰期 {{ doc?.weights?.HALF_LIFE_DAYS }} 天）。
      </div>
      <div class="ct-dim">
        生成于 {{ doc?.generated_at }} · 已知姓名 {{ stats.people_known }} 人 ·
        源：{{ doc?.source }} · 置顶/隐藏/备注写在 <span class="wb-mono">backend/contacts/contacts_overrides.json</span>，重算不丢
      </div>
    </div>

    <!-- 备注弹窗 -->
    <a-modal
      v-model:open="noteModal.open"
      :title="noteModal.person ? '给「' + noteModal.person.name + '」写备注' : '写备注'"
      :confirm-loading="noteModal.submitting"
      :mask-closable="!noteModal.submitting"
      ok-text="保存"
      cancel-text="取消"
      :width="460"
      @ok="submitNote"
    >
      <div class="ct-note-hint">
        <template v-if="noteModal.person?.dept">
          他是 <b>{{ noteModal.person.dept }}</b> 的。<br>
        </template>
        写一句「这人管什么 / 找他说什么」，下次你自己一眼就看懂。
        <span class="ct-dim">留空 = 删掉这条备注。</span>
      </div>
      <a-textarea
        v-model:value="noteModal.text"
        :rows="3"
        :maxlength="120"
        show-count
        placeholder="比如：付款单权限问题直接找他，说单号就行"
      />
      <div v-if="noteModal.person?.note" class="ct-note-cur">
        现在的备注：<span>{{ noteModal.person.note }}</span>
      </div>
    </a-modal>
  </div>
</template>

<style scoped>
.ct-header { display: flex; align-items: center; gap: 10px; margin-bottom: 4px; }
.ct-header-spacer { flex: 1; }
.ct-tag { margin: 0; }
.ct-alert { margin: 14px 0; }
.ct-ml { margin-left: 8px; }
.ct-dim { color: var(--wb-text-tertiary); font-size: var(--wb-font-size-sm); }
.ct-small { font-size: 12px; }
.ct-nowrap { white-space: nowrap; }
.ct-link { color: var(--wb-accent); cursor: pointer; font-size: 12px; margin-right: 6px; }
.ct-link-mute { color: var(--wb-text-tertiary); }
.ct-link:hover { text-decoration: underline; }
.ct-table td:last-child { white-space: nowrap; }

/* 搜索 */
.ct-search { margin: 16px 0 8px; }
.ct-quick { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.ct-quick-label { font-size: 12px; color: var(--wb-text-tertiary); }
.ct-quick-tag { cursor: pointer; margin: 0; }
.ct-quick-tag:hover { color: var(--wb-accent); border-color: var(--wb-accent); }

/* 搜索结果 */
.ct-result { border: 1px solid var(--wb-border); border-radius: var(--wb-radius-lg);
  padding: 14px 16px; margin: 12px 0 4px; background: var(--wb-bg-elevated); }
.ct-result-head { display: flex; justify-content: space-between; align-items: center;
  font-size: 13px; font-weight: 600; margin-bottom: 10px; }
.ct-hit { padding: 10px 0; border-top: 1px dashed var(--wb-border); }
.ct-hit:first-of-type { border-top: none; padding-top: 2px; }
.ct-hit-title { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.ct-hit-name { font-weight: 600; cursor: pointer; }
.ct-hit-name:hover { color: var(--wb-accent); }
.ct-hit-people { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0; }
.ct-chip { font-size: 12px; padding: 3px 9px; border-radius: 999px;
  background: var(--wb-bg-sunken, #f2f3f7); border: 1px solid var(--wb-border); cursor: default; }
.ct-chip em { font-style: normal; color: var(--wb-text-tertiary); }
.ct-chip-first { background: var(--wb-accent-bg, #eef0ff); border-color: var(--wb-accent);
  color: var(--wb-accent); font-weight: 600; }
.ct-hit-note { margin-top: 2px; }

/* 分类 */
.ct-cats { display: flex; flex-wrap: wrap; gap: 8px; margin: 4px 0 14px; }
.ct-cat { font-size: 13px; padding: 6px 12px; border-radius: var(--wb-radius-md);
  border: 1px solid var(--wb-border); cursor: pointer; user-select: none; white-space: nowrap; }
.ct-cat em { font-style: normal; color: var(--wb-text-tertiary); font-size: 11px; margin-left: 4px; }
.ct-cat:hover { border-color: var(--wb-accent); color: var(--wb-accent); }
.ct-cat.active { background: var(--wb-accent); border-color: var(--wb-accent); color: #fff; }
.ct-cat.active em { color: rgba(255, 255, 255, 0.75); }
.ct-cat.weak { border-style: dashed; }

/* 明细 */
.ct-detail-head { display: flex; justify-content: space-between; align-items: center;
  gap: 12px; flex-wrap: wrap; margin-bottom: 10px; }
.ct-detail-title { font-size: 15px; font-weight: 600; }
.ct-mini { font-size: 11px; margin: 0 4px 0 0; padding: 0 6px; line-height: 18px; }

.ct-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.ct-table th { text-align: left; font-weight: 600; font-size: 12px;
  color: var(--wb-text-tertiary); padding: 8px 10px; border-bottom: 1px solid var(--wb-border); }
.ct-table td { padding: 9px 10px; border-bottom: 1px solid var(--wb-border); vertical-align: top; }
.ct-table tbody tr:hover { background: var(--wb-bg-hover, #fafbfd); }
.ct-pinned td { background: var(--wb-accent-bg, #f2f5ff); }
.ct-name { font-weight: 600; cursor: pointer; }
.ct-name:hover { color: var(--wb-accent); text-decoration: underline; }
.ct-score { font-size: 13px; color: var(--wb-text-secondary); }
.ct-basis { background: var(--wb-bg-sunken, #f2f3f7); border: none; }
.ct-ev { display: flex; flex-wrap: wrap; gap: 4px 8px; font-size: 12px; color: var(--wb-text-secondary); }
.ct-ev-hi { color: var(--wb-accent); font-weight: 600; }
.ct-groups { font-size: 12px; }
.ct-group { display: inline-block; margin: 0 6px 4px 0; padding: 1px 7px; border-radius: 4px;
  background: var(--wb-bg-sunken, #f2f3f7); color: var(--wb-text-secondary); white-space: nowrap;
  max-width: 190px; overflow: hidden; text-overflow: ellipsis; vertical-align: top; }
.ct-group-more { color: var(--wb-text-tertiary); cursor: help; }
.ct-note { margin-top: 3px; font-size: 12px; color: var(--wb-accent); }
.ct-cat-tag { cursor: pointer; }
.ct-cat-tag em { font-style: normal; color: var(--wb-text-tertiary); margin-left: 4px; font-size: 10px; }
.ct-person-q { max-width: 420px; margin-bottom: 12px; }

/* 底 */
.ct-foot { margin-top: 18px; padding-top: 12px; border-top: 1px solid var(--wb-border);
  font-size: 12px; color: var(--wb-text-tertiary); line-height: 1.9; }
.ct-acc { color: var(--wb-text-secondary); background: var(--wb-bg-sunken, #f7f8fa);
  border-left: 3px solid var(--wb-accent); border-radius: 0 var(--wb-radius-sm) var(--wb-radius-sm) 0;
  padding: 9px 12px; margin-bottom: 10px; }

/* 备注弹窗 */
.ct-note-hint { font-size: 13px; color: var(--wb-text-secondary); line-height: 1.8; margin-bottom: 10px; }
.ct-note-cur { margin-top: 10px; font-size: 12px; color: var(--wb-text-tertiary); }
.ct-note-cur span { color: var(--wb-accent); }
</style>
