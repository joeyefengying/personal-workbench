async function request(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  if (!res.ok)
    throw new Error(`请求失败: ${res.status}`)
  return res.json()
}

export function getConfig() {
  return request('/api/config')
}
export function startProject(id) {
  return request(`/api/start/${id}`, { method: 'POST' })
}
export function stopProject(id) {
  return request(`/api/stop/${id}`, { method: 'POST' })
}
export function projectStatus(id) {
  return request(`/api/status/${id}`)
}
export function openPath(id) {
  return request(`/api/open/${id}`, { method: 'POST' })
}
/** 全部服务平铺表 (项目 -> 多个服务) */
export function getServices() {
  return request('/api/services')
}
/** 服务总览: 按 kind 计数 + 运行中清单 */
export function getServicesSummary() {
  return request('/api/services/summary')
}
export function getSkills() {
  return request('/api/skills')
}
/** 技能速查表(markdown 文本): 常用命令 + 全量分类清单 */
export function getSkillsCheatsheet() {
  return fetch('/api/skills/cheatsheet').then(r => r.text())
}
export function openSkill(payload) {
  return request('/api/skill/open', { method: 'POST', body: JSON.stringify(payload) })
}
export function openProjectChat(payload) {
  return request('/api/project/open-chat', { method: 'POST', body: JSON.stringify(payload) })
}
export function getProjectSessions() {
  return request('/api/project/sessions')
}
export function getSkillFavorites() {
  return request('/api/skill/favorites')
}
export function setSkillFavorite(payload) {
  return request('/api/skill/favorite', { method: 'POST', body: JSON.stringify(payload) })
}
export function getCronJobs() {
  return request('/api/system/cron')
}
export function toggleCronJob(payload) {
  return request('/api/system/cron/toggle', { method: 'POST', body: JSON.stringify(payload) })
}
export function runCronJob(payload) {
  return request('/api/system/cron/run', { method: 'POST', body: JSON.stringify(payload) })
}
export function getActivity() {
  return request('/api/activity')
}
export function getSystemEnv() {
  return request('/api/system/env')
}
/** 三层知识索引：L1 任务台账 / L2 接口台账 / L3 知识台账 + 待复验队列 */
export function getKnowledgeLedger({ days = 90, refresh = 0 } = {}) {
  return request(`/api/knowledge/ledger?days=${days}&refresh=${refresh}`)
}
export function getWikiStats() {
  return request('/api/wiki/stats')
}
export function searchWiki(q) {
  return request(`/api/wiki/search?q=${encodeURIComponent(q)}`)
}
// ---------- 轻推 (Qingtui) ----------
export function getQtStatus() {
  return request('/api/qingtui/status')
}
export function launchQt() {
  return request('/api/qingtui/launch', { method: 'POST' })
}
export function getQtSessions() {
  return request('/api/qingtui/sessions')
}
export function getQtWatch() {
  return request('/api/qingtui/watch')
}
export function setQtWatch(sessions) {
  return request('/api/qingtui/watch', { method: 'POST', body: JSON.stringify({ sessions }) })
}
export function getQtDailySummary(date, sessions) {
  const q = new URLSearchParams()
  if (date) q.set('date', date)
  if (sessions) q.set('sessions', sessions)
  return request(`/api/qingtui/daily-summary?${q}`)
}
export function getQtTasks(date, sessions) {
  const q = new URLSearchParams()
  if (date) q.set('date', date)
  if (sessions) q.set('sessions', sessions)
  return request(`/api/qingtui/tasks?${q}`)
}
export function getQtContext(chatId, ts, direction = '', cursorTs = 0) {
  const p = { chat_id: chatId }
  if (ts) p.ts = ts
  if (direction) p.direction = direction
  if (cursorTs) p.cursor_ts = cursorTs
  const qs = new URLSearchParams(p)
  return request(`/api/qingtui/context?${qs}`)
}
export function getQtContextPage(chatId, cursorTs, direction) {
  return getQtContext(chatId, 0, direction, cursorTs)
}

export function verifyQtTask(taskId, status) {
  return request('/api/qingtui/task/verify', { method: 'POST', body: JSON.stringify({ task_id: taskId, status }) })
}

export function getQtDocs(days = 7, date = '', type = '', chatId = '', excludeTypes = '') {
  const q = new URLSearchParams()
  if (days) q.set('days', days)
  if (date) q.set('date', date)
  if (type) q.set('type', type)
  if (chatId) q.set('chat_id', chatId)
  if (excludeTypes) q.set('exclude_types', excludeTypes)
  return request(`/api/qingtui/docs?${q}`)
}

// ---------- 轻推文档直开 ----------
export function getCachedDocs() {
  return request('/api/qingtui/cached-docs')
}

export function openDocInChrome(fileId) {
  return request('/api/qingtui/open-doc', {
    method: 'POST', body: JSON.stringify({ file_id: fileId })
  })
}

export function openOrGenerateDoc(fileId, fileName = '', fileType = '') {
  return request('/api/qingtui/open-or-generate', {
    method: 'POST', body: JSON.stringify({ file_id: fileId, file_name: fileName, file_type: fileType })
  })
}

// ---------- 轻推智能待办 ----------
export function getQtTodos(status = 'pending', limit = 50) {
  return request(`/api/qingtui/todos?status=${status}&limit=${limit}`)
}

export function analyzeQtTodos(days = 3, minScore = 20) {
  return request('/api/qingtui/todos/analyze', {
    method: 'POST', body: JSON.stringify({ days, min_score: minScore })
  })
}

export function operateQtTodo(todoId, action) {
  return request('/api/qingtui/todos/operate', {
    method: 'POST', body: JSON.stringify({ todo_id: todoId, action })
  })
}

export function addQtTodo(title, chatName = '', body = '') {
  return request('/api/qingtui/todos/add', {
    method: 'POST', body: JSON.stringify({ title, chat_name: chatName, body })
  })
}

export function getQtTodoLearning() {
  return request('/api/qingtui/todos/learning')
}

// ---------- 统一时间线 ----------
export function getTimelineEvents(p = {}) {
  const qs = new URLSearchParams()
  Object.entries(p).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') qs.set(k, v) })
  return request(`/api/timeline/events?${qs}`)
}
export function getTimelineStats(date) {
  return request(`/api/timeline/stats${date ? '?date=' + encodeURIComponent(date) : ''}`)
}
export function getTimelineDates(limit = 60) {
  return request(`/api/timeline/dates?limit=${limit}`)
}
export function getTimelineDaily(date) {
  return request(`/api/timeline/daily${date ? '?date=' + encodeURIComponent(date) : ''}`)
}
export function triggerCollect() {
  return request('/api/timeline/collect', { method: 'POST' })
}
export function timelineCollectSync() {
  return request('/api/timeline/collect/sync', { method: 'POST' })
}
export function timelineObsidianProjects() {
  return request('/api/timeline/obsidian/projects', { method: 'POST' })
}
export function getTimelineChannels() {
  return request('/api/timeline/channels')
}
export function triggerLifecycle(ttlDays = 30) {
  return request(`/api/timeline/lifecycle?ttl_days=${ttlDays}`, { method: 'POST' })
}
export function getTimelineSummary(date = '', source = '') {
  const q = new URLSearchParams()
  if (date) q.set('date', date)
  if (source) q.set('source', source)
  return request(`/api/timeline/summary?${q}`)
}
export function previewDailyReport(date) {
  return request('/api/timeline/daily/preview', { method: 'POST', body: JSON.stringify({ date }) })
}
export function commitDailyReport(date, projectSummaries) {
  return request('/api/timeline/daily/commit', { method: 'POST', body: JSON.stringify({ date, project_summaries: projectSummaries }) })
}
export function getTodayOverview(date = '') {
  return request(`/api/timeline/today-overview${date ? '?date=' + encodeURIComponent(date) : ''}`)
}

// ---------- 周报/月报 ----------
export function listWeeklyReports() {
  return request('/api/weekly/list')
}
export function getWeeklyReport(week) {
  return request(`/api/weekly/report?week=${encodeURIComponent(week)}`)
}
export function exportWeeklyMarkdown(week) {
  return request(`/api/weekly/export-md?week=${encodeURIComponent(week)}`)
}
export function listMonthlyReports() {
  return request('/api/monthly/list')
}
export function getMonthlyReport(month) {
  return request(`/api/monthly/report?month=${encodeURIComponent(month)}`)
}
export function exportMonthlyMarkdown(month) {
  return request(`/api/monthly/export-md?month=${encodeURIComponent(month)}`)
}
export function summarizeWeekly(week, force = false) {
  return request(`/api/weekly/summarize?week=${encodeURIComponent(week)}${force ? '&force=true' : ''}`)
}
export function summarizeMonthly(month, force = false) {
  return request(`/api/monthly/summarize?month=${encodeURIComponent(month)}${force ? '&force=true' : ''}`)
}
export function writeWeeklyToLifeOS(week) {
  return request('/api/weekly/write-lifeos', { method: 'POST', body: JSON.stringify({ week }) })
}
export function writeMonthlyToLifeOS(month) {
  return request('/api/monthly/write-lifeos', { method: 'POST', body: JSON.stringify({ month }) })
}

// ---------- 季报/年报 ----------
export function listQuarterlyReports() {
  return request('/api/quarterly/list')
}
export function getQuarterlyReport(quarter) {
  return request(`/api/quarterly/report?quarter=${encodeURIComponent(quarter)}`)
}
export function summarizeQuarterly(quarter, force = false) {
  return request(`/api/quarterly/summarize?quarter=${encodeURIComponent(quarter)}${force ? '&force=true' : ''}`)
}
export function writeQuarterlyToLifeOS(quarter) {
  return request('/api/quarterly/write-lifeos', { method: 'POST', body: JSON.stringify({ quarter }) })
}
export function listYearlyReports() {
  return request('/api/yearly/list')
}
export function getYearlyReport(year) {
  return request(`/api/yearly/report?year=${encodeURIComponent(year)}`)
}
export function summarizeYearly(year, force = false) {
  return request(`/api/yearly/summarize?year=${encodeURIComponent(year)}${force ? '&force=true' : ''}`)
}
export function writeYearlyToLifeOS(year) {
  return request('/api/yearly/write-lifeos', { method: 'POST', body: JSON.stringify({ year }) })
}

// ---------- 工作周报 DOC ----------
export function listDocWeeks() {
  return request('/api/weekly/doc/weeks')
}
export function previewWeeklyDoc(week_start) {
  return request('/api/weekly/doc/preview', { method: 'POST', body: JSON.stringify({ week_start }) })
}
export function generateWeeklyDoc(week_start) {
  return request('/api/weekly/doc/generate', { method: 'POST', body: JSON.stringify({ week_start }) })
}

// ---------- 统建架构文档站 ----------
export function getDocsiteInfo() {
  return request('/api/docsite/info')
}
export function buildDocsite(payload = {}) {
  return request('/api/docsite/build', { method: 'POST', body: JSON.stringify(payload) })
}
export function getDocsiteDiagrams() {
  return request('/api/docsite/diagrams')
}

// ---------- Archify / 可视化中心 ----------
export function listArchifyDiagrams() {
  return request('/api/visuals/scan?type=archify')
}
export function scanVisuals(type = '') {
  const q = type ? `?type_filter=${encodeURIComponent(type)}` : ''
  return request(`/api/visuals/scan${q}`)
}

// ---------- 日报 ----------
export function listDailyDates() {
  return request('/api/daily/dates')
}
export function getDailyReport(date) {
  return request(`/api/daily/report?date=${encodeURIComponent(date)}`)
}
export function runDailyDigest() {
  return request('/api/daily-report/run', { method: 'POST' })
}

// ---------- 轻推消息沉淀 ----------
export function listSediment() {
  return request('/api/sediment/list')
}
export function getSediment(date) {
  return request(`/api/sediment/get?date=${encodeURIComponent(date)}`)
}
export function runSediment(date = '') {
  return request('/api/sediment/run', { method: 'POST', body: JSON.stringify({ date }) })
}
export function getSedimentData(date) {
  return request(`/api/sediment/data?date=${encodeURIComponent(date)}`)
}

// ---------- 自动化中台 (agent-autoloop) ----------
// 官方 SKILL.md:「这里没有网页…读 GET /v1/state, 密钥是 config.json 的 owner」。
// owner 密钥只在后端用, 这层只是转发。
export function getAutoloopState() {
  return request('/api/autoloop/state')
}
export function answerAutoloopCard(card, choice) {
  return request('/api/autoloop/answer', { method: 'POST', body: JSON.stringify({ card, choice }) })
}
export function resolveAutoloopCard(card, reason) {
  return request('/api/autoloop/resolve', { method: 'POST', body: JSON.stringify({ card, reason }) })
}
export function controlAutoloopRule(name, action) {
  return request('/api/autoloop/rule', { method: 'POST', body: JSON.stringify({ name, action }) })
}
export function runAutoloopDoctor() {
  return request('/api/autoloop/doctor')
}

// ---------- 找人通讯录 (从轻推消息记录挖「这类问题该找谁」) ----------
export function getContacts() {
  return request('/api/contacts')
}
export function searchContacts(q) {
  return request(`/api/contacts/search?q=${encodeURIComponent(q || '')}`)
}
export function overrideContact(category, name, action, note = '') {
  return request('/api/contacts/override', {
    method: 'POST',
    body: JSON.stringify({ category, name, action, note })
  })
}
export function rebuildContacts() {
  return request('/api/contacts/rebuild', { method: 'POST', body: JSON.stringify({}) })
}

// ---------- 服务扫描 (monorepo 子包入口自动发现) ----------
export function scanServices(only = '') {
  const q = only ? `?only=${encodeURIComponent(only)}` : ''
  return request(`/api/services/scan${q}`)
}
export function applyScannedServices(projectId, services) {
  return request('/api/services/apply', {
    method: 'POST',
    body: JSON.stringify({ projectId, services })
  })
}
